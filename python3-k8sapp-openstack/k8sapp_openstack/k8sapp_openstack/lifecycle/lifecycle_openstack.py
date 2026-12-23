#
# Copyright (c) 2023-2026 Wind River Systems, Inc.
#
# SPDX-License-Identifier: Apache-2.0
#
# All Rights Reserved.
#

""" System inventory App lifecycle operator."""

import configparser
import os
from pathlib import Path
import shutil
import tempfile
import time

from oslo_log import log as logging
from sysinv.api.controllers.v1 import utils
from sysinv.common import constants
from sysinv.common import exception
from sysinv.common import kubernetes
from sysinv.common import utils as cutils
from sysinv.helm import common
from sysinv.helm import lifecycle_base as base
from sysinv.helm import lifecycle_utils as lifecycle_utils
from sysinv.helm.lifecycle_constants import LifecycleConstants
from tsconfig import tsconfig as tsc
import yaml

from k8sapp_openstack import utils as app_utils
from k8sapp_openstack.common import artifacts
from k8sapp_openstack.common import constants as app_constants
from k8sapp_openstack.helm import cinder
from k8sapp_openstack.helpers import ldap
from k8sapp_openstack.utils import check_dex_healthy
from k8sapp_openstack.utils import check_if_namespace_exists
from k8sapp_openstack.utils import check_if_pvc_exists_in_a_namespace
from k8sapp_openstack.utils import check_netapp_backends
from k8sapp_openstack.utils import get_endpoint_domain
from k8sapp_openstack.utils import get_pvc_provisioner
from k8sapp_openstack.utils import get_pvc_storageclass
from k8sapp_openstack.utils import get_pvc_storageclass_immutability_requirements
from k8sapp_openstack.utils import get_pvc_storageclass_requirements
from k8sapp_openstack.utils import get_snapshot_class_for_provisioner
from k8sapp_openstack.utils import is_ceph_backend_available
from k8sapp_openstack.utils import is_dex_enabled
from k8sapp_openstack.utils import oidc_parameters_exist
from k8sapp_openstack.utils import post_apply_update_dex_redirect_uri

LOG = logging.getLogger(__name__)


class OpenstackAppLifecycleOperator(base.AppLifecycleOperator):
    CHARTS_PENDING_INSTALL_ITERATIONS = 60
    APP_OPENSTACK_RESOURCE_CONFIG_MAP = 'ceph-etc'
    WAS_APPLIED = 'was_applied'
    MAX_HOSTS_FOR_DETAILED_MSG = 5

    def app_lifecycle_actions(self, context, conductor_obj, app_op, app, hook_info):
        """ Perform lifecycle actions for an operation

        :param context: request context
        :param conductor_obj: conductor object
        :param app_op: AppOperator object
        :param app: AppOperator.Application object
        :param hook_info: LifecycleHookInfo object

        """
        # verify exceptionally when an app recover has been requested
        # during a recover some hook_info fields might not present that would
        # allow other operations to be dispatched such as 'relative_timing'
        if hook_info.lifecycle_type == LifecycleConstants.APP_LIFECYCLE_TYPE_RESOURCE and \
                hook_info.operation == constants.APP_RECOVER_OP:
            LOG.info("app_lifecycle_actions began recover of app: %s", app.name)
            return self._recover_actions(app_op, app, hook_info)

        # Operation
        # relative_timing is logged because a hook is only reachable when the
        # type, operation and timing all match what sysinv dispatches; without
        # the timing a mis-registered hook looks indistinguishable from one
        # that simply did not run.
        LOG.info("app_lifecycle_actions %s/%s (%s)",
                 hook_info.lifecycle_type, hook_info.relative_timing,
                 hook_info.operation)

        if hook_info.lifecycle_type == LifecycleConstants.APP_LIFECYCLE_TYPE_OPERATION:
            if hook_info.operation == constants.APP_APPLY_OP:
                if hook_info.relative_timing == LifecycleConstants.APP_LIFECYCLE_TIMING_PRE:
                    return self.pre_apply(context, conductor_obj, app, hook_info)
                elif hook_info.relative_timing == LifecycleConstants.APP_LIFECYCLE_TIMING_POST:
                    return self.post_apply(context, conductor_obj, app, hook_info)
            elif hook_info.operation == constants.APP_REMOVE_OP:
                if hook_info.relative_timing == LifecycleConstants.APP_LIFECYCLE_TIMING_PRE:
                    return self.pre_remove(context, conductor_obj, hook_info)
                elif hook_info.relative_timing == LifecycleConstants.APP_LIFECYCLE_TIMING_POST:
                    return self.post_remove(context, conductor_obj, hook_info)
            elif hook_info.operation == constants.APP_UPLOAD_OP:
                if hook_info.relative_timing == LifecycleConstants.APP_LIFECYCLE_TIMING_POST:
                    return self.post_upload(context, conductor_obj, app, hook_info)
            elif hook_info.operation == constants.APP_DELETE_OP:
                if hook_info.relative_timing == LifecycleConstants.APP_LIFECYCLE_TIMING_PRE:
                    return self.pre_delete(app_op, app)

        # Resource
        elif hook_info.lifecycle_type == LifecycleConstants.APP_LIFECYCLE_TYPE_RESOURCE:
            if hook_info.operation == constants.APP_APPLY_OP and \
                    hook_info.relative_timing == LifecycleConstants.APP_LIFECYCLE_TIMING_PRE:
                return self._create_app_specific_resources_pre_apply(app_op, app, hook_info)
            elif hook_info.operation == constants.APP_REMOVE_OP and \
                    hook_info.relative_timing == LifecycleConstants.APP_LIFECYCLE_TIMING_POST:
                return self._delete_app_specific_resources_post_remove(app_op, app, hook_info)
            elif hook_info.operation == constants.APP_UPDATE_OP:
                if hook_info.relative_timing == LifecycleConstants.APP_LIFECYCLE_TIMING_PRE:
                    return self.pre_update(app_op, app)
            elif hook_info.operation == constants.APP_DOWNGRADE_OP:
                if hook_info.relative_timing == LifecycleConstants.APP_LIFECYCLE_TIMING_PRE:
                    return self.pre_downgrade(app_op, app)

        # Semantic checks
        elif hook_info.lifecycle_type == LifecycleConstants.APP_LIFECYCLE_TYPE_SEMANTIC_CHECK:
            if hook_info.operation == constants.APP_APPLY_OP and \
                    hook_info.relative_timing == LifecycleConstants.APP_LIFECYCLE_TIMING_PRE:
                return self._pre_apply_check(conductor_obj, app, hook_info)
            elif hook_info.mode == LifecycleConstants.APP_LIFECYCLE_MODE_AUTO and \
                    hook_info.operation == constants.APP_EVALUATE_REAPPLY_OP:
                return self._semantic_check_evaluate_app_reapply(app_op, app, hook_info)
            elif hook_info.mode == LifecycleConstants.APP_LIFECYCLE_MODE_MANUAL and \
                    hook_info.operation == constants.APP_REMOVE_OP and \
                         hook_info.relative_timing == LifecycleConstants.APP_LIFECYCLE_TIMING_PRE:
                return self._pre_remove_check(conductor_obj, app, hook_info)
            elif hook_info.operation == constants.APP_UPDATE_OP and \
                    hook_info.relative_timing == LifecycleConstants.APP_LIFECYCLE_TIMING_PRE:
                return self._pre_update_check(conductor_obj, app, hook_info)

        # Manifest
        elif hook_info.lifecycle_type == LifecycleConstants.APP_LIFECYCLE_TYPE_MANIFEST:
            if hook_info.operation == constants.APP_APPLY_OP and \
                    hook_info.relative_timing == LifecycleConstants.APP_LIFECYCLE_TIMING_PRE:
                return self._pre_update_actions(app)
            elif hook_info.operation == constants.APP_APPLY_OP and \
                    hook_info.relative_timing == LifecycleConstants.APP_LIFECYCLE_TIMING_POST:
                return self.post_apply_manifest(app, hook_info)

        # Default behavior
        super(OpenstackAppLifecycleOperator, self).app_lifecycle_actions(context, conductor_obj, app_op, app,
                                                                         hook_info)

    def post_upload(self, context, conductor_obj, app, hook_info):
        """Post upload actions

        Performs LDAP-related post-upload setup, then deploys the
        application-owned ansible playbooks bundled in the tarball to the
        DRBD-replicated /opt/platform/ansible/ tree.

        :param context: request context
        :param conductor_obj: conductor object
        :param app: AppOperator.Application object
        :param hook_info: LifecycleHookInfo object

        """
        self._post_upload_ldap_actions(app)
        self._deploy_ansible(app)

    def pre_apply(self, context, conductor_obj, app, hook_info):
        """Pre apply actions

        :param context: request context
        :param conductor_obj: conductor object
        :param app: AppOperator.Application object
        :param hook_info: LifecycleHookInfo object

        """
        hook_info[LifecycleConstants.EXTRA][self.WAS_APPLIED] = app.active

    def post_apply(self, context, conductor_obj, app, hook_info):
        """ Post apply actions

        :param context: request context
        :param conductor_obj: conductor object
        :param app: AppOperator.Application object
        :param hook_info: LifecycleHookInfo object

        """
        if LifecycleConstants.EXTRA not in hook_info:
            raise exception.LifecycleMissingInfo("Missing {}".format(LifecycleConstants.EXTRA))
        if LifecycleConstants.APP_APPLIED not in hook_info[LifecycleConstants.EXTRA]:
            raise exception.LifecycleMissingInfo(
                "Missing {} {}".format(LifecycleConstants.EXTRA, LifecycleConstants.APP_APPLIED))
        if self.WAS_APPLIED not in hook_info[LifecycleConstants.EXTRA]:
            raise exception.LifecycleMissingInfo("Missing {} {}".format(LifecycleConstants.EXTRA, self.WAS_APPLIED))

        if hook_info[LifecycleConstants.EXTRA][LifecycleConstants.APP_APPLIED] and \
                not hook_info[LifecycleConstants.EXTRA][self.WAS_APPLIED]:
            # apply any runtime configurations that are needed for
            # stx_openstack application
            conductor_obj._update_config_for_stx_openstack(context)

            # The radosgw chart may have been enabled/disabled. Regardless of
            # the prior apply state, update the ceph config
            conductor_obj._update_radosgw_config(context)
        elif hook_info[LifecycleConstants.EXTRA][LifecycleConstants.APP_APPLIED] and \
                self._is_vim_compute_plugin_disabled():
            # The refresh restarts the VIM, so only re-apply it when out of sync
            LOG.warning("VIM compute plugin is disabled while the application "
                        "is applied; refreshing the VIM configuration.")
            conductor_obj._update_vim_config(context)

        self._delete_maridb_pvc_snapshots_if_exists()

        # Update DEX redirect URI for Keystone WebSSO integration
        if hook_info[LifecycleConstants.EXTRA][LifecycleConstants.APP_APPLIED]:
            try:
                post_apply_update_dex_redirect_uri(context, conductor_obj)
            except Exception as e:
                # Log error but don't fail the openstack apply
                LOG.error(f"Failed to update DEX redirect URI: {e}")

        # Attempt to recover VMs found in ERROR state (e.g. expired
        # iSCSI/FC sessions after a backup & restore operation).
        if hook_info[LifecycleConstants.EXTRA][LifecycleConstants.APP_APPLIED]:
            try:
                app_utils.recover_error_servers(conductor_obj)
            except Exception as e:
                LOG.error(f"Failed to recover error servers: {e}")

        # The apply succeeded, so the version it replaced is no longer a
        # rollback target and no version other than the running one needs to
        # stay on disk. Also attempted from post_apply_manifest, which is the
        # only one of the two that fires on an application-update; the prune
        # is idempotent so whichever runs first wins and the other no-ops.
        if hook_info[LifecycleConstants.EXTRA][LifecycleConstants.APP_APPLIED]:
            try:
                self._prune_previous_ansible(app)
            except Exception as e:
                # Never fail an otherwise successful apply over cleanup.
                LOG.error("Failed to prune the retained playbook version: %s",
                          e)

    @staticmethod
    def _is_vim_compute_plugin_disabled():
        """Return True only if the VIM config explicitly disables compute."""
        parser = configparser.RawConfigParser(strict=False)
        try:
            if not parser.read(app_constants.VIM_CONFIG_FILE):
                return False
            return parser.getboolean(
                app_constants.VIM_CONFIG_NFVI_SECTION,
                app_constants.VIM_CONFIG_COMPUTE_PLUGIN_DISABLED,
                fallback=False)
        except (configparser.Error, ValueError) as e:
            LOG.warning("Unable to read %s: %s",
                        app_constants.VIM_CONFIG_FILE, e)
            return False

    def post_apply_manifest(self, app, hook_info):
        """Post apply manifest actions

        Registered in addition to post_apply because the two hooks do not
        cover the same operations: sysinv raises no operation-timed hook on
        the application-update path, so post_apply never runs for an update,
        while this hook is raised for both a plain apply and an update. The
        retained playbook generation only ever exists during an update, so
        without this registration the prune could never reach a target.

        Registering the same work on both hooks follows the precedent set by
        the OIDC application plugin. On a plain apply both fire, a few
        milliseconds apart; _prune_previous_ansible is idempotent, so the
        second call finds no 'previous' pointer and returns.

        :param app: AppOperator.Application object
        :param hook_info: LifecycleHookInfo object
        """
        self._post_update_image_actions(app)

        # Unlike post_apply, this hook is also raised when the manifest
        # failed to apply, so the success flag has to be honoured here -- a
        # failed update must keep its rollback target.
        if hook_info[LifecycleConstants.EXTRA].get(
                LifecycleConstants.MANIFEST_APPLIED):
            try:
                self._prune_previous_ansible(app)
            except Exception as e:
                # Never fail an otherwise successful apply over cleanup.
                LOG.error("Failed to prune the retained playbook version: %s",
                          e)
            # post_apply deletes the pre-update MariaDB snapshots on an
            # apply, but it never runs on an update, so a successful update
            # left them behind. They are of no use once the update has
            # succeeded. A failed delete is only logged: the next update
            # replaces them before taking its own.
            self._delete_maridb_pvc_snapshots_if_exists()

    def pre_remove(self, context, conductor_obj, hook_info):
        """Pre remove actions

        :param context: request context
        :param conductor_obj: conductor object
        :param hook_info: LifecycleHookInfo object

        """
        # Need to update sm stx_openstack runtime manifest first
        # to deprovision dbmon service prior to removing the
        # stx-openstack application
        conductor_obj._config_sm_stx_openstack(context)

        # Tear down HelmReleases left reconciling by an aborted apply before
        # the kustomize delete, which would otherwise block on their stuck
        # finalizers. Best effort; must not stop the remove.
        try:
            uninstalled = app_utils.uninstall_stuck_helmreleases()
            if uninstalled:
                LOG.info("openstack pre_remove: uninstalled %d stuck "
                         "helmrelease(s) before manifest delete.",
                         uninstalled)
        except Exception as e:
            LOG.error("openstack pre_remove: failed to uninstall stuck "
                      "helmreleases: %s", e)

    def post_remove(self, context, conductor_obj, hook_info):
        """Post remove actions

        :param context: request context
        :param conductor_obj: conductor object
        :param hook_info: LifecycleHookInfo object

        """
        if LifecycleConstants.EXTRA not in hook_info:
            raise exception.LifecycleMissingInfo("Missing {}".format(LifecycleConstants.EXTRA))
        if LifecycleConstants.APP_REMOVED not in hook_info[LifecycleConstants.EXTRA]:
            raise exception.LifecycleMissingInfo(
                "Missing {} {}".format(LifecycleConstants.EXTRA, LifecycleConstants.APP_REMOVED))

        if hook_info[LifecycleConstants.EXTRA][LifecycleConstants.APP_REMOVED]:
            # Update the VIM configuration.
            conductor_obj._update_vim_config(context)
            conductor_obj._update_radosgw_config(context)
        else:
            # Remove failed, usually a HelmRelease still wedged from an
            # earlier aborted apply. Retry the teardown as a fallback so the
            # next remove succeeds without manual kubectl.
            try:
                uninstalled = app_utils.uninstall_stuck_helmreleases()
                if uninstalled:
                    LOG.info("openstack post_remove: uninstalled %d stuck "
                             "helmrelease(s) after a failed remove.",
                             uninstalled)
            except Exception as e:
                LOG.error("openstack post_remove: failed to uninstall stuck "
                          "helmreleases: %s", e)

    def pre_delete(self, app_op, app):
        """Pre delete actions.

        Called only on explicit application-delete (not application-remove).
        Purges the application's whole /opt/platform/ansible/ tree: the
        application is going away, so no version directory or rollback
        pointer needs to outlive it.
        """
        LOG.info("openstack pre_delete: full cleanup starting.")
        # Remove every deployed playbook version and tracking pointer.
        self._purge_ansible(app)

    def pre_update(self, app_op, app):
        """Pre update actions.

        Runs on application-update: deploys the app playbooks and enables the
        running broker's RabbitMQ feature flags before the StatefulSet rolls.
        """
        LOG.info("openstack pre_update: ansible deploy starting.")
        # Perform pre update playbook deploy.
        self._deploy_ansible(app)

        # Enable the broker's feature flags before the StatefulSet rolls to a
        # newer image. Isolated so it can't affect the ansible deploy above.
        self._enable_rabbitmq_feature_flags()

    def _get_ready_rabbitmq_pod(self):
        """Return the name of a Running/ready rabbitmq broker pod, or None."""
        cmd = [
            "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
            "-n", app_constants.HELM_NS_OPENSTACK, "get", "pods",
            "-l", app_constants.RABBITMQ_SERVER_LABEL,
            "-o", "jsonpath={range .items[*]}{.metadata.name} "
                  "{.status.phase} "
                  "{.status.containerStatuses[?(@.name=='rabbitmq')].ready}"
                  "{'\\n'}{end}",
        ]
        try:
            output = app_utils.send_cmd_read_response(cmd, log=False)
        except Exception as e:
            LOG.warning("openstack pre_update: could not list rabbitmq pods "
                        "(%s).", e)
            return None
        for line in output.splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[1] == "Running" and parts[2] == "true":
                return parts[0]
        return None

    def _enable_rabbitmq_feature_flags(self):
        """Enable the running broker's stable feature flags before an upgrade.

        A broker only auto-enables feature flags on first boot, so on upgrade
        the previous version's flags stay disabled and the newer broker can
        refuse to start. "enable_feature_flag all" enables stable and required
        flags only (experimental are skipped). Any failure is logged, not
        raised, so a transient error does not fail the update.
        """
        pod = self._get_ready_rabbitmq_pod()
        if not pod:
            LOG.warning("openstack pre_update: no ready rabbitmq broker pod "
                        "found; skipping feature-flag enable.")
            return

        cmd = [
            "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
            "-n", app_constants.HELM_NS_OPENSTACK,
            "exec", pod, "-c", app_constants.RABBITMQ_CONTAINER,
            "--", "rabbitmqctl", "enable_feature_flag", "all",
        ]
        try:
            LOG.info("openstack pre_update: enabling RabbitMQ feature flags "
                     "via %s.", pod)
            app_utils.send_cmd_read_response(cmd)
        except Exception as e:
            LOG.warning("openstack pre_update: could not enable RabbitMQ "
                        "feature flags: %s", e)
            return

        # Confirm the end state the upgrade depends on. Logged, not raised: a
        # genuine miss is surfaced for debugging without failing the update.
        # The broker itself refuses to start without required flags, so a real
        # miss still fails loudly when the StatefulSet rolls to the new image.
        still_disabled = self._disabled_stable_feature_flags(pod)
        if still_disabled:
            LOG.warning("openstack pre_update: stable/required RabbitMQ feature "
                        "flags still disabled after enable: %s",
                        ", ".join(still_disabled))

    def _disabled_stable_feature_flags(self, pod):
        """Return stable/required flags still disabled on the broker.

        Empty when all are enabled, or when the listing cannot be read (the
        enable already ran; an unreadable check is not worth a false warning).
        """
        cmd = [
            "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
            "-n", app_constants.HELM_NS_OPENSTACK,
            "exec", pod, "-c", app_constants.RABBITMQ_CONTAINER,
            "--", "rabbitmqctl", "-q", "list_feature_flags",
            "name", "state", "stability",
        ]
        try:
            output = app_utils.send_cmd_read_response(cmd, log=False)
        except Exception:
            return []
        disabled = []
        for line in output.splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[1] != "enabled" and \
                    parts[2] in ("stable", "required"):
                disabled.append(parts[0])
        return disabled

    def pre_downgrade(self, app_op, app):
        """Pre downgrade actions.

        sysinv raises this from perform_app_update when the target version is
        lower than the installed one. It is dispatched as a RESOURCE hook with
        PRE timing (sysinv/conductor/kube_app.py, the APP_DOWNGRADE_OP block),
        and ``app`` is the version being downgraded *from* -- the dispatch
        passes ``from_rpc_app``.

        Retires that version's playbooks and promotes the retained generation,
        so the tree does not keep a directory for a version the system is
        moving away from. It runs before the new (lower) version's tarball is
        uploaded, so the subsequent pre_update deploy re-establishes 'current'.
        """
        LOG.info("openstack pre_downgrade: retiring playbooks for %s.",
                 app.version)
        self._undeploy_ansible(app)

    def _delete_maridb_pvc_snapshots_if_exists(self) -> None:
        """
        Delete PVC snapshots if they exist.
        :return: None
        """
        nc = max(1, app_utils.get_num_provisioned_controllers())

        for i in range(0, nc):
            pvc_name = f"mysql-data-mariadb-server-{i}"
            snapshot_name = f"snapshot-of-{pvc_name}"
            LOG.info(f"Trying to delete snapshot (if exists) '{snapshot_name}'")
            # We can ignore not found images. This is to avoid logging an error when the
            # apply hook is executed for the first time (not after an update) and the
            # snapshot doesn't exist yet.
            app_utils.delete_snapshot(snapshot_name, ignore_not_found=True)

    def _delete_app_specific_resources_post_remove(self, app_op, app, hook_info):
        """Delete application specific resources.

        :param app_op: AppOperator object
        :param app: AppOperator.Application object
        :param hook_info: LifecycleHookInfo object

        """
        lifecycle_utils.delete_local_registry_secrets(app_op, app, hook_info)
        lifecycle_utils.delete_persistent_volume_claim(app_op, common.HELM_NS_OPENSTACK)
        lifecycle_utils.delete_configmap(app_op, common.HELM_NS_OPENSTACK, self.APP_OPENSTACK_RESOURCE_CONFIG_MAP)
        app_utils.delete_dex_secret()
        app_utils.delete_storage_ca_cert_secret()
        app_utils.delete_aodh_rest_notifier_ca_cert_secret()

        # Clear finalizers on PVCs stuck Terminating from an aborted apply so
        # they are reclaimed instead of blocking the namespace delete.
        app_utils.strip_stuck_pvc_finalizers()

        # delete_namespace raises KubeNamespaceDeleteTimeout if the namespace
        # will not terminate. Force-finalize as a last resort, and fail the
        # remove if it is still present afterwards.
        try:
            lifecycle_utils.delete_namespace(app_op, common.HELM_NS_OPENSTACK)
        except exception.KubeNamespaceDeleteTimeout:
            LOG.warning("openstack namespace delete timed out; "
                        "force-finalizing it.")
            if not app_utils.force_finalize_namespace():
                raise

        # Perform post remove LDAP-related actions.
        self._post_remove_ldap_actions()

    def _create_app_specific_resources_pre_apply(self, app_op, app, hook_info):
        """Add application specific resources.

        :param app_op: AppOperator object
        :param app: AppOperator.Application object
        :param hook_info: LifecycleHookInfo object

        """
        lifecycle_utils.create_local_registry_secrets(app_op, app, hook_info)

        try:
            kube = kubernetes.KubeOperator()
            # Create openstack namespace if it doesn't exist
            # Copy the latest configmap with the ceph monitor information
            # required by the application into the application namespace
            if kube.kube_get_config_map(
                    self.APP_OPENSTACK_RESOURCE_CONFIG_MAP,
                    common.HELM_NS_OPENSTACK):
                # Already have one. Delete it, in case it changed
                kube.kube_delete_config_map(
                    self.APP_OPENSTACK_RESOURCE_CONFIG_MAP,
                    common.HELM_NS_OPENSTACK)

            # Create required storage backend configmap
            self._pre_apply_copy_storage_backend_config(kube)

            # Perform pre apply LDAP-related actions.
            self._pre_apply_ldap_actions(app)

            # Create secret containing dex integration credentials
            app_utils.pre_apply_create_dex_resources_secret(kube)

            # Upgrade compatibility: copy legacy netapp-ca-cert before creating storage-ca-cert.
            app_utils.migrate_legacy_netapp_ca_cert_secret(kube)
            app_utils.create_storage_ca_cert_secret(kube)

            # Setup user provided Aodh notifier certificates
            app_utils.create_aodh_rest_notifier_ca_cert_secret(kube)
        except Exception as e:
            LOG.error(e)
            raise

    def _pre_apply_copy_storage_backend_config(self, kube):
        """Creates the respective config map from the selected storage backend.
        Called when creating specific app resources during pre-apply cycle.

        :param kube: AppOperator object

        Raises:
            LifecycleMissingInfo: Reports an issue when reading the source config map.
        """
        rook_ceph_available, _ = is_ceph_backend_available(ceph_type=constants.SB_TYPE_CEPH_ROOK)
        # Host-based Ceph support has been removed; the Ceph
        # ConfigMap is only ever sourced from the Rook Ceph namespace.
        if rook_ceph_available:
            LOG.info(f"Read {self.APP_OPENSTACK_RESOURCE_CONFIG_MAP} config map"
                     "from rook-ceph namespace "
                     f"({app_constants.HELM_NS_ROOK_CEPH})")
            src_config_map_name = self.APP_OPENSTACK_RESOURCE_CONFIG_MAP
            src_config_map_ns = app_constants.HELM_NS_ROOK_CEPH
        else:
            LOG.warning("Ceph is not available, skipping Ceph ConfigMap copy")
            return

        config_map_body = kube.kube_read_config_map(src_config_map_name, src_config_map_ns)

        if not config_map_body:
            raise exception.LifecycleMissingInfo(
                f"Missing storage backend config map: {src_config_map_ns}/{src_config_map_name}")

        config_map_body.metadata.resource_version = None
        config_map_body.metadata.namespace = common.HELM_NS_OPENSTACK
        config_map_body.metadata.name = self.APP_OPENSTACK_RESOURCE_CONFIG_MAP

        # Create configmap with correct name
        kube.kube_create_config_map(
            common.HELM_NS_OPENSTACK,
            config_map_body)

    def _semantic_check_evaluate_app_reapply(self, app_op, app, hook_info):
        """Semantic check for evaluating app reapply

        This is an example of how to use the evaluate reapply semantic check.
        The same behavior could have been achieved by placing a filter in the metadata
        based on LifecycleConstants.TRIGGER_CONFIGURE_REQUIRED

        Example of equivalent behavior by adding filters to triggers in metadata:
        ---
        behavior:
          evaluate_reapply:
            triggers:
              - type: unlock
                filters:                    # This line was added
                - configure_required: True  # This line was added
              - type: force-unlock
                filters:                    # This line was added
                - configure_required: True  # This line was added

        :param app_op: AppOperator object
        :param app: AppOperator.Application object
        :param hook_info: LifecycleHookInfo object

        """
        if LifecycleConstants.EVALUATE_REAPPLY_TRIGGER not in hook_info[LifecycleConstants.EXTRA]:
            raise exception.LifecycleMissingInfo(
                "Missing {}".format(LifecycleConstants.EVALUATE_REAPPLY_TRIGGER))
        trigger = hook_info[LifecycleConstants.EXTRA][LifecycleConstants.EVALUATE_REAPPLY_TRIGGER]

        if LifecycleConstants.TRIGGER_TYPE not in trigger:
            raise exception.LifecycleMissingInfo(
                "Missing {} {}".format(LifecycleConstants.EVALUATE_REAPPLY_TRIGGER,
                                       LifecycleConstants.TRIGGER_TYPE))

        # At the moment of writing this focus is on keeping backwards compatibility
        # The logic was extracted and kept as it was
        if trigger[LifecycleConstants.TRIGGER_TYPE] in [constants.UNLOCK_ACTION, constants.FORCE_UNLOCK_ACTION]:
            if LifecycleConstants.TRIGGER_CONFIGURE_REQUIRED not in trigger:
                raise exception.LifecycleMissingInfo(
                    "Missing {} {}".format(LifecycleConstants.EVALUATE_REAPPLY_TRIGGER,
                                           LifecycleConstants.TRIGGER_CONFIGURE_REQUIRED))

            # For an unlock, the logic had 'configure_required' set to True
            if not trigger[LifecycleConstants.TRIGGER_CONFIGURE_REQUIRED]:
                raise exception.LifecycleSemanticCheckException(
                    "Trigger type {} expects {} to be true".format(
                        trigger[LifecycleConstants.TRIGGER_TYPE],
                        LifecycleConstants.TRIGGER_CONFIGURE_REQUIRED))
        elif trigger[LifecycleConstants.TRIGGER_TYPE] == constants.APP_EVALUATE_REAPPLY_TYPE_DETECTED_SWACT:
            # On host swacts, we must ensure that all controllers nodes have
            # their clients' working directories with the right permissions.
            working_directory = Path(app_utils.get_clients_working_directory())

            try:
                # If at least one of them has an invalid value, both will be
                # set to `None`. This will cause the clients' working
                # directory to be reconfigured (in terms of permissions).
                working_directory_owner = working_directory.owner()
                working_directory_group = working_directory.group()
            except KeyError:
                working_directory_owner = None
                working_directory_group = None

            if (
                working_directory.exists()
                and (
                    working_directory_owner != app_constants.CLIENTS_WORKING_DIR_USER
                    or working_directory_group != app_constants.CLIENTS_WORKING_DIR_GROUP
                )
            ):
                status = app_utils.reset_clients_working_directory_permissions(
                    path=str(working_directory)
                )
                if not status:
                    raise exception.LifecycleSemanticCheckException(
                        "Unable to reset clients' working directory "
                        f"`{str(working_directory)}` permissions."
                    )

    def _pre_apply_check(self, conductor_obj, app, hook_info):
        """Semantic check for evaluating app manual apply

        :param conductor_obj: conductor object
        :param app: AppOperator.Application object
        :param hook_info: LifecycleHookInfo object

        """
        # Check AIO-SX node stable state
        active_controller = utils.HostHelper.get_active_controller(conductor_obj.dbapi)
        if (utils.is_host_simplex_controller(active_controller) and
                not active_controller.vim_progress_status.startswith(
                constants.VIM_SERVICES_ENABLED)):
            LOG.info("%s requires application-apply, but some VIM services "
                "are not at services-enabled state on node %s. "
                "Application-apply rejected." % (app.name, active_controller.hostname))
            raise exception.LifecycleSemanticCheckException(
                "Application-apply rejected: operation is not allowed "
                "while the node {} not in {} state.".format(
                    active_controller.hostname, constants.VIM_SERVICES_ENABLED))

        # Check system type
        self._semantic_check_dc_system_type(app)

        # Check storage_conf.artifacts, before and regardless of the backends
        self._semantic_check_artifacts(conductor_obj.dbapi, app)

        # Check storage backends: availability, ESB required-field validation,
        # ESB secretRef resolvability, ESB backup StorageClass, and StorageClass
        # resolution/immutability.
        self._semantic_check_storage_backends()

        # Check vswitch configuration
        self._semantic_check_vswitch_config(conductor_obj.dbapi)

        # Check data network configuration
        self._semantic_check_datanetwork_config(conductor_obj.dbapi)

        # Check OIDC configuration when the feature is enabled
        self._semantic_check_oidc_config(conductor_obj.dbapi)

        # Check NetApp dual-SAN StorageClass sanType configuration
        self._semantic_check_netapp_san_storageclasses()

        # Check the masakari user overrides only use what the app supports
        self._semantic_check_masakari_overrides(conductor_obj.dbapi, app,
                                                hook_info)

    def _semantic_check_masakari_overrides(self, dbapi, app, hook_info,
                                           update=False):
        """Reject masakari user overrides that fight the bootstrap Job.

        The app owns the stx-compute segment and the operator makes any other
        segment with the openstack CLI. Fails a manual apply or update; on an
        automatic re-apply it only logs, since a failed check there would hold
        up the whole application re-apply.
        """
        # An update is checked even with the chart disabled, since the new
        # version can turn it on and the overrides are carried over.
        if not update and not cutils.is_chart_enabled(
                dbapi, app.name, app_constants.HELM_CHART_MASAKARI,
                common.HELM_NS_OPENSTACK):
            return

        # Read the overrides of the app passed in, not a lookup by name: on
        # apply that is the app being applied, on update the old app.
        try:
            override = dbapi.helm_override_get(
                app_id=app.id, name=app_constants.HELM_CHART_MASAKARI,
                namespace=common.HELM_NS_OPENSTACK)
        except exception.HelmOverrideNotFound:
            return
        user = yaml.safe_load(override.user_overrides or '') or {}
        if not isinstance(user, dict):
            return
        # Check for the key, not its value: helm drops a key set to null,
        # which removes the chart default just like an override would.
        bootstrap = user.get('bootstrap')
        manifests = user.get('manifests')

        errors = []
        if isinstance(manifests, dict) and 'job_bootstrap' in manifests:
            errors.append("manifests.job_bootstrap")
        exclude_hosts = None
        if 'bootstrap' in user and not isinstance(bootstrap, dict):
            errors.append("bootstrap")
        elif bootstrap:
            for key in ('script', 'enabled'):
                if key in bootstrap:
                    errors.append("bootstrap.%s" % key)
            structured = bootstrap.get('structured')
            if ('structured' in bootstrap and
                    not isinstance(structured, dict)):
                errors.append("bootstrap.structured")
                structured = None
            segments = (structured or {}).get('segments')
            if ('segments' in (structured or {}) and
                    not isinstance(segments, dict)):
                errors.append("bootstrap.structured.segments")
                segments = None
            for name, segment in (segments or {}).items():
                prefix = "bootstrap.structured.segments.%s" % name
                if name != app_constants.MASAKARI_SEGMENT_KEY:
                    errors.append(prefix)
                    continue
                if not isinstance(segment, dict):
                    errors.append(prefix)
                    continue
                for key in segment:
                    if key not in app_constants.MASAKARI_SEGMENT_USER_KEYS:
                        errors.append("%s.%s" % (prefix, key))
                exclude_hosts = segment.get('exclude_hosts')

        if exclude_hosts is not None:
            if (not isinstance(exclude_hosts, list) or
                    not all(isinstance(h, str) for h in exclude_hosts)):
                errors.append("%s must be a list of host names" %
                              app_constants.OVERRIDE_MASAKARI_EXCLUDE_HOSTS)
            else:
                known = {h.hostname for h in dbapi.ihost_get_list()}
                unknown = sorted(set(exclude_hosts) - known)
                if unknown:
                    # Not an error, so a host can be excluded before it's added.
                    LOG.warning("Masakari exclude_hosts names hosts that "
                                "don't exist: %s", ", ".join(unknown))

        if not errors:
            return

        msg = ("Unsupported masakari user overrides: %s. Make failover "
               "segments with the openstack CLI; the app only manages "
               "stx-compute. To keep hosts out of it, use %s; to stop the app "
               "managing it, set bootstrap.structured.segments.stx_compute."
               "enabled to false." %
               (", ".join(errors),
                app_constants.OVERRIDE_MASAKARI_EXCLUDE_HOSTS))
        if hook_info.mode == LifecycleConstants.APP_LIFECYCLE_MODE_MANUAL:
            raise exception.LifecycleSemanticCheckException(msg)
        LOG.error(msg)

    def _pre_update_check(self, conductor_obj, app, hook_info):
        """Semantic check for evaluating app manual update

        sysinv runs it on the applied app (FROM_APP) and then on the new
        app (TO_APP), the second time with conductor_obj None.

        :param conductor_obj: conductor object
        :param app: AppOperator.Application object
        :param hook_info: LifecycleHookInfo object

        """
        if (hook_info[LifecycleConstants.EXTRA] or {}).get(
                LifecycleConstants.FROM_APP):
            # application-update runs no apply check, so check the old
            # app's overrides here, before the update carries them over.
            # --reuse-user-overrides is not passed to the plugin, so with
            # false this can reject overrides that would not be carried
            # over. Remove the override before the update to get past it.
            self._semantic_check_masakari_overrides(
                conductor_obj.dbapi, app, hook_info, update=True)

    def _pre_remove_check(self, conductor_obj, app, hook_info):
        """Semantic check for evaluating app manual remove

        :param conductor_obj: conductor object
        :param app: AppOperator.Application object
        :param hook_info: LifecycleHookInfo object

        """

        # Check if all servers were deleted before removing application
        self._semantic_check_openstack_vms_created()

    def _semantic_check_openstack_vms_created(self):
        """Evaluate app remove conditions."""

        # Fail if any servers are loaded.
        if len(app_utils.get_server_list()) == 0:
            LOG.info("Openstack has no server created, proceeding with application remove")
        else:
            raise exception.LifecycleSemanticCheckException(
                "There are OpenStack instances created in the system."
                " Please delete all Openstack instances before removing the application")

    def _semantic_check_artifacts(self, dbapi, app):
        """Validate storage_conf.artifacts, whatever the storage backends.

        Blocking errors raise; an image without a digest and an artifact with
        no enabled consumer only warn. The chart still checks the final render.
        """
        found, entries = app_utils.get_user_override(
            app_constants.HELM_CHART_CINDER,
            app_constants.OVERRIDE_ARTIFACTS)
        if not found:
            return

        try:
            if entries is None:
                raise artifacts.ArtifactError(
                    app_constants.OVERRIDE_ARTIFACTS,
                    "artifacts is null; expected a list. Omit it or use [] "
                    "for no delivery")
            records = artifacts.normalize_artifacts(entries)
        except artifacts.ArtifactError as err:
            self._raise_artifact_error(err)

        if records:
            self._check_artifact_delivery(dbapi, app, records)
            self._warn_artifacts(dbapi, app, records)

    @staticmethod
    def _raise_artifact_error(err, component=None, record=None):
        if record is not None:
            # Name the artifact at fault, with its index in the list.
            err = artifacts.ArtifactError(
                record["config_path"], err.reason,
                name=record["display_name"], artifact_id=record["id"])
        msg = "Invalid artifact configuration"
        if component:
            label = app_constants.ARTIFACT_COMPONENT_POD_KEYS[
                component].replace("_", "-")
            msg += " for %s: %s" % (label, err)
        else:
            msg += ": %s" % err
        LOG.error(msg)
        raise exception.LifecycleSemanticCheckException(msg)

    def _check_artifact_delivery(self, dbapi, app, records):
        """Check what each consuming container would receive."""
        chart_paths = app_utils.get_cinder_chart_mount_paths()
        for component in app_constants.ARTIFACT_COMPONENTS:
            selected = [r for r in records if component in r["targets"]]
            if not selected:
                continue
            record = None
            try:
                if app_utils.is_cinder_component_enabled(
                        dbapi, app.name, component):
                    self._check_manual_pythonpath(component)
                mounts, volumes = app_utils.get_cinder_effective_mounts(
                    component, self._plugin_mounts(component))
                # One artifact at a time, so an error names the one that
                # introduces it.
                contributions = []
                for record in selected:
                    contributions.append(self._artifact_contribution(record))
                    artifacts.compose_component_delivery(
                        contributions, existing_mounts=mounts,
                        existing_volumes=volumes)
                    artifacts.check_reserved_destinations(
                        contributions[-1]["volumeMounts"], chart_paths)
            except artifacts.ArtifactError as err:
                self._raise_artifact_error(err, component, record)

    @staticmethod
    def _artifact_contribution(record):
        """The delivery the Cinder plugin generates for one artifact."""
        plugin = cinder.CinderHelm(None)
        if record["consumption"]["kind"] == app_constants.ARTIFACT_KIND_PYTHON:
            return plugin._build_python_contribution(record)
        return plugin._build_mounts_contribution(record)

    @staticmethod
    def _plugin_mounts(component):
        """The mounts the Cinder plugin generates for one consumer."""
        return cinder.CinderHelm(None)._get_mount_overrides(
            include_backup_mount=(
                component == app_constants.ARTIFACT_COMPONENT_BACKUP))

    @staticmethod
    def _check_manual_pythonpath(component):
        """The chart composes PYTHONPATH and only accepts a string."""
        key = app_constants.ARTIFACT_COMPONENT_POD_KEYS[component]
        config_path = "pod.env.%s.PYTHONPATH" % key
        found, manual = app_utils.get_user_override(
            app_constants.HELM_CHART_CINDER, config_path)
        if found and manual is not None and not isinstance(manual, str):
            raise artifacts.ArtifactError(
                config_path,
                "expected a string, got %s" % type(manual).__name__)

    @staticmethod
    def _warn_artifacts(dbapi, app, records):
        enabled = {}
        for record in records:
            label = "%s [%s] (id=%s)" % (
                record["config_path"], record["display_name"], record["id"])
            if not artifacts.is_digest_pinned(record["image"]):
                LOG.warning("%s: image %s has no immutable digest; it is "
                            "used as declared", label, record["image"])

            for component in record["targets"]:
                if component not in enabled:
                    enabled[component] = app_utils.is_cinder_component_enabled(
                        dbapi, app.name, component)
            if not any(enabled[c] for c in record["targets"]):
                LOG.warning("%s: none of the selected consumers (%s) is "
                            "enabled; the artifact is accepted but not "
                            "delivered", label, ", ".join(record["targets"]))

    def _semantic_check_storage_backends(self):
        """Pre-apply semantic checks for all storage backends.

        Generic orchestrator for every storage-backend validator (strict and
        ESB). Strict backend availability is probed once via
        ``_is_strict_backend_available()`` and shared with the availability
        sub-check.

        Sub-checks, in order:

        - ``_semantic_check_reserved_backend_names()`` fails fast when a
          user-defined (ESB) backend in ``storage_conf.backends_conf``
          collides with a reserved storage class name (currently
          ``netapp-nfs``, ``netapp-iscsi``, ``netapp-fc``).
        - ``_semantic_check_storage_backend_available()`` verifies that at least
          one storage backend (strict or ESB) is available and ready, and
          validates the required fields (``protocol``) of every enabled
          non-strict ESB backend.
        - ``_semantic_check_secretref()`` verifies that every non-empty
          ``secretRef`` references an existing Kubernetes Secret and that every
          declared Secret key exists.
        - ``_semantic_check_backend_storageclass()`` validates StorageClass
          resolution (fail-fast) and immutability for PVC-backed charts.

        Blocking rules:
        - Reserved-name collisions always block, before any other
          storage-backend validation runs, so operators see a precise
          cause rather than cascading errors from the downstream checks
          that silently filter strict-named ``backends_conf`` entries.
        - Availability / required-field failures block only when no strict
          backend independently satisfies availability (a valid strict backend
          downgrades invalid ESB entries to a log).
        - secretRef and ESB backup StorageClass failures always block when they
          occur (i.e. when an ESB backend is in use), regardless of strict
          backend availability.
        - StorageClass resolution/immutability failures always block.

        Raises:
            LifecycleSemanticCheckException: If any sub-check fails per the
                blocking rules above.
        """
        self._semantic_check_reserved_backend_names()
        strict_available, status = self._is_strict_backend_available()
        self._semantic_check_storage_backend_available(strict_available, status)
        self._semantic_check_secretref()
        self._semantic_check_backend_storageclass()

    def _semantic_check_reserved_backend_names(self):
        """Reject user-defined cinder backends that collide with reserved
        storage class names.

        ``storage_conf.backends_conf`` is the user-defined (ESB) backend
        list: every entry there declares a Cinder volume backend
        configured by the operator. Names in
        ``app_constants.RESERVED_STORAGE_CLASS_NAMES`` (currently
        ``netapp-nfs``, ``netapp-iscsi`` and ``netapp-fc``) are reserved
        for the strict backends. Reusing any of them for an
        operator-defined backend creates ambiguity between the genuine
        strict backend and the user-configured one, so this check rejects
        the application-apply. The reserved set may grow over time.

        Matching is case-insensitive and exact against
        ``app_constants.RESERVED_STORAGE_CLASS_NAMES``.

        Scope note: Only ``storage_conf.backends_conf[].name`` is validated.
        A reserved name appearing in ``storage_conf.storage_backends``,
        ``storage_conf.volume_storage_class_priority``,
        ``storage_conf.backup_storage_class_priority`` or
        ``conf.cinder.DEFAULT.default_volume_type`` is a legitimate reference
        to the strict backend (which may or may not be available — that is
        the concern of the availability check) and is not rejected here.

        Raises:
            LifecycleSemanticCheckException: When at least one entry in
                ``storage_conf.backends_conf`` has a ``name`` that collides
                with a reserved storage class name.
        """
        backends_conf_list = app_utils._get_value_from_application(
            default_value=[],
            chart_name=app_constants.HELM_CHART_CINDER,
            override_name=app_constants.OVERRIDE_BACKENDS_CONF,
        )

        # Defensive: an operator may hand in a malformed override. Non-list
        # payloads are not iterated as backends; the availability check will
        # surface a more targeted error if needed.
        if not isinstance(backends_conf_list, list):
            return

        # Preserve the operator's original spelling in the error message so
        # the offending token can be located verbatim in their overrides,
        # and deduplicate case variants to avoid a noisy report when the
        # same reserved name is repeated.
        seen = set()
        violations = []
        for entry in backends_conf_list:
            if not isinstance(entry, dict):
                continue
            if not app_utils.is_reserved_storage_class_name(entry.get("name")):
                continue
            name = entry["name"]
            if name in seen:
                continue
            seen.add(name)
            violations.append(name)

        if not violations:
            return

        reserved_list = ", ".join(
            sorted(app_constants.RESERVED_STORAGE_CLASS_NAMES))
        offending = ", ".join(f"'{n}'" for n in violations)
        noun = "name" if len(violations) == 1 else "names"
        msg = (
            f"Storage class {noun} {offending} is reserved and cannot be "
            "used for a user-defined cinder backend. "
            f"Reserved names: {reserved_list}."
        )
        LOG.error(msg)
        raise exception.LifecycleSemanticCheckException(msg)

    def _is_strict_backend_available(self):
        """Probe strict (native) storage backend availability.

        Centralizes availability detection for the strict backends (Rook Ceph
        with fsid + manager API, and NetApp NFS/iSCSI/FC) so the orchestrator
        can compute it once and share it with every ESB sub-check.

        Returns:
            tuple[bool, str]: ``(available, status)`` where ``available`` is True
            when at least one strict backend is available and ready, and
            ``status`` is a human-readable summary of the probes (reused in the
            "no storage backends available" error message).
        """
        status = ""
        fsid_available = False
        rook_api_available = False
        backend_available = False
        rook_ceph_available, _ = app_utils.is_ceph_backend_available(
            ceph_type=constants.SB_TYPE_CEPH_ROOK
        )
        netapp_backends_available = app_utils.check_netapp_backends()
        netapp_nfs_available = netapp_backends_available.get(
            app_constants.NETAPP_NFS_BACKEND_NAME,
            False
        )
        netapp_iscsi_available = netapp_backends_available.get(
            app_constants.NETAPP_ISCSI_BACKEND_NAME,
            False
        )
        netapp_fc_available = netapp_backends_available.get(
            app_constants.NETAPP_FC_BACKEND_NAME,
            False
        )
        status = f"rook_ceph_available={rook_ceph_available}, " \
                 f"netapp_nfs_available={netapp_nfs_available}, " \
                 f"netapp_iscsi_available={netapp_iscsi_available}, " \
                 f"netapp_fc_available={netapp_fc_available}"
        if rook_ceph_available:
            rook_api_available = app_utils.is_rook_ceph_api_available()
            fsid_available = app_utils.get_ceph_fsid() is not None
            backend_available = rook_api_available and fsid_available
            status += f", fsid_available={fsid_available}, " \
                      f"rook_api_available={rook_api_available}"

        if netapp_nfs_available:
            backend_available = True
        elif netapp_iscsi_available:
            backend_available = True
        elif netapp_fc_available:
            backend_available = True

        return backend_available, status

    def _semantic_check_storage_backend_available(self, strict_available,
                                                  status):
        """Checks if at least one of the supported storage backends
        is available and ready for openstack deployment.

        Extended for ESB: each enabled non-strict storage_backends entry must
        have a matching backends_conf entry with a valid protocol.
        A valid ESB entry counts as an available backend.
        When no backend is available the apply is blocked and the ESB validation
        errors are appended to the message. When a valid backend is available,
        invalid ESB entries are logged but do not block apply.

        Args:
            strict_available: Whether a strict backend is available (probed once
                by ``_is_strict_backend_available()``).
            status: Human-readable strict backend probe summary.

        Raises:
            LifecycleSemanticCheckException: no storage backend available for
                                             openstack deployment.
        """
        esb_available, esb_errors = self._validate_esb_backend_configs()
        backend_available = strict_available or esb_available

        if not backend_available:
            err_msg = "No storage backends available and ready for openstack " \
                      f"deployment. status: {status}"
            if esb_errors:
                err_msg += " ESB backend validation errors: " + \
                    "; ".join(esb_errors)
            LOG.error(f"{err_msg}")
            raise exception.LifecycleSemanticCheckException(err_msg)

        # A valid backend is available: ESB validation errors (if any) are
        # logged but do not block apply, since strict or other ESB backends
        for esb_error in esb_errors:
            LOG.error(
                "Ignoring invalid ESB backend configuration because a valid "
                f"storage backend is available: {esb_error}")

    def _validate_esb_backend_configs(self):
        """Validate enabled non-strict (ESB) storage_backends entries.

        For each enabled entry in ``storage_conf.storage_backends`` whose name is
        not a strict-backend name, looks up the matching
        ``storage_conf.backends_conf`` entry and validates its required fields.
        The ``volume_backend`` dict is treated as an opaque pass-through and its
        contents are not validated.


        Returns:
            tuple[bool, list[str]]: ``(available, errors)`` where ``available``
            is True when at least one enabled ESB backend passed validation, and
            ``errors`` is the list of human-readable validation errors for the
            enabled ESB backends that failed.
        """
        errors = []
        available = False

        enabled_backends = app_utils.get_enabled_storage_backends_from_override()
        backends_conf = app_utils.get_backends_conf()

        for name in enabled_backends:
            if app_utils.is_strict_backend(name):
                # Strict backends use their own auto-detection logic; any
                # matching backends_conf entry is silently ignored.
                continue

            entry = backends_conf.get(name)
            if not entry:
                errors.append(
                    f"ESB [{name}]: no matching storage_conf.backends_conf "
                    "entry found. Every non-strict backend enabled in "
                    "storage_conf.storage_backends requires a backends_conf "
                    "entry declaring at least a supported 'protocol'")
                continue

            entry_errors = self._validate_esb_entry(name, entry)
            if entry_errors:
                errors.extend(entry_errors)
            else:
                available = True

        return available, errors

    def _validate_esb_entry(self, name, entry):
        """Validate the required fields of a single ESB backends_conf entry.

        Args:
            name: The backend name (matches the storage_backends entry).
            entry: The backends_conf entry dict.

        Returns:
            list[str]: Validation errors for this entry (empty when valid).
        """
        errors = []
        valid_protocols = sorted(app_constants.VALID_ESB_PROTOCOLS)

        protocol = entry.get("protocol")
        if not protocol:
            errors.append(
                f"ESB [{name}]: missing required field 'protocol' "
                f"(one of {valid_protocols}).")
        elif protocol == "rbd":
            # rbd is internal-only: it represents the ceph strict backend's
            # contribution to active_protocols and cannot be declared by
            # operators in backends_conf.
            errors.append(
                f"ESB [{name}]: protocol 'rbd' is internal-only and cannot be "
                f"declared by operators. Valid protocols: {valid_protocols}.")
        elif protocol not in app_constants.VALID_ESB_PROTOCOLS:
            errors.append(
                f"ESB [{name}]: invalid protocol '{protocol}'. "
                f"Valid protocols: {valid_protocols}.")

        # k8s_storage_class is intentionally NOT required here. A missing (or
        # 'none') value simply means the backend does not provision PVCs, which
        # is valid for a pure Cinder volume backend (e.g. iSCSI/FC over the
        # network). When a StorageClass is actually needed, the failure is
        # raised by the context that needs it:
        #   - PVC provisioning (MariaDB/RabbitMQ/Glance-PVC/Nova-PVC) ->
        #     _check_storageclass_resolution()

        return errors

    def _semantic_check_secretref(self):
        """Validate ESB credential injection via secretRef.

        For each enabled non-strict backend whose backends_conf entry declares a
        non-empty ``secretRef``, verifies that:

        - ``secretRef.name`` references an existing Kubernetes Secret in the
          namespace given by ``secretRef.namespace`` (defaulting to the
          openstack namespace when omitted), and
        - every right-hand-side key declared in ``secretRef.keys`` exists in the
          referenced Secret.

        A secretRef is only declared on an ESB backend that is in use, so any
        failure here always blocks apply, regardless of whether a strict backend
        is also available.

        Raises:
            LifecycleSemanticCheckException: If a referenced Secret does not
                exist or a declared key is missing.
        """
        enabled_backends = app_utils.get_enabled_storage_backends_from_override()
        backends_conf = app_utils.get_backends_conf()

        errors = []
        kube = None
        for name in enabled_backends:
            if app_utils.is_strict_backend(name):
                continue

            entry = backends_conf.get(name)
            if not entry:
                # Missing backends_conf entry is reported by the availability
                # check; nothing to validate here.
                continue

            secret_ref = entry.get("secretRef")
            if not secret_ref:
                # secretRef is optional and may be {} / absent.
                continue

            secret_name = secret_ref.get("name")
            keys = secret_ref.get("keys") or {}
            namespace = (secret_ref.get("namespace")
                         or app_constants.HELM_NS_OPENSTACK)

            if not secret_name:
                errors.append(
                    f"ESB [{name}]: secretRef is declared but is missing the "
                    "required 'name' field.")
                continue

            if kube is None:
                kube = kubernetes.KubeOperator()

            try:
                secret = kube.kube_get_secret(secret_name, namespace)
            except Exception as e:
                errors.append(
                    f"ESB [{name}]: unable to read Secret '{secret_name}' in "
                    f"namespace '{namespace}': {e}")
                continue

            if secret is None:
                errors.append(
                    f"ESB [{name}]: Secret '{secret_name}' not found in "
                    f"namespace '{namespace}'. Create the Secret before "
                    "applying the application.")
                continue

            # Report missing keys in a incomplete or empty Secret
            secret_data = getattr(secret, "data", None) or {}

            missing_keys = sorted(
                {secret_key for secret_key in keys.values()
                 if secret_key not in secret_data}
            )
            if missing_keys:
                errors.append(
                    f"ESB [{name}]: Secret '{secret_name}' in namespace "
                    f"'{namespace}' is missing required key(s): "
                    f"{', '.join(missing_keys)}.")

        if errors:
            raise exception.LifecycleSemanticCheckException("; ".join(errors))

    def _semantic_check_oidc_config(self, dbapi):
        """Validate Dex enablement, endpoint domain availability,
        mandatory OIDC parameters and Dex health.

        Args:
            dbapi: Sysinv DB connection used to query service parameters.

        Raises:
            LifecycleSemanticCheckException: Missing the endpoint_domain
              configuration for OpenStack, mandatory for DEX integration.
            LifecycleSemanticCheckException: Missing OIDC parameters on subcloud.
            LifecycleSemanticCheckException: Dex health check failed.
        """
        if is_dex_enabled():
            if not get_endpoint_domain(dbapi):
                raise exception.LifecycleSemanticCheckException(
                    "Missing the endpoint_domain configuration for OpenStack,"
                    " mandatory for DEX integration.")

            if not oidc_parameters_exist(dbapi):
                raise exception.LifecycleSemanticCheckException("Missing OIDC parameters.")

            if not check_dex_healthy(dbapi, True):
                raise exception.LifecycleSemanticCheckException("Dex health check failed.")

    def _get_vswitch_label_combinations(self):
        return app_constants.VSWITCH_ALLOWED_COMBINATIONS

    def _semantic_check_vswitch_config(self, dbapi):

        labels, conflicts = app_utils.get_system_vswitch_labels(
            dbapi, self._get_vswitch_label_combinations())

        if len(conflicts) == 0:
            if len(labels) == 0:
                raise exception.LifecycleSemanticCheckException(
                    "There are no openstack-enabled compute nodes")
        elif app_constants.VSWITCH_LABEL_NONE in conflicts:
            conflicts.remove(app_constants.VSWITCH_LABEL_NONE)
            if len(conflicts) == 0:
                if len(labels) == 0:
                    raise exception.LifecycleSemanticCheckException(
                        "None of the openstack-enabled compute nodes have vswitch configured")
                else:
                    raise exception.LifecycleSemanticCheckException(
                        "There are openstack-enabled compute nodes with no vswitch configuration")
            else:
                raise exception.LifecycleSemanticCheckException(
                    "There are openstack-enabled compute nodes with no vswitch configuration "
                    "and there are conflicting vswitch configurations: "
                    f"{', '.join(sorted(conflicts))}")
        elif len(conflicts) >= 1:
            raise exception.LifecycleSemanticCheckException(
                "There are conflicting vswitch configurations: "
                f"{', '.join(sorted(conflicts))}")

    def _semantic_check_datanetwork_config(self, dbapi):
        hosts = dbapi.ihost_get_list()
        labels = dbapi.label_get_all()

        labels_by_host = app_utils.get_labels_by_host(labels)
        enabled_hosts = app_utils.get_openstack_enabled_compute_nodes(hosts, labels_by_host)

        db_ifdatanets = app_utils.get_interface_datanets(dbapi)

        hosts_without_ifdatanets = set()
        hosts_by_id = dict()
        for host in enabled_hosts:
            hosts_by_id[host.id] = host
            hosts_without_ifdatanets.add(host.id)

        datanets_by_iface = dict()
        conflicted_ifaces = dict()
        conflicted_iface_hosts = set()
        for if_datanet in db_ifdatanets:
            if if_datanet.forihostid not in hosts_by_id:
                continue
            hosts_without_ifdatanets.discard(if_datanet.forihostid)
            ifdn_list = datanets_by_iface.setdefault(if_datanet.interface_id, [])
            ifdn_list.append(if_datanet)
            if len(ifdn_list) == 2:
                # Comparison is made this way because if the interface has more than 1 associated
                # datanet, it has to be placed in conflicted_ifaces just once. Since ifdn_list is
                # incremented 1 by 1, if len(ifdn_list) is any number greater than 2, it means at
                # some point it was 2, so the interface has already been placed in the dict.
                conflicted_ifaces[if_datanet.interface_id] = {"host": if_datanet.forihostid,
                                                              "ifname": if_datanet.ifname}
                conflicted_iface_hosts.add(if_datanet.forihostid)

        if conflicted_ifaces:
            # If there are more than MAX_HOSTS_FOR_DETAILED_MSG hosts with conflicted interfaces,
            # format exception message with host count only, to avoid too long messages.
            if (count := len(conflicted_iface_hosts)) > self.MAX_HOSTS_FOR_DETAILED_MSG:
                raise exception.LifecycleSemanticCheckException(
                    f"There are {count} hosts in which multiple data networks are associated with "
                    "the same interface")
            items = []
            for iface_id, data in conflicted_ifaces.items():
                datanets = [dn.datanetwork_name for dn in datanets_by_iface[iface_id]]
                host = hosts_by_id[data['host']].hostname
                text = f"{data['ifname']} in {host} ({', '.join(datanets)})"
                items.append(text)
            raise exception.LifecycleSemanticCheckException(
                f"Interfaces cannot have multiple associated data networks: {', '.join(items)}")

        if (count := len(hosts_without_ifdatanets)) > 0:
            # If there are more than MAX_HOSTS_FOR_DETAILED_MSG hosts without associated datanets,
            # format exception message with host count only, to avoid too long messages.
            if count > self.MAX_HOSTS_FOR_DETAILED_MSG:
                raise exception.LifecycleSemanticCheckException(
                    f"There are {count} hosts in which no data network is "
                    "associated with an interface")
            sorted_hosts = sorted(hosts_without_ifdatanets)
            raise exception.LifecycleSemanticCheckException(
                "The following hosts have no data networks associated with interfaces: "
                f"{', '.join([hosts_by_id[id].hostname for id in sorted_hosts])}")

    def _post_upload_ldap_actions(self, app):
        """Perform post upload LDAP-related actions.

        On a central cloud (system controller), create the LDAP group
        'openstack' so that it gets synced to subclouds. On non-central
        systems, this is a no-op since the pre-apply flow handles
        LDAP group creation.

        :param app: AppOperator.Application object
        """
        if not app_utils.is_central_cloud():
            return

        group_exists = ldap.check_group(
            app_constants.CLIENTS_WORKING_DIR_GROUP
        )
        if not group_exists:
            status = ldap.add_group(app_constants.CLIENTS_WORKING_DIR_GROUP)
            if not status:
                LOG.error(
                    "Failed to create LDAP group '%s' on central cloud "
                    "during app upload. Subclouds will not be able to "
                    "apply %s until this group is created.",
                    app_constants.CLIENTS_WORKING_DIR_GROUP,
                    app.name
                )

    def _pre_apply_ldap_actions(self, app):
        """Perform pre apply LDAP-related actions.

        :param app: AppOperator.Application object
        :raises KubeAppApplyFailure: If at least one application specific
                                     resource fails to be created.
        """

        # Create group `openstack`. If in a subcloud, just notify the group
        # should be created in the controller.
        group_exists = ldap.check_group(
            app_constants.CLIENTS_WORKING_DIR_GROUP
        )
        if not group_exists:
            if app_utils.is_subcloud():
                raise exception.KubeAppApplyFailure(
                    name=app.name,
                    version=app.version,
                    reason=(
                        "When in a subcloud, a LDAP group named \"openstack\" "
                        "with gid \"1001\" should be added in the controller."
                    )
                )
            else:
                status = ldap.add_group(app_constants.CLIENTS_WORKING_DIR_GROUP)
                if not status:
                    raise exception.KubeAppApplyFailure(
                        name=app.name,
                        version=app.version,
                        reason=(
                            "Unable to create application specific resource: "
                            f"Group `{app_constants.CLIENTS_WORKING_DIR_GROUP}` "
                            "(LDAP)."
                        )
                    )

        # Get clients' working directory path.
        # (It can be either the default or a user-defined one)
        working_directory = app_utils.get_clients_working_directory()

        # If it's a user-defined working directory path,
        # delete the default one to avoid leftovers.
        if (
            Path(app_constants.CLIENTS_WORKING_DIR).exists()
            and working_directory != app_constants.CLIENTS_WORKING_DIR
        ):
            app_utils.delete_clients_working_directory(
                path=app_constants.CLIENTS_WORKING_DIR
            )

        # Finally, create the clients' working directory.
        status = app_utils.create_clients_working_directory(
            path=working_directory
        )
        if not status:
            raise exception.KubeAppApplyFailure(
                name=app.name,
                version=app.version,
                reason=(
                    "Unable to create application specific resource: "
                    "OpenStack clients' working directory "
                    f"`{working_directory}`."
                )
            )

    def _post_remove_ldap_actions(self):
        """Perform post remove LDAP-related actions."""

        # Try to delete the OpenStack clients' working directory.
        # If successful, also delete group `openstack`.
        status = app_utils.delete_clients_working_directory()
        if status:
            group_exists = ldap.check_group(
                app_constants.CLIENTS_WORKING_DIR_GROUP
            )
            if group_exists:
                ldap.delete_group(app_constants.CLIENTS_WORKING_DIR_GROUP)

    def _pre_update_actions(self, app):
        """Perform all pre update actions.

        :param conductor_obj: conductor object
        :param app: AppOperator.Application object

        """
        images_base_dir = app.sync_imgfile.split(app.name)[0]
        app_version_list = sorted(
            app_utils.get_app_version_list(images_base_dir, app.name)
        )
        if len(app_version_list) <= 1:
            # Pre-update actions aren't required for apply operations
            return
        self._pre_update_backup_actions(app)
        self._pre_update_cleanup_actions(app)

    def _delete_cinder_helmrelease_for_chart_rename(self, app):
        """Let Flux adopt the Cinder release when the chart name changes.

        When an application update changes the chart name of the Cinder
        HelmRelease, Flux uninstalls the existing Helm release before
        installing the new one. That runs the pre-delete hooks of the
        chart and recreates every resource, causing an outage. Deleting
        the suspended HelmRelease here, right before the new manifest is
        applied, makes Flux upgrade the existing release instead.

        Nothing is done when the HelmRelease does not exist or already
        uses the chart name of the new application version.

        The helper logs Kubernetes API errors and reports them as None.
        That is turned into KubeAppApplyFailure here, so the update
        aborts and starts the recovery, which is safer than applying the
        new manifest while the old HelmRelease is still present.

        :param app: AppOperator.Application object

        """
        release = app_constants.FLUXCD_HELMRELEASE_CINDER
        desired_chart = app_utils.get_helmrelease_chart_name(
            app.name, app.version, release)
        if not desired_chart:
            LOG.warning("Cannot read the chart name of the %s HelmRelease "
                        "for %s %s, skipping the chart rename handling",
                        release, app.name, app.version)
            return

        LOG.info("Desired chart of the %s HelmRelease for %s %s is %s",
                 release, app.name, app.version, desired_chart)
        result = app_utils.delete_helmrelease_for_chart_rename(
            release, desired_chart)
        if result is None:
            raise exception.KubeAppApplyFailure(
                name=app.name,
                version=app.version,
                reason=(
                    f"The {release} HelmRelease could not be deleted for "
                    f"the chart rename, see the sysinv log."
                )
            )
        elif result:
            LOG.info("The %s HelmRelease was deleted, Flux will upgrade the "
                     "existing release with chart %s",
                     release, desired_chart)

    def _pre_update_cleanup_actions(self, app):
        """Perform pre update cleanup actions.

        :param app: AppOperator.Application object
        """
        self._delete_cinder_helmrelease_for_chart_rename(app)

    def _get_mariadb_snapshot_ready_timeout(self, app):
        """Return the seconds the pre-update MariaDB snapshots may take to
        become readyToUse.

        Read from the mariadb user overrides of the app being applied by the
        update (sysinv has already carried them over from the running app),
        else MARIADB_SNAPSHOT_READY_TIMEOUT. A key set to null counts as not
        set, as Helm removes it. 0 means do not wait.

        :param app: AppOperator.Application object
        :raises LifecycleSemanticCheckException: if the override is not a
            whole number of seconds, 0 or more
        """
        key = app_constants.OVERRIDE_MARIADB_SNAPSHOT_READY_TIMEOUT
        try:
            found, timeout = app_utils.get_user_override(
                app_constants.HELM_CHART_MARIADB, key, app_id=app.id)
        except exception.HelmOverrideNotFound:
            found, timeout = False, None
        if not found or timeout is None:
            return app_constants.MARIADB_SNAPSHOT_READY_TIMEOUT
        # bool is a subclass of int, but YAML true/false is not a timeout.
        if isinstance(timeout, bool) or not isinstance(timeout, int) or \
                timeout < 0:
            raise exception.LifecycleSemanticCheckException(
                f"Invalid mariadb user override {key}: {timeout!r}. Set a "
                f"whole number of seconds, 0 or more (0 skips the wait), or "
                f"remove it to use the default of "
                f"{app_constants.MARIADB_SNAPSHOT_READY_TIMEOUT}s. The update "
                f"stops before any snapshot or chart is changed.")
        return timeout

    def _pre_update_backup_actions(self, app):
        """Perform pre update backup actions.

        Takes a fresh snapshot of every mariadb-server PVC before the update
        changes anything, so a recovery can restore the database as it was
        when this update started:

        1. Read the snapshot wait time
           (storage_conf.pre_update_snapshot.ready_timeout), then resolve the
           VolumeSnapshotClass of every PVC, so an invalid wait time or a
           missing class fails the update before any snapshot is touched.
        2. For every PVC, delete the snapshot an earlier update left behind
           (the names are fixed) and create a new one annotated with this
           update's sysinv app id and version. Recovery only restores
           snapshots carrying the id of the update it recovers from.
        3. Wait until every snapshot is readyToUse, against one deadline for
           the whole set; the snapshots are created first so they are taken
           in parallel. A wait time of 0 skips this step with a warning.

        If any step fails, the snapshots this update created are deleted, so
        the recovery finds none of its own and leaves MariaDB untouched
        (nothing has been applied yet), and the update fails.

        :param app: AppOperator.Application object
        :raises LifecycleSemanticCheckException: if a snapshot cannot be
            taken
        """
        # Create mariadb's PVC snapshots using a VolumeSnapshotClass that
        # matches the PVC's actual CSI backend, rather than assuming Ceph RBD.
        #
        # A VolumeSnapshotClass can only snapshot a PVC when its ``driver``
        # matches the CSI driver that provisioned the PVC. Hardcoding the Ceph
        # "rbd-snapshot" class (driver rbd.csi.ceph.com) breaks on backends
        # such as NetApp/Trident: the snapshot never becomes ready, which wedges
        # the PVC and blocks upgrade rollback. So the class is discovered from
        # the PVC's provisioner instead.
        timeout = self._get_mariadb_snapshot_ready_timeout(app)
        nc = max(1, app_utils.get_num_provisioned_controllers())
        # Legacy Ceph behaviour: when the PVC is on the Rook Ceph RBD backend
        # but no VolumeSnapshotClass exists yet, create_pvc_snapshot()
        # auto-creates this one. Preserved unchanged for Rook Ceph deployments.
        CEPH_RBD_SNAPSHOT_CLASS_NAME = "rbd-snapshot"

        snapshots = []
        for i in range(0, nc):
            pvc_name = f"mysql-data-mariadb-server-{i}"
            snapshot_name = f"snapshot-of-{pvc_name}"

            provisioner = get_pvc_provisioner(pvc_name)
            snapshot_class = get_snapshot_class_for_provisioner(provisioner)

            if not snapshot_class:
                if provisioner == app_constants.CEPH_ROOK_RBD_DRIVER:
                    # Rook Ceph RBD without an existing class: let
                    # create_pvc_snapshot()/check_and_create_rook_ceph_snapshot_class()
                    # auto-create the Rook Ceph class, as it did before this fix.
                    snapshot_class = CEPH_RBD_SNAPSHOT_CLASS_NAME
                else:
                    # No VolumeSnapshotClass matches this PVC's backend and it
                    # is not a Ceph backend we know how to create one for.
                    # Fail the pre-update snapshot rather than create an
                    # incompatible class that can never become ready (which
                    # would wedge the PVC and defeat rollback). A backend with
                    # no VolumeSnapshotClass is not properly configured for a
                    # snapshot-backed upgrade.
                    raise exception.LifecycleSemanticCheckException(
                        f"Cannot take a pre-update snapshot of PVC "
                        f"'{pvc_name}': no VolumeSnapshotClass is available for "
                        f"its storage backend (provisioner "
                        f"'{provisioner or 'unknown'}'). Configure a "
                        f"VolumeSnapshotClass whose driver matches this "
                        f"provisioner before upgrading.")
            snapshots.append((pvc_name, snapshot_name, snapshot_class))

        annotations = {
            app_constants.MARIADB_SNAPSHOT_UPDATE_APP_ID_ANNOTATION:
                str(app.id),
            app_constants.MARIADB_SNAPSHOT_UPDATE_APP_VERSION_ANNOTATION:
                str(app.version),
        }
        # The deletes share the wait time, but must always be limited: they
        # wait for the old snapshot to be gone before the create.
        delete_timeout = (timeout or
                          app_constants.MARIADB_SNAPSHOT_READY_TIMEOUT)
        created = []
        error = None
        for pvc_name, snapshot_name, snapshot_class in snapshots:
            # The snapshot names are fixed, so remove the one an earlier
            # update left behind; otherwise the create fails and only the
            # old snapshot would be kept.
            if not app_utils.delete_snapshot(snapshot_name,
                                             ignore_not_found=True,
                                             timeout=delete_timeout):
                error = (f"could not delete the previous snapshot "
                         f"'{snapshot_name}'")
                break
            LOG.info(f"Trying to take a snapshot from PVC {pvc_name} using "
                     f"snapshot class '{snapshot_class}'")
            if not app_utils.create_pvc_snapshot(
                    snapshot_name, pvc_name, snapshot_class,
                    path=app.inst_path, annotations=annotations):
                # The snapshot may exist even though the call failed (e.g.
                # the temporary file could not be removed), so delete it.
                app_utils.delete_snapshot(snapshot_name,
                                          ignore_not_found=True,
                                          timeout=delete_timeout)
                error = f"could not create snapshot '{snapshot_name}'"
                break
            created.append((pvc_name, snapshot_name))

        if error is None and timeout == 0:
            LOG.warning(
                f"{app_constants.OVERRIDE_MARIADB_SNAPSHOT_READY_TIMEOUT} is "
                f"0: not waiting for the pre-update MariaDB snapshots to be "
                f"ready to use. A recovery of this update may restore from a "
                f"snapshot that is not ready yet.")
        elif error is None:
            LOG.info(f"Waiting up to {timeout}s for the pre-update MariaDB "
                     f"snapshots to be ready to use")
            deadline = time.monotonic() + timeout
            for pvc_name, snapshot_name in created:
                remaining = max(1, int(deadline - time.monotonic()))
                if not app_utils.wait_for_snapshot_ready(snapshot_name,
                                                         remaining):
                    error = (f"snapshot '{snapshot_name}' was not ready to "
                             f"use within {timeout}s")
                    break

        if error is None:
            return

        # Leave no snapshot of this update behind, so the recovery restores
        # nothing: the database has not been changed yet.
        for _, snapshot_name in created:
            app_utils.delete_snapshot(snapshot_name, ignore_not_found=True,
                                      timeout=delete_timeout)
        raise exception.LifecycleSemanticCheckException(
            f"Cannot take the pre-update MariaDB snapshots: {error}. The "
            f"update stops before any chart is updated; see sysinv.log for "
            f"the kubectl error and check the snapshot backend of the "
            f"mysql-data-mariadb-server PVCs before retrying.")

    @staticmethod
    def _is_failed_update_version(app, hook_info):
        """Whether this recover dispatch carries the version that failed.

        The recover hook is raised twice with the same 'extra' payload: once
        with the version the update failed on, and once, after the recovery
        has completed, with the version that was restored.
        ``EXTRA[FROM_APP_VERSION]`` names the failed version in both, so
        comparing it against the dispatched application tells the two apart.

        Falls back to True when the information is unavailable, so a missing
        payload retires the failed version's playbooks rather than silently
        leaving them behind.

        Args:
            app (AppOperator.Application): Application being dispatched
            hook_info (LifecycleHookInfo): Recover hook info

        Returns:
            bool: True if ``app`` is the version the update failed on.
        """
        try:
            failed_version = hook_info[LifecycleConstants.EXTRA][
                LifecycleConstants.FROM_APP_VERSION]
        except (KeyError, TypeError):
            LOG.warning("Recover hook carried no %s; assuming %s is the "
                        "failed version",
                        LifecycleConstants.FROM_APP_VERSION, app.version)
            return True
        return app.version == failed_version

    def _recover_actions(self, app_op, app, hook_info):
        """Perform all recover actions.

        Args:
            app_op (AppOperator): System Inventory AppOperator object
            app (AppOperator.Application): Application we are recovering from
            hook_info (LifecycleHookInfo): Recover hook info. Used to tell the
                two recover dispatches apart; see _is_failed_update_version.
        """
        # The recover hook is dispatched twice with the same payload: once
        # carrying the failed version (the genuine recover) and once, after the
        # recovery has completed, carrying the version that was restored. The
        # MariaDB PVC restore is destructive (it deletes and recreates the PVCs
        # and rescales the StatefulSet), so running it on the second dispatch
        # would undo the freshly reinstalled MariaDB, scaling it back down and
        # re-restoring already-restored data. The same guard applies to
        # playbook undeployment below, so evaluate it once and reuse it.
        is_failed_update_version = self._is_failed_update_version(app,
                                                                  hook_info)
        if is_failed_update_version:
            self._recover_backup_snapshot(app)
        else:
            LOG.info("Skipping MariaDB PVC restore for %s %s: this recover "
                     "dispatch carries the recovered version, not the failed "
                     "one", app.name, app.version)
        self._recover_app_resources_failed_update(app_op, app)

        # Retire the failed version's playbooks and promote the retained
        # generation into 'current'. This is deliberately driven from here
        # rather than from _recover_app_resources_failed_update: that method
        # returns early when only one application version is present on the
        # system, and playbook retirement must not be conditional on whether
        # the FluxCD resource recovery was able to proceed.
        #
        # Guarded because the hook is dispatched twice. Undeploying on the
        # second dispatch would remove the tree belonging to the version that
        # was just recovered to and unlink 'current' along with it.
        if is_failed_update_version:
            self._undeploy_ansible(app)
        else:
            LOG.info("Skipping playbook undeployment for %s %s: this recover "
                     "dispatch carries the recovered version, not the failed "
                     "one", app.name, app.version)

    def _recover_app_resources_failed_update(self, app_op, app):
        """Perform resource recover after failed update

        Args:
            app_op (AppOperator): System Inventory AppOperator object
            app (AppOperator.Application): Application we are recovering from
        """

        images_base_dir = app.sync_imgfile.split(app.name)[0]
        app_version_list = sorted(
            app_utils.get_app_version_list(images_base_dir, app.name)
        )
        if len(app_version_list) == 1:
            LOG.error(f"Can't recover resources, only version "
                      f"{app_version_list[0]} of {app.name} application is "
                      "available on the system")
            return
        elif len(app_version_list) == 0:
            LOG.error(f"Can't recover resources, no version of {app.name} "
                      "application is available on the system")
            return

        if app_version_list[0] != app.version:
            from_version = app_version_list[0]
        else:  # support for downgrading process
            from_version = app_version_list[1]
        to_version = app.version
        LOG.info(f"Recovering {app.name} resources after the app failed to "
                 f"update from version {from_version} to version {to_version}")

        # The following issue related to app recovery process being sunddenly
        # aborted by the Application Framework (AppFwk) was fixed in
        # starlingx master branch and might be included in stx-11 release:
        # https://launchpad.net/bugs/2111929
        # This ports the fix to the app lifecycle so the issue didn't affect the
        # app update recovery on stx-10 platform. This might be removed for app
        # versions supposed to run only on future versions of stx platform.
        LOG.warn("Deregistering abort to start app recovery operation")
        app_op._deregister_app_abort(app.name)

        # Downgrading is not officially supported for MariaDB:
        # https://mariadb.com/kb/en/downgrading-between-major-versions-of-mariadb/
        # Because of that, we need to delete the Helmrelease for the new MariaDB
        # before deploying the old one.
        # Only do this when the MariaDB chart version actually changed: deleting
        # it when the version is unchanged would leave the cluster without
        # MariaDB, as FluxCD can't reconcile a resource that no longer exists.
        # If the version can't be determined, skip the deletion.
        recovered_mariadb_version = app_utils.get_mariadb_chart_version(
            app.name, from_version)
        failed_mariadb_version = app_utils.get_mariadb_chart_version(
            app.name, to_version)

        mariadb_deleted = False
        if (recovered_mariadb_version is not None and
                failed_mariadb_version is not None and
                recovered_mariadb_version != failed_mariadb_version):
            # Decide from the MariaDB HelmRelease that exists in the cluster:
            # only a release that does not already target the recovered
            # chart version needs to be deleted and reinstalled.
            mariadb_release = app_utils.get_helmrelease_info(
                app_constants.FLUXCD_HELMRELEASE_MARIADB)
            if mariadb_release is None:
                LOG.warning(
                    "MariaDB HelmRelease not found or could not be "
                    "retrieved; skipping MariaDB HelmRelease deletion "
                    "during recovery."
                )
            elif mariadb_release["version"] == recovered_mariadb_version:
                LOG.info(
                    "MariaDB HelmRelease already targets version "
                    f"{recovered_mariadb_version} (state: "
                    f"{mariadb_release['state']}); skipping MariaDB "
                    "HelmRelease deletion during recovery."
                )
            else:
                LOG.info(
                    "MariaDB chart version changed (HelmRelease targets "
                    f"version {mariadb_release['version']}, state: "
                    f"{mariadb_release['state']}; failed update used "
                    f"{failed_mariadb_version}, recovering to "
                    f"{recovered_mariadb_version}); deleting the MariaDB "
                    "HelmRelease so the recovered version can be reinstalled "
                    "cleanly from the restored PVC snapshot."
                )
                app_utils.delete_kubernetes_resource(
                    resource_type='helmrelease',
                    resource_name=app_constants.FLUXCD_HELMRELEASE_MARIADB
                )
                mariadb_deleted = True
        else:
            LOG.info(
                "MariaDB chart version unchanged "
                f"(version: {failed_mariadb_version}); skipping MariaDB "
                "HelmRelease deletion during recovery."
            )

        # Force FLuxCD reconciliation for all the application helmreleases.
        # By default the AppFwk only force reconciliation for app updates,
        # but not for app recovery
        # A deleted MariaDB HelmRelease is excluded to avoid a 'not found'
        # reconciliation error; the AppFwk recreates it later.
        exclude_charts = (
            [app_constants.FLUXCD_HELMRELEASE_MARIADB] if mariadb_deleted
            else None
        )
        app_utils.force_app_reconciliation(
            app_op, app, exclude_charts=exclude_charts)

    def _post_update_image_actions(self, app):
        """Perform post update actions, deleting residual images.

        :param app: AppOperator.Application object
        """
        images_base_dir = app.sync_imgfile.split(app.name)[0]
        app_version_list = app_utils.get_app_version_list(images_base_dir, app.name)
        if len(app_version_list) > 1:
            LOG.info("Deleting unused images for app %s", app.name)
            residual_images = app_utils.get_residual_images(app.sync_imgfile, app.version, app_version_list)

            if len(residual_images) > 0:
                app_utils.delete_residual_images(residual_images)

    def _recover_backup_snapshot(self, app):
        """Restore MariaDB from its PVC snapshots taken before the update.

        Restores each ``mysql-data-mariadb-server-<i>`` PVC from the snapshot
        taken in ``_pre_update_backup_actions``. Only snapshots annotated with
        the failed update's app id are restored; one left by another update
        attempt counts as NOT_FOUND. Both use the same
        provisioned-controller count (get_num_provisioned_controllers, floored
        at 1), which is the value the MariaDB chart override uses for
        ``pod.replicas.server`` and therefore the number of server PVCs that
        exist. ``restore_pvc_snapshot`` scales the StatefulSet to 0 before
        swapping each PVC; this method scales it back up once, after the loop,
        to that same count. The StatefulSet is left untouched only when no
        snapshot existed for any server (all NOT_FOUND); if a restore failed
        after the StatefulSet was scaled down, it is still scaled back up so
        MariaDB is not stranded at zero replicas.

        :param app: AppOperator.Application object
        """
        STATEFULSET_NAME = "mariadb-server"
        # The provisioned-controller count governs how many mariadb-server
        # replicas/PVCs the chart deploys (see helm/mariadb.py), so it is the
        # count used for the snapshot restore loop and the final scale alike.
        num_provisioned = app_utils.get_num_provisioned_controllers()
        if num_provisioned == 0:
            LOG.error("Could not determine the number of provisioned "
                      "controllers; skipping MariaDB PVC restore during "
                      "recovery")
            return
        replicas = max(1, num_provisioned)

        restored_any = False
        failed_after_scaledown = False
        for i in range(0, replicas):
            pvc_name = f"mysql-data-mariadb-server-{i}"
            snapshot_name = f"snapshot-of-{pvc_name}"
            LOG.info(f"Trying to restore a snapshot from PVC {pvc_name}")
            # Only a snapshot this update took is restored (see
            # _pre_update_backup_actions); app is the version that failed.
            result = app_utils.restore_pvc_snapshot(
                snapshot_name, pvc_name, STATEFULSET_NAME,
                path=app.inst_path, update_app_id=app.id)
            if result == app_constants.RestoreResult.RESTORED:
                restored_any = True
            elif result == app_constants.RestoreResult.FAILED_AFTER_SCALEDOWN:
                # The snapshot existed and the StatefulSet was scaled to 0, but
                # the restore failed. We must still scale back up so MariaDB is
                # not left stranded at zero replicas.
                failed_after_scaledown = True
                LOG.error(f"Restore of {pvc_name} failed after the StatefulSet "
                          "was scaled down; will scale back up to avoid "
                          "stranding MariaDB at zero replicas")
            else:
                # NOT_FOUND: no snapshot for this server, so the StatefulSet
                # was not scaled down for it. Nothing to do; leave it alone.
                LOG.info(f"No snapshot restored for {pvc_name}")

        # Skip the scale-up only when every server was NOT_FOUND (nothing was
        # restored and nothing was left scaled down) - the StatefulSet is still
        # at its original replica count and must be left alone. When a restore
        # succeeded or failed after scaling to 0, the StatefulSet is at 0 and
        # must be scaled back up.
        if not restored_any and not failed_after_scaledown:
            LOG.warning("No MariaDB PVC snapshots were restored; leaving the "
                        f"{STATEFULSET_NAME} StatefulSet untouched")
            return

        # Scale the StatefulSet back up once, after all PVCs are restored, to
        # the provisioned-controller count (the value the chart override uses
        # for pod.replicas.server), so the recovered StatefulSet matches the
        # reinstalled chart. Scaling per-PVC inside the loop would start
        # server-0 before server-1's PVC is restored and leave the StatefulSet
        # at the wrong replica count.
        LOG.info(f"Scaling {STATEFULSET_NAME} to {replicas} replica(s) after "
                 "restore")
        app_utils.scale_statefulset(STATEFULSET_NAME, replicas)

    def _semantic_check_dc_system_type(self, app):
        """Check what type of DC system is running.

        Raises:
            LifecycleSemanticCheckException: Application cannot be applied
                                            on Central Controller.
        """
        if app_utils.is_central_cloud():
            LOG.info("%s apply rejected: application cannot be applied on "
                     "Central Controller." % app.name)
            raise exception.LifecycleSemanticCheckException(
                "Application cannot be applied on Central Controller."
            )

    def _semantic_check_backend_storageclass(self):
        """Validate StorageClass resolution and immutability for app PVCs.

        Orchestrates two focused sub-checks (Single Responsibility principle):

        - ``_check_storageclass_resolution()`` runs on every application-apply
          (fresh install and re-apply). It fails fast when a PVC-requiring
          chart's priority list resolves to no available backend, replacing the
          previous silent fallback to the hardcoded ``general`` StorageClass.

        - ``_check_storageclass_immutability()`` runs only when PVCs already
          exist in the openstack namespace. It blocks in-place StorageClass
          migration for application-managed PVCs.

        Raises:
            LifecycleSemanticCheckException:
                - If a chart's priority list resolves to no available backend.
                - If a StorageClass change is detected on an existing PVC.
        """
        self._check_storageclass_resolution()
        self._check_storageclass_immutability()

    def _check_storageclass_resolution(self):
        """Fail fast when a required PVC StorageClass cannot be resolved.

        Runs on every application-apply. For each chart that requires a
        PVC-backed StorageClass in the current configuration (MariaDB, RabbitMQ,
        Glance in PVC mode, Nova ephemeral PVC, and Cinder backup when it uses a
        PVC-backed driver), verifies that its configured priority list resolves
        to at least one available backend with a non-``none`` StorageClass.

        Replaces the previous silent fallback to the hardcoded ``general``
        StorageClass: if a priority list resolves to nothing, apply is blocked
        with a clear error identifying the chart and the configured priority
        list.

        Raises:
            LifecycleSemanticCheckException:
                - If any required chart's priority list resolves to no
                  available backend with a valid StorageClass.
        """
        for requirement in get_pvc_storageclass_requirements():
            if not requirement['storage_class']:
                raise exception.LifecycleSemanticCheckException(
                    f"Unable to resolve a Kubernetes StorageClass for the "
                    f"\"{requirement['chart']}\" chart: none of the backends in "
                    f"the configured priority list {requirement['priority_list']} "
                    f"resolve to an available backend with a valid "
                    f"k8s_storage_class. Update the priority list to reference a "
                    f"backend that maps to an existing StorageClass, or provision "
                    f"the required StorageClass before applying the application."
                )

    def _check_storageclass_immutability(self):
        """Enforce StorageClass immutability for application PVCs.

        This semantic check ensures that app PVC's remain bound to the StorageClass
        they were originally deployed with. Migration between different StorageClass
        is not supported.

        The check compares each existing application PVC with the StorageClass
        resolved from the desired configuration.

        If a different StorageClass is detected, the check fails intentionally,
        instructing the user to perform a backup and redeploy instead of attempting
        an in-place StorageClass migration.

        The check is skipped if the OpenStack namespace or required PVCs do not exist.

        Raises: LifecycleSemanticCheckException:
            - If there was a change in the StorageClass
        """
        if not check_if_namespace_exists(app_constants.HELM_NS_OPENSTACK):
            LOG.info(f"{app_constants.HELM_NS_OPENSTACK} namespace doesn't exist, "
                        "skipping StorageClasses semantic check")
            return

        if not check_if_pvc_exists_in_a_namespace(app_constants.HELM_NS_OPENSTACK):
            LOG.info(f"There is no PVCs in the {app_constants.HELM_NS_OPENSTACK} namespace, "
                        "skipping StorageClasses semantic check")
            return

        requirements = get_pvc_storageclass_immutability_requirements()
        for requirement in requirements:
            pvc_name = requirement['pvc_name']
            current_storageclass = get_pvc_storageclass(pvc_name)
            desired_storageclass = requirement['storage_class']

            if not current_storageclass:
                continue
            if current_storageclass == desired_storageclass:
                continue

            desired_storage_description = desired_storageclass or "no PVC"
            raise exception.LifecycleSemanticCheckException(
                f"{requirement['chart']} PVC \"{pvc_name}\" is currently using "
                f"StorageClass \"{current_storageclass}\", but the new configuration "
                f"resolves to \"{desired_storage_description}\". In-place PVC migration is not "
                "supported. Back up the data and remove/apply the application "
                "to modify the storage configuration."
            )

    def _semantic_check_netapp_san_storageclasses(self):
        """Check that NetApp SAN StorageClasses define parameters.sanType when
        both iSCSI and FC backends are enabled simultaneously.

        When only one SAN backend is enabled, a single StorageClass with only
        ``parameters.backendType: ontap-san`` is sufficient — the driver picks
        it up unambiguously. When both backends are active, each StorageClass
        must additionally declare ``parameters.sanType`` (``iscsi`` or ``fcp``)
        so that the override generator can correctly associate each StorageClass
        with its backend. Without ``sanType``, both backends resolve to the same
        StorageClass (whichever kubectl returns first), which causes incorrect
        volume provisioning at runtime.

        The check is skipped when fewer than two SAN backends are enabled or
        when no StorageClasses with ``backendType: ontap-san`` exist.

        Raises:
            LifecycleSemanticCheckException: if both iSCSI and FC are enabled
                and none of the matching StorageClasses define ``sanType``.
        """
        backends = check_netapp_backends()
        iscsi_enabled = backends.get(app_constants.NETAPP_ISCSI_BACKEND_NAME, False)
        fc_enabled = backends.get(app_constants.NETAPP_FC_BACKEND_NAME, False)

        if not (iscsi_enabled and fc_enabled):
            # Single-SAN or no SAN — sanType is not required
            return

        # Query all StorageClasses for the ontap-san backendType, emitting
        # name and sanType per line (empty string when sanType is absent).
        driver = app_constants.BACKEND_TYPE_NETAPP_ISCSI  # "ontap-san" — same for FC
        jsonpath = (
            f"{{range .items[?(@.parameters.backendType==\"{driver}\")]}}"
            r"{.metadata.name}"
            "{\"\t\"}"
            r"{.parameters.sanType}"
            "{\"\\n\"}"
            r"{end}"
        )
        cmd = [
            "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
            "get", "storageclass",
            "-o", f"jsonpath={jsonpath}",
        ]
        try:
            output = app_utils.send_cmd_read_response(cmd, log=False)
        except Exception as e:
            LOG.warning(
                f"Unable to query StorageClasses for sanType check: {e}. "
                "Skipping check."
            )
            return

        if not output:
            # No ontap-san StorageClasses present — nothing to validate
            return

        san_types_found = {
            line.partition("\t")[2].strip()
            for line in output.splitlines()
            if line.strip()
        }
        required_san_types = {
            app_constants.NETAPP_ISCSI_SAN_TYPE,  # "iscsi"
            app_constants.NETAPP_FC_SAN_TYPE,      # "fcp"
        }
        missing = required_san_types - san_types_found

        if missing:
            raise exception.LifecycleSemanticCheckException(
                "Both NetApp iSCSI and FC backends are enabled but the following "
                f"sanType values are not declared on any StorageClass with "
                f"backendType '{driver}': {sorted(missing)}. "
                "When both SAN backends are active, each StorageClass must "
                "declare parameters.sanType ('iscsi' or 'fcp') so that each "
                "backend resolves to the correct StorageClass. "
                "Please update your StorageClass definitions before applying."
            )

    def _deploy_ansible(self, app):
        """Deploy application-owned ansible playbooks to /opt/platform/ansible.

        Source:  <app.inst_path>/ansible/
        Target:  /opt/platform/ansible/<release>/<app-name>/<version>/
        Symlink: /opt/platform/ansible/<release>/<app-name>/current -> <version>/

        On each deploy the tracking pointer rotates current -> previous, so
        the version being replaced becomes the rollback target for the
        update now starting. 'previous' exists solely for that purpose --
        see _undeploy_ansible, which promotes it back to 'current' when an
        update fails, and _prune_previous_ansible, which drops it once the
        apply has succeeded. At rest only 'current' remains.

        Anything the pointer still names from an earlier cycle is two
        generations back and is pruned here, which covers an update that
        was interrupted before its own post-apply cleanup ran. A dangling
        pointer (its target directory already removed) is handled rather
        than silently skipped.

        /opt/platform/ is DRBD-replicated to the standby controller, so a
        single write on the active controller is automatically mirrored.
        Graceful skip when the tarball does not contain an ansible/
        directory.
        """
        source_dir = os.path.join(
            app.inst_path, app_constants.ANSIBLE_TARBALL_SUBDIR)
        if not os.path.isdir(source_dir):
            LOG.info(
                "No ansible directory in tarball at %s; "
                "skipping playbook deployment", source_dir)
            return

        release = tsc.SW_VERSION
        app_name = app.name
        version = app.version

        app_base = os.path.join(
            app_constants.ANSIBLE_DEPLOY_BASE, release, app_name)
        target_dir = os.path.join(app_base, version)
        current_link = os.path.join(
            app_base, app_constants.ANSIBLE_CURRENT_LINK)
        previous_link = os.path.join(
            app_base, app_constants.ANSIBLE_PREVIOUS_LINK)

        os.makedirs(app_base, exist_ok=True)

        # Stage to a temp dir within app_base so rename is on the same
        # filesystem (atomic).
        tmp_dir = tempfile.mkdtemp(
            prefix=".{}-".format(version), dir=app_base)
        tmp_link = current_link + ".new"
        try:
            staged_dir = os.path.join(tmp_dir, version)
            shutil.copytree(source_dir, staged_dir)

            # Atomic replacement of the version directory.
            if os.path.exists(target_dir):
                shutil.rmtree(target_dir)
            os.rename(staged_dir, target_dir)

            # The version 'current' names right now becomes the single
            # retained rollback generation.
            current_version = None
            if os.path.islink(current_link):
                current_version = os.path.basename(
                    os.readlink(current_link).rstrip("/"))

            # Enforce the one-prior-generation cap: whatever 'previous' still
            # names is two generations back and is dropped from disk before
            # 'current' rotates into its place.
            self._prune_link(previous_link, app_base,
                             protected={version, current_version})
            self._rotate_link(current_link, previous_link)

            # Atomically publish 'current' -> <version>. Write a new symlink
            # under a temp name, then os.rename over 'current'. os.rename
            # atomically replaces an existing symlink, so 'current' is never
            # observed missing by a concurrent reader.
            if os.path.lexists(tmp_link):
                os.unlink(tmp_link)
            os.symlink(version, tmp_link)
            os.rename(tmp_link, current_link)

            LOG.info(
                "Deployed application playbooks: %s (current -> %s)",
                target_dir, version)
        except Exception:
            LOG.exception("Failed to deploy application playbooks")
            raise
        finally:
            if os.path.isdir(tmp_dir):
                shutil.rmtree(tmp_dir, ignore_errors=True)
            # A failed link swap must not leave the staging pointer behind.
            if os.path.lexists(tmp_link):
                try:
                    os.unlink(tmp_link)
                except OSError:
                    LOG.exception("Failed to remove staging pointer %s",
                                  tmp_link)

    def _undeploy_ansible(self, app):
        """Undeploy application-owned ansible playbooks from /opt/platform/ansible.

        Removes the version-specific playbook directory, and if 'current'
        points at the version being removed, unlinks it and promotes
        'previous' into 'current'. A pointer whose target directory no longer
        exists (dangling) is dropped rather than promoted, so 'current' is
        never left pointing at a missing tree. When 'current' points at a
        different version it is left intact (this version was not the active
        one).

        This is the rollback path for a failed application-update: sysinv's
        recover flow applies the old version through FluxCD directly and does
        not re-run the upload hook, so promoting 'previous' here is what
        leaves the recovered version with playbooks on disk.

        Note this is a single-version undeploy. Removing the application
        entirely is _purge_ansible, wired to pre_delete.
        """
        release = tsc.SW_VERSION
        app_name = app.name
        version = app.version

        app_base = os.path.join(
            app_constants.ANSIBLE_DEPLOY_BASE, release, app_name)
        target_dir = os.path.join(app_base, version)
        current_link = os.path.join(
            app_base, app_constants.ANSIBLE_CURRENT_LINK)
        previous_link = os.path.join(
            app_base, app_constants.ANSIBLE_PREVIOUS_LINK)

        LOG.info("Starting playbook undeployment for %s %s", app_name, version)

        # 1. Remove the version-specific playbook directory.
        if os.path.islink(target_dir):
            # Defensive: target_dir should be a real directory, never a link.
            os.unlink(target_dir)
        elif os.path.isdir(target_dir):
            try:
                shutil.rmtree(target_dir)
                LOG.info("Purged playbook directory: %s", target_dir)
            except Exception:
                LOG.exception("Failed to remove playbook tree at %s", target_dir)
        else:
            LOG.info("Playbook path %s does not exist; skipping deletion",
                     target_dir)

        # 2. Only touch 'current' if it actively points at the version we
        #    just removed. Otherwise this version was not the active one and
        #    the pointer chain must be left alone.
        if not os.path.islink(current_link):
            return

        current_target = os.readlink(current_link)
        if os.path.basename(current_target.rstrip("/")) != version:
            LOG.info("'current' points at a different version (%s); "
                     "leaving tracking pointers intact", current_target)
            return

        # 'current' pointed at the removed version. Unlink it and promote
        # 'previous' into its place, but only if that pointer's target
        # directory still exists so 'current' is never left dangling.
        try:
            os.unlink(current_link)
            self._promote_link(previous_link, current_link, app_base)
            LOG.info("Unlinked 'current' and promoted 'previous' for %s",
                     app_name)
        except Exception:
            LOG.exception("Failed to unlink/promote tracking pointer %s",
                          current_link)

    def _prune_previous_ansible(self, app):
        """Drop the retained playbook generation once an apply has succeeded.

        The rollback generation only has to exist *during* an update: the
        deploy hook rotates 'current' into 'previous' at pre_update, and a
        failed update is recovered from that pointer. Once the apply has
        succeeded there is nothing left to roll back to, so the retained
        version is removed and only the running one stays on disk.

        Safe against destroying a rollback target mid-recovery: sysinv's
        recover flow re-applies the old version through FluxCD directly
        (_make_app_request), bypassing perform_app_apply. That path does
        raise fluxcd-request hooks, but neither of the hooks this runs from
        -- operation/post and manifest/post -- so it never runs as part of a
        recovery. Do not move this call onto a fluxcd-request hook.

        The running version is passed as protected so an unexpected pointer
        state can never delete the tree that 'current' resolves to.
        """
        release = tsc.SW_VERSION
        app_base = os.path.join(
            app_constants.ANSIBLE_DEPLOY_BASE, release, app.name)
        current_link = os.path.join(
            app_base, app_constants.ANSIBLE_CURRENT_LINK)
        previous_link = os.path.join(
            app_base, app_constants.ANSIBLE_PREVIOUS_LINK)

        if not os.path.lexists(previous_link):
            return

        current_version = None
        if os.path.islink(current_link):
            current_version = os.path.basename(
                os.readlink(current_link).rstrip("/"))

        self._prune_link(previous_link, app_base,
                         protected={current_version, app.version})
        LOG.info("Dropped the retained playbook generation for %s; only the "
                 "running version remains", app.name)

    def _purge_ansible(self, app):
        """Remove the whole application playbook tree on application-delete.

        Unlike _undeploy_ansible, which removes one version and preserves the
        rollback pointer, this drops /opt/platform/ansible/<release>/<app-name>/
        entirely: every version directory and every tracking pointer. Once the
        application is deleted there is nothing left to back up or restore for
        it, and the platform delegation check degrades to its inline fallback
        when it finds no playbook at the expected path.

        A re-upload redeploys the tree from the tarball via post_upload, so
        the restore procedure (remove, delete, upload, restore) is unaffected.
        """
        release = tsc.SW_VERSION
        app_base = os.path.join(
            app_constants.ANSIBLE_DEPLOY_BASE, release, app.name)

        if os.path.islink(app_base):
            # Defensive: app_base should be a real directory, never a link.
            os.unlink(app_base)
            return
        if not os.path.isdir(app_base):
            LOG.info("No playbook tree at %s; nothing to purge", app_base)
            return

        try:
            # rmtree does not follow the symlinks it removes, so the version
            # directories are deleted exactly once via their real paths.
            shutil.rmtree(app_base)
            LOG.info("Purged application playbook tree: %s", app_base)
        except Exception:
            LOG.exception("Failed to purge playbook tree at %s", app_base)

    @staticmethod
    def _prune_link(link, app_base, protected=frozenset()):
        """Drop a tracking symlink and the version directory it names.

        Enforces the one-prior-generation retention cap during deploy: the
        pointer is removed along with the version tree it resolves to. A
        version named in 'protected' is never deleted -- defensive cover for
        an unexpected pointer state where 'previous' names the version being
        deployed or the one about to become the rollback target. A dangling
        pointer is dropped without error. No-op if link is absent.
        """
        if not os.path.islink(link):
            return
        target = os.readlink(link)
        target_version = os.path.basename(target.rstrip("/"))
        resolved = target if os.path.isabs(target) \
            else os.path.join(app_base, target)

        if target_version in protected:
            LOG.info("Retaining protected version %s; dropping pointer %s",
                     target_version, link)
        elif os.path.isdir(resolved) and not os.path.islink(resolved):
            try:
                shutil.rmtree(resolved)
                LOG.info("Pruned playbook directory past retention: %s",
                         resolved)
            except Exception:
                LOG.exception("Failed to prune playbook tree at %s", resolved)
        os.unlink(link)

    @staticmethod
    def _rotate_link(src_link, dst_link):
        """Move a tracking symlink src_link -> dst_link during deploy.

        Rotates real symlinks (valid or dangling). Removes a stray non-link
        occupying dst_link first so os.rename cannot fail on a real directory.
        No-op if src_link is absent.
        """
        if not os.path.islink(src_link):
            return
        if os.path.lexists(dst_link):
            if os.path.islink(dst_link):
                os.unlink(dst_link)
            elif os.path.isdir(dst_link):
                shutil.rmtree(dst_link)
            else:
                os.unlink(dst_link)
        os.rename(src_link, dst_link)

    @staticmethod
    def _promote_link(src_link, dst_link, app_base):
        """Promote src_link into dst_link during undeploy, dangling-safe.

        If src_link resolves to an existing directory, move it to dst_link.
        If src_link is dangling (target dir gone), drop it instead of
        promoting a broken pointer. No-op if src_link is absent.
        """
        if not os.path.islink(src_link):
            return
        target = os.readlink(src_link)
        resolved = target if os.path.isabs(target) \
            else os.path.join(app_base, target)
        if os.path.isdir(resolved):
            os.rename(src_link, dst_link)
        else:
            os.unlink(src_link)
            LOG.info("Dropped dangling tracking pointer %s (-> %s)",
                     src_link, target)
