#
# Copyright (c) 2026 Wind River Systems, Inc.
#
# SPDX-License-Identifier: Apache-2.0
#

from sysinv.common import exception
from sysinv.common import utils
from sysinv.helm import common

from k8sapp_openstack.common import constants as app_constants
from k8sapp_openstack.helm import openstack
from k8sapp_openstack.utils import _get_value_from_application
from k8sapp_openstack.utils import get_hosts_uuids
from k8sapp_openstack.utils import is_nova_ephemeral_ceph_enabled


class MasakariHelm(openstack.OpenstackBaseHelm):
    """Class to encapsulate helm operations for the masakari chart"""

    CHART = app_constants.HELM_CHART_MASAKARI
    HELM_RELEASE = app_constants.FLUXCD_HELMRELEASE_MASAKARI

    SERVICE_NAME = app_constants.HELM_CHART_MASAKARI
    AUTH_USERS = ['masakari']

    def get_overrides(self, namespace=None):
        overrides = {
            common.HELM_NS_OPENSTACK: {
                'bootstrap': self._get_bootstrap_overrides(),
                'conf': self._get_conf_overrides(),
                'pod': self._get_pod_overrides(),
                'endpoints': self._get_endpoints_overrides(),
                'manifests': self._get_manifests_overrides(),
            }
        }

        if namespace in self.SUPPORTED_NAMESPACES:
            return overrides[namespace]
        elif namespace:
            raise exception.InvalidHelmNamespace(chart=self.CHART,
                                                 namespace=namespace)
        else:
            return overrides

    def _get_bootstrap_overrides(self):
        # The default segment is defined in the static overrides; only its
        # host list comes from the inventory. AIO-SX has no other host to
        # evacuate to, so no bootstrap there.
        if utils.is_aio_simplex_system(self.dbapi):
            return {'enabled': False}

        exclude = self._get_exclude_hosts()
        hosts = sorted(host['name'] for host in get_hosts_uuids()
                       if host['name'] not in exclude)
        return {
            'enabled': True,
            'structured': {
                'segments': {
                    'stx_compute': {'hosts': hosts},
                },
            },
        }

    def _get_exclude_hosts(self):
        """Hosts the operator keeps out of stx-compute, from user overrides."""
        # No app or override row yet means no user override.
        try:
            exclude = _get_value_from_application(
                [], self.CHART, app_constants.OVERRIDE_MASAKARI_EXCLUDE_HOSTS)
        except (exception.HelmOverrideNotFound, exception.KubeAppNotFound):
            return set()
        # A malformed value is reported by the pre-apply check.
        if not isinstance(exclude, list):
            return set()
        return {str(host) for host in exclude}

    def _get_conf_overrides(self):
        # masakari-api defaults to binding 0.0.0.0, which is unreachable on an
        # IPv6-only deployment. Bind :: so the one socket serves both families
        # (the platform keeps net.ipv6.bindv6only=0).
        return {
            'masakari': {
                'DEFAULT': {
                    'masakari_api_listen': '::',
                },
                'host_failure': self._get_host_failure_overrides(),
            },
        }

    def _get_host_failure_overrides(self):
        # The evacuation disk limit is only for local (host-path) instance
        # disks. Use the same checks the nova chart uses to pick its backend.
        if (is_nova_ephemeral_ceph_enabled() or
                self._resolve_nova_pvc_overrides() or
                self._get_instances_nfs_shares_config()):
            return {'max_evacuate_local_image_disk_gb': 0}
        return {}

    def _get_pod_overrides(self):
        return {
            'replicas': {
                'masakari_api': self._num_provisioned_controllers(),
                'masakari_engine': self._num_provisioned_controllers(),
                # One per controller, so a monitor on the other controller
                # reports the one that fails.
                'masakari_host_monitor': self._num_provisioned_controllers(),
            }
        }

    def _get_manifests_overrides(self):
        # The instance (VM/QEMU) monitor works through the libvirt hostPath
        # with no extra platform wiring.
        return {
            'instance_monitor': True,
            # TODO: enable host_monitor once the Node-read RBAC and the
            # taint-gate land. Process/introspective monitors are deferred.
        }

    def _get_endpoints_overrides(self):
        return {
            'identity': {
                'auth': self._get_endpoints_identity_overrides(
                    self.SERVICE_NAME, self.AUTH_USERS),
            },
            'instance_ha': {
                'host_fqdn_override':
                    self._get_endpoints_host_fqdn_overrides(
                        self.SERVICE_NAME),
                'port': self._get_endpoints_port_api_public_overrides(),
                'scheme': self._get_endpoints_scheme_public_overrides(),
            },
            'oslo_cache': {
                'auth': {
                    'memcache_secret_key':
                        self._get_common_password('auth_memcache_key')
                }
            },
            'oslo_db': {
                'auth': self._get_endpoints_oslo_db_overrides(
                    self.SERVICE_NAME, self.AUTH_USERS)
            },
            'oslo_messaging': {
                'auth': self._get_endpoints_oslo_messaging_overrides(
                    self.SERVICE_NAME, self.AUTH_USERS)
            },
        }
