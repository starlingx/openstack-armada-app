#
# Copyright (c) 2022-2026 Wind River Systems, Inc.
#
# SPDX-License-Identifier: Apache-2.0
#

import copy
import os
import shutil
import tempfile

import mock
from sysinv.common import constants
from sysinv.common import exception
from sysinv.helm import common
from sysinv.helm.lifecycle_constants import LifecycleConstants
from sysinv.helm.lifecycle_hook import LifecycleHookInfo
from sysinv.tests import base
from sysinv.tests.db import base as dbbase
from sysinv.tests.db import utils as dbutils
import yaml

from k8sapp_openstack.common import artifacts
from k8sapp_openstack.common import constants as app_constants
from k8sapp_openstack.common.constants import RestoreResult
from k8sapp_openstack.lifecycle import lifecycle_openstack


EXTENDED_VSWITCH_ALLOWED_COMBINATIONS = (app_constants.VSWITCH_ALLOWED_COMBINATIONS +
                                        [{"other-vswitch=enabled"}])

# Side effects post_apply triggers that are irrelevant to playbook delivery.
_LIFECYCLE_MOD = 'k8sapp_openstack.lifecycle.lifecycle_openstack'
_DEX_REDIRECT = _LIFECYCLE_MOD + '.post_apply_update_dex_redirect_uri'
_RECOVER_SERVERS = _LIFECYCLE_MOD + '.app_utils.recover_error_servers'


class OpenstackAppLifecycleOperatorTest(dbbase.BaseHostTestCase):
    def setUp(self):
        super(OpenstackAppLifecycleOperatorTest, self).setUp()
        self.lifecycle = lifecycle_openstack.OpenstackAppLifecycleOperator()

    def _rook_ceph_backend_available(self, ceph_type: str =
                                     constants.SB_TYPE_CEPH):
        return ceph_type == constants.SB_TYPE_CEPH_ROOK, ""

    def _ceph_backend_available(self, ceph_type: str =
                                     constants.SB_TYPE_CEPH):
        return ceph_type == constants.SB_TYPE_CEPH, ""

    @mock.patch('k8sapp_openstack.utils.check_netapp_backends',
                return_value={app_constants.NETAPP_NFS_BACKEND_NAME: False,
                              app_constants.NETAPP_ISCSI_BACKEND_NAME: False,
                              app_constants.NETAPP_FC_BACKEND_NAME: False})
    @mock.patch('k8sapp_openstack.utils.is_rook_ceph_api_available',
                return_value=True)
    @mock.patch('k8sapp_openstack.utils.get_ceph_fsid',
                return_value='aa8c8da0-47de-4fad-8b5d-2c06be236fc8')
    @mock.patch('k8sapp_openstack.utils.is_ceph_backend_available')
    def test_is_strict_backend_available_rook(
        self,
        mock_is_ceph_backend_available,
        mock_get_ceph_fsid,
        mock_is_rook_ceph_api_available,
        mock_check_netapp_backends
    ):
        """ Test _is_strict_backend_available for rook ceph backend, api and
        fsid available.
        """
        mock_is_ceph_backend_available.side_effect = \
            self._rook_ceph_backend_available
        available, _ = self.lifecycle._is_strict_backend_available()
        self.assertTrue(available)
        mock_is_ceph_backend_available.assert_called()
        mock_check_netapp_backends.assert_called()
        mock_get_ceph_fsid.assert_called()
        mock_is_rook_ceph_api_available.assert_called()

    @mock.patch('k8sapp_openstack.utils.check_netapp_backends',
                return_value={app_constants.NETAPP_NFS_BACKEND_NAME: False,
                              app_constants.NETAPP_ISCSI_BACKEND_NAME: False,
                              app_constants.NETAPP_FC_BACKEND_NAME: False})
    @mock.patch('k8sapp_openstack.utils.get_ceph_fsid',
                return_value='aa8c8da0-47de-4fad-8b5d-2c06be236fc8')
    @mock.patch('k8sapp_openstack.utils.is_ceph_backend_available')
    def test_is_strict_backend_available_host_ceph_unsupported(
        self,
        mock_is_ceph_backend_available,
        mock_get_ceph_fsid,
        mock_check_netapp_backends
    ):
        """ Test _is_strict_backend_available for host ceph backend, which is
        no longer a supported storage backend.
        """
        mock_is_ceph_backend_available.side_effect = \
            self._ceph_backend_available
        available, _ = self.lifecycle._is_strict_backend_available()
        self.assertFalse(available)
        mock_is_ceph_backend_available.assert_called()
        mock_check_netapp_backends.assert_called()
        mock_get_ceph_fsid.assert_not_called()

    @mock.patch('k8sapp_openstack.utils.check_netapp_backends',
                return_value={app_constants.NETAPP_NFS_BACKEND_NAME: True,
                              app_constants.NETAPP_ISCSI_BACKEND_NAME: False,
                              app_constants.NETAPP_FC_BACKEND_NAME: False})
    @mock.patch('k8sapp_openstack.utils.get_ceph_fsid', return_value=None)
    @mock.patch('k8sapp_openstack.utils.is_ceph_backend_available')
    def test_is_strict_backend_available_netapp_nfs(
        self,
        mock_is_ceph_backend_available,
        mock_get_ceph_fsid,
        mock_check_netapp_backends,
    ):
        """ Test _is_strict_backend_available for netapp nfs backend available.
        """
        mock_is_ceph_backend_available.side_effect = \
            self._ceph_backend_available
        available, _ = self.lifecycle._is_strict_backend_available()
        self.assertTrue(available)
        mock_is_ceph_backend_available.assert_called()
        mock_check_netapp_backends.assert_called()
        mock_get_ceph_fsid.assert_not_called()

    @mock.patch('k8sapp_openstack.utils.get_backends_conf', return_value={})
    @mock.patch('k8sapp_openstack.utils.get_enabled_storage_backends_from_override',
                return_value=[])
    @mock.patch('k8sapp_openstack.utils.check_netapp_backends',
                return_value={app_constants.NETAPP_NFS_BACKEND_NAME: False,
                              app_constants.NETAPP_ISCSI_BACKEND_NAME: False,
                              app_constants.NETAPP_FC_BACKEND_NAME: False})
    @mock.patch('k8sapp_openstack.utils.get_ceph_fsid', return_value=None)
    @mock.patch('k8sapp_openstack.utils.is_ceph_backend_available')
    def test_semantic_check_storage_backend_available_host_ceph_only(
        self,
        mock_is_ceph_backend_available,
        mock_get_ceph_fsid,
        mock_check_netapp_backends,
        mock_get_enabled_backends,
        mock_get_backends_conf,
    ):
        """ Test that apply is blocked when only host ceph is available and
        there is no ESB backend.
        """
        mock_is_ceph_backend_available.side_effect = \
            self._ceph_backend_available
        strict_available, status = \
            self.lifecycle._is_strict_backend_available()
        self.assertFalse(strict_available)
        self.assertRaises(
            exception.LifecycleSemanticCheckException,
            self.lifecycle._semantic_check_storage_backend_available,
            strict_available, status)
        mock_get_ceph_fsid.assert_not_called()
        mock_check_netapp_backends.assert_called()

    @mock.patch('k8sapp_openstack.utils.get_backends_conf', return_value={})
    @mock.patch('k8sapp_openstack.utils.get_enabled_storage_backends_from_override',
                return_value=[])
    @mock.patch('k8sapp_openstack.utils.check_netapp_backends',
                return_value={app_constants.NETAPP_NFS_BACKEND_NAME: False,
                              app_constants.NETAPP_ISCSI_BACKEND_NAME: False,
                              app_constants.NETAPP_FC_BACKEND_NAME: False})
    @mock.patch('k8sapp_openstack.utils.get_ceph_fsid', return_value=None)
    @mock.patch('k8sapp_openstack.utils.is_ceph_backend_available',
                side_effect=[(False, ""), (False, "")])
    def test_semantic_check_storage_backend_available_no_backends(
        self,
        mock_is_ceph_backend_available,
        mock_get_ceph_fsid,
        mock_check_netapp_backends,
        mock_get_enabled_backends,
        mock_get_backends_conf,
    ):
        """ Test that apply is blocked when no strict backend and no ESB
        backend are available.
        """
        strict_available, status = \
            self.lifecycle._is_strict_backend_available()
        self.assertFalse(strict_available)
        self.assertRaises(
            exception.LifecycleSemanticCheckException,
            self.lifecycle._semantic_check_storage_backend_available,
            strict_available, status)

    @mock.patch("k8sapp_openstack.utils.get_server_list")
    def test_semantic_check_openstack_vms_created_no_servers(self, mock_get_server_list):
        """ Test _semantic_check_openstack_vms_created for no servers
        """
        mock_get_server_list.return_value = []

        try:
            self.lifecycle._semantic_check_openstack_vms_created()
        except exception.LifecycleSemanticCheckException as e:
            self.fail(f"Unexpected LifecycleSemanticCheckException raised: {e}")

        mock_get_server_list.assert_called_once()

    @mock.patch("k8sapp_openstack.utils.get_server_list")
    def test_semantic_check_openstack_vms_created_with_servers(self, mock_get_server_list):
        """ Test _semantic_check_openstack_vms_created for with servers
        """
        mock_get_server_list.return_value = ["server1"]

        self.assertRaises(
            exception.LifecycleSemanticCheckException,
            self.lifecycle._semantic_check_openstack_vms_created
        )

        mock_get_server_list.assert_called_once()

    _MARIADB_CHART_VERSION_BY_APP = {
        '25.03-0': '0.2.43',
        '25.09-0': '2025.1.0',
    }

    @staticmethod
    def _make_recovery_app(from_version='25.03-0', to_version='25.09-0'):
        app = mock.MagicMock()
        app.name = 'stx-openstack'
        app.version = to_version
        app.sync_imgfile = (
            f"/opt/platform/fluxcd/<stx version>/{app.name}/"
            f"{from_version}/{app.name}-images.yaml"
        )
        return app

    @mock.patch('k8sapp_openstack.utils.get_helmrelease_info')
    @mock.patch('k8sapp_openstack.utils.force_app_reconciliation')
    @mock.patch('k8sapp_openstack.utils.delete_kubernetes_resource')
    @mock.patch('k8sapp_openstack.utils.get_mariadb_chart_version')
    @mock.patch('k8sapp_openstack.utils.get_app_version_list',
                return_value=['25.03-0', '25.09-0'])
    def test__recover_app_resources_failed_update_version_changed(
        self,
        mock_get_app_version_list,
        mock_get_mariadb_chart_version,
        mock_delete_kubernetes_resource,
        mock_force_app_reconciliation,
        mock_get_helmrelease_info
    ):
        """Chart version changed and the existing MariaDB HelmRelease is not
        at the recovered version: it is deleted and excluded from the forced
        reconciliation.
        """
        mock_get_mariadb_chart_version.side_effect = (
            lambda name, version: self._MARIADB_CHART_VERSION_BY_APP[version]
        )
        mock_get_helmrelease_info.return_value = {
            'name': 'mariadb',
            'version': self._MARIADB_CHART_VERSION_BY_APP['25.09-0'],
            'state': 'True',
        }

        app_op = mock.MagicMock()
        app = self._make_recovery_app()

        self.lifecycle._recover_app_resources_failed_update(app_op, app)

        app_op._deregister_app_abort.assert_called_once_with(app.name)
        mock_get_app_version_list.assert_called_once()
        mock_get_helmrelease_info.assert_called_once_with('mariadb')
        mock_delete_kubernetes_resource.assert_called_once_with(
            resource_type='helmrelease',
            resource_name='mariadb'
        )
        mock_force_app_reconciliation.assert_called_once_with(
            app_op, app, exclude_charts=['mariadb']
        )

    @mock.patch('k8sapp_openstack.utils.get_helmrelease_info')
    @mock.patch('k8sapp_openstack.utils.force_app_reconciliation')
    @mock.patch('k8sapp_openstack.utils.delete_kubernetes_resource')
    @mock.patch('k8sapp_openstack.utils.get_mariadb_chart_version')
    @mock.patch('k8sapp_openstack.utils.get_app_version_list',
                return_value=['25.03-0', '25.09-0'])
    def test__recover_app_resources_failed_update_release_at_recovered_version(
        self,
        mock_get_app_version_list,
        mock_get_mariadb_chart_version,
        mock_delete_kubernetes_resource,
        mock_force_app_reconciliation,
        mock_get_helmrelease_info
    ):
        """Chart version changed, but the existing MariaDB HelmRelease is
        already at the recovered version (even if not Ready): it is not
        deleted and is still part of the forced reconciliation.
        """
        mock_get_mariadb_chart_version.side_effect = (
            lambda name, version: self._MARIADB_CHART_VERSION_BY_APP[version]
        )
        mock_get_helmrelease_info.return_value = {
            'name': 'mariadb',
            'version': self._MARIADB_CHART_VERSION_BY_APP['25.03-0'],
            'state': 'False',
        }

        app_op = mock.MagicMock()
        app = self._make_recovery_app()

        self.lifecycle._recover_app_resources_failed_update(app_op, app)

        mock_get_helmrelease_info.assert_called_once_with('mariadb')
        mock_delete_kubernetes_resource.assert_not_called()
        mock_force_app_reconciliation.assert_called_once_with(
            app_op, app, exclude_charts=None
        )

    @mock.patch('k8sapp_openstack.utils.get_helmrelease_info',
                return_value=None)
    @mock.patch('k8sapp_openstack.utils.force_app_reconciliation')
    @mock.patch('k8sapp_openstack.utils.delete_kubernetes_resource')
    @mock.patch('k8sapp_openstack.utils.get_mariadb_chart_version')
    @mock.patch('k8sapp_openstack.utils.get_app_version_list',
                return_value=['25.03-0', '25.09-0'])
    def test__recover_app_resources_failed_update_release_not_retrieved(
        self,
        mock_get_app_version_list,
        mock_get_mariadb_chart_version,
        mock_delete_kubernetes_resource,
        mock_force_app_reconciliation,
        mock_get_helmrelease_info
    ):
        """Chart version changed, but the MariaDB HelmRelease does not exist
        or could not be retrieved: nothing is deleted.
        """
        mock_get_mariadb_chart_version.side_effect = (
            lambda name, version: self._MARIADB_CHART_VERSION_BY_APP[version]
        )

        app_op = mock.MagicMock()
        app = self._make_recovery_app()

        with mock.patch.object(lifecycle_openstack.LOG, 'warning') as mock_warn:
            self.lifecycle._recover_app_resources_failed_update(app_op, app)

        mock_get_helmrelease_info.assert_called_once_with('mariadb')
        mock_warn.assert_called_once()
        mock_delete_kubernetes_resource.assert_not_called()
        mock_force_app_reconciliation.assert_called_once_with(
            app_op, app, exclude_charts=None
        )

    @mock.patch('k8sapp_openstack.utils.get_helmrelease_info')
    @mock.patch('k8sapp_openstack.utils.force_app_reconciliation')
    @mock.patch('k8sapp_openstack.utils.delete_kubernetes_resource')
    @mock.patch('k8sapp_openstack.utils.get_mariadb_chart_version')
    @mock.patch('k8sapp_openstack.utils.get_app_version_list',
                return_value=['25.03-0', '25.09-0'])
    def test__recover_app_resources_failed_update_version_unchanged(
        self,
        mock_get_app_version_list,
        mock_get_mariadb_chart_version,
        mock_delete_kubernetes_resource,
        mock_force_app_reconciliation,
        mock_get_helmrelease_info
    ):
        """Chart version unchanged: MariaDB HelmRelease is not looked up nor
        deleted.
        """
        mock_get_mariadb_chart_version.return_value = '2025.1.0'

        app_op = mock.MagicMock()
        app = self._make_recovery_app()

        self.lifecycle._recover_app_resources_failed_update(app_op, app)

        app_op._deregister_app_abort.assert_called_once_with(app.name)
        mock_get_app_version_list.assert_called_once()
        mock_get_helmrelease_info.assert_not_called()
        mock_delete_kubernetes_resource.assert_not_called()
        mock_force_app_reconciliation.assert_called_once_with(
            app_op, app, exclude_charts=None
        )

    @mock.patch('k8sapp_openstack.utils.get_helmrelease_info')
    @mock.patch('k8sapp_openstack.utils.force_app_reconciliation')
    @mock.patch('k8sapp_openstack.utils.delete_kubernetes_resource')
    @mock.patch('k8sapp_openstack.utils.get_mariadb_chart_version')
    @mock.patch('k8sapp_openstack.utils.get_app_version_list',
                return_value=['25.03-0', '25.09-0'])
    def test__recover_app_resources_failed_update_version_unknown(
        self,
        mock_get_app_version_list,
        mock_get_mariadb_chart_version,
        mock_delete_kubernetes_resource,
        mock_force_app_reconciliation,
        mock_get_helmrelease_info
    ):
        """Chart version undeterminable: MariaDB HelmRelease is not looked up
        nor deleted.
        """
        mock_get_mariadb_chart_version.side_effect = (
            lambda name, version: None if version == '25.03-0' else '2025.1.0'
        )

        app_op = mock.MagicMock()
        app = self._make_recovery_app()

        self.lifecycle._recover_app_resources_failed_update(app_op, app)

        mock_get_helmrelease_info.assert_not_called()
        mock_delete_kubernetes_resource.assert_not_called()
        mock_force_app_reconciliation.assert_called_once_with(
            app_op, app, exclude_charts=None
        )

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.post_apply_update_dex_redirect_uri')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils')
    def test__post_apply(self, mock_app_utils, mock_post_apply_dex, *_):
        context = mock.Mock()
        conductor_obj = mock.Mock()
        hook_info = {
            LifecycleConstants.EXTRA: {
                LifecycleConstants.APP_APPLIED: True,
                self.lifecycle.WAS_APPLIED: False,
            }
        }

        PVC_PREFIX = 'mysql-data-mariadb-server'
        SNAPSHOT_NAME_PREFIX = 'snapshot-of'

        number_of_controllers = 2
        calls = []
        for i in range(0, number_of_controllers):
            pvc_name = f"{PVC_PREFIX}-{i}"
            snapshot_name = f"{SNAPSHOT_NAME_PREFIX}-{pvc_name}"
            calls.append(mock.call(snapshot_name, ignore_not_found=True))

        mock_app_utils.get_num_provisioned_controllers.return_value = number_of_controllers

        self.lifecycle.post_apply(context, conductor_obj, None, hook_info)

        conductor_obj._update_config_for_stx_openstack.assert_called_once_with(context)
        conductor_obj._update_radosgw_config.assert_called_once_with(context)
        mock_post_apply_dex.assert_called_once_with(
            context, conductor_obj
        )

        mock_app_utils.delete_snapshot.assert_has_calls(calls)

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.post_apply_update_dex_redirect_uri')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils')
    def test__post_apply_dex_redirect_failure_does_not_fail_apply(
            self, mock_app_utils, mock_post_apply_dex, *_):
        """Test that post_apply continues even if DEX redirect URI update fails."""
        context = mock.Mock()
        conductor_obj = mock.Mock()
        hook_info = {
            LifecycleConstants.EXTRA: {
                LifecycleConstants.APP_APPLIED: True,
                self.lifecycle.WAS_APPLIED: False,
            }
        }

        mock_app_utils.get_num_provisioned_controllers.return_value = 1
        mock_post_apply_dex.side_effect = Exception("DEX error")

        # Should not raise exception
        self.lifecycle.post_apply(context, conductor_obj, None, hook_info)

        conductor_obj._update_config_for_stx_openstack.assert_called_once_with(context)
        conductor_obj._update_radosgw_config.assert_called_once_with(context)

    def _run_post_apply_vim_check(self, app_applied, was_applied,
                                  vim_compute_disabled):
        context = mock.Mock()
        conductor_obj = mock.Mock()
        hook_info = {
            LifecycleConstants.EXTRA: {
                LifecycleConstants.APP_APPLIED: app_applied,
                self.lifecycle.WAS_APPLIED: was_applied,
            }
        }
        with mock.patch(_DEX_REDIRECT), \
                mock.patch(_LIFECYCLE_MOD + '.app_utils') as mock_app_utils, \
                mock.patch.object(self.lifecycle,
                                  '_is_vim_compute_plugin_disabled',
                                  return_value=vim_compute_disabled):
            mock_app_utils.get_num_provisioned_controllers.return_value = 1
            self.lifecycle.post_apply(context, conductor_obj, None, hook_info)
        return context, conductor_obj

    def test__post_apply_reapply_refreshes_disabled_vim(self):
        context, conductor_obj = self._run_post_apply_vim_check(
            app_applied=True, was_applied=True, vim_compute_disabled=True)

        conductor_obj._update_vim_config.assert_called_once_with(context)
        conductor_obj._update_config_for_stx_openstack.assert_not_called()

    def test__post_apply_reapply_leaves_enabled_vim_alone(self):
        _, conductor_obj = self._run_post_apply_vim_check(
            app_applied=True, was_applied=True, vim_compute_disabled=False)

        conductor_obj._update_vim_config.assert_not_called()
        conductor_obj._update_config_for_stx_openstack.assert_not_called()

    def test__post_apply_failed_reapply_does_not_touch_vim(self):
        _, conductor_obj = self._run_post_apply_vim_check(
            app_applied=False, was_applied=True, vim_compute_disabled=True)

        conductor_obj._update_vim_config.assert_not_called()

    def test__post_apply_first_apply_uses_full_refresh(self):
        context, conductor_obj = self._run_post_apply_vim_check(
            app_applied=True, was_applied=False, vim_compute_disabled=True)

        conductor_obj._update_config_for_stx_openstack.assert_called_once_with(context)
        conductor_obj._update_vim_config.assert_not_called()

    def test__is_vim_compute_plugin_disabled(self):
        cases = (
            ("[debug]\nlog_format=%(asctime)s\n"
             "[nfvi]\ncompute_plugin_disabled=True\n", True),
            ("[nfvi]\ncompute_plugin_disabled=False\n", False),
            ("[nfvi]\nimage_plugin_disabled=True\n", False),
            ("[nfvi]\ncompute_plugin_disabled=maybe\n", False),
            ("no section header\n", False),
        )
        for content, expected in cases:
            with tempfile.NamedTemporaryFile('w', suffix='.ini',
                                             delete=False) as f:
                f.write(content)
            self.addCleanup(os.remove, f.name)
            with mock.patch.object(app_constants, 'VIM_CONFIG_FILE', f.name):
                self.assertEqual(
                    expected,
                    self.lifecycle._is_vim_compute_plugin_disabled(),
                    content)

    def test__is_vim_compute_plugin_disabled_missing_file(self):
        with mock.patch.object(app_constants, 'VIM_CONFIG_FILE',
                               '/nonexistent/nfv/vim/config.ini'):
            self.assertFalse(self.lifecycle._is_vim_compute_plugin_disabled())

    @mock.patch('k8sapp_openstack.utils.get_app_version_list',
                return_value=['25.03-0', '25.09-0'])
    def test__pre_update_actions_update_op(self, *_):
        """Test __pre_update_actions for the app update operation
        """
        app = mock.MagicMock()
        app.name = 'stx-openstack'
        app.sync_imgfile = ("/opt/platform/fluxcd/<stx version>/stx-openstack/"
                            "25.03-0/stx-openstack-images.yaml")
        self.lifecycle._pre_update_backup_actions = mock.Mock()
        self.lifecycle._pre_update_cleanup_actions = mock.Mock()

        self.lifecycle._pre_update_actions(app)

        self.lifecycle._pre_update_backup_actions.assert_called_once_with(app)
        self.lifecycle._pre_update_cleanup_actions.assert_called_once_with(
            app)

    @mock.patch('k8sapp_openstack.utils.get_app_version_list',
                return_value=['25.03-0', '25.09-0'])
    def test__pre_update_actions_update_op_order(self, *_):
        """The cleanup actions run after the backup actions
        """
        app = mock.MagicMock()
        app.name = 'stx-openstack'
        app.sync_imgfile = ("/opt/platform/fluxcd/<stx version>/stx-openstack/"
                            "25.03-0/stx-openstack-images.yaml")
        calls = mock.Mock()
        self.lifecycle._pre_update_backup_actions = calls.backup
        self.lifecycle._pre_update_cleanup_actions = calls.cleanup

        self.lifecycle._pre_update_actions(app)

        self.assertEqual(
            [mock.call.backup(app), mock.call.cleanup(app)],
            calls.mock_calls)

    def test__pre_update_cleanup_actions_deletes_cinder_helmrelease(self):
        """The cleanup actions delete the Cinder HelmRelease for the app
        """
        app = mock.MagicMock()
        self.lifecycle._delete_cinder_helmrelease_for_chart_rename = \
            mock.Mock()

        self.lifecycle._pre_update_cleanup_actions(app)

        self.lifecycle._delete_cinder_helmrelease_for_chart_rename.\
            assert_called_once_with(app)

    @mock.patch('k8sapp_openstack.utils.get_app_version_list',
                return_value=['25.03-0', '25.09-0'])
    def test__pre_update_actions_deletes_helmrelease_after_backup(self, *_):
        """The HelmRelease is deleted after the backup actions and a
        KubeAppApplyFailure from the deletion aborts the update
        """
        app = mock.MagicMock()
        app.name = 'stx-openstack'
        app.sync_imgfile = ("/opt/platform/fluxcd/<stx version>/stx-openstack/"
                            "25.03-0/stx-openstack-images.yaml")
        calls = mock.Mock()
        self.lifecycle._pre_update_backup_actions = calls.backup
        self.lifecycle._delete_cinder_helmrelease_for_chart_rename = \
            calls.rename

        self.lifecycle._pre_update_actions(app)

        self.assertEqual(
            [mock.call.backup(app), mock.call.rename(app)],
            calls.mock_calls)

        calls.rename.side_effect = exception.KubeAppApplyFailure(
            name='stx-openstack', version='26.10-0', reason='boom')
        self.assertRaises(
            exception.KubeAppApplyFailure,
            self.lifecycle._pre_update_actions, app)

    @mock.patch('k8sapp_openstack.utils.get_app_version_list',
                return_value=['25.03-0'])
    def test__pre_update_actions_apply_op(self, *_):
        """Test __pre_update_actions for the app apply operation
        """
        app = mock.MagicMock()
        app.name = 'stx-openstack'
        app.sync_imgfile = ("/opt/platform/fluxcd/<stx version>/stx-openstack/"
                            "25.03-0/stx-openstack-images.yaml")
        self.lifecycle._pre_update_backup_actions = mock.Mock()
        self.lifecycle._pre_update_cleanup_actions = mock.Mock()

        self.lifecycle._pre_update_actions(app)

        self.lifecycle._pre_update_backup_actions.assert_not_called()
        self.lifecycle._pre_update_cleanup_actions.assert_not_called()

    @mock.patch('k8sapp_openstack.utils.delete_helmrelease_for_chart_rename',
                return_value=True)
    @mock.patch('k8sapp_openstack.utils.get_helmrelease_chart_name',
                return_value='cinder')
    def test__delete_cinder_helmrelease_for_chart_rename_acts(
            self, mock_chart, mock_delete):
        """The HelmRelease is handled with the chart of the new version
        """
        app = mock.MagicMock()
        app.name = 'stx-openstack'
        app.version = '26.10-0'

        self.lifecycle._delete_cinder_helmrelease_for_chart_rename(app)

        mock_chart.assert_called_once_with(
            'stx-openstack', '26.10-0',
            app_constants.FLUXCD_HELMRELEASE_CINDER)
        mock_delete.assert_called_once_with(
            app_constants.FLUXCD_HELMRELEASE_CINDER, 'cinder')

    @mock.patch('k8sapp_openstack.utils.delete_helmrelease_for_chart_rename')
    @mock.patch('k8sapp_openstack.utils.get_helmrelease_chart_name',
                return_value=None)
    def test__delete_cinder_helmrelease_for_chart_rename_unreadable(
            self, mock_chart, mock_delete):
        """Nothing is done when the new chart name cannot be read
        """
        app = mock.MagicMock()
        app.name = 'stx-openstack'
        app.version = '26.10-0'

        self.lifecycle._delete_cinder_helmrelease_for_chart_rename(app)

        mock_delete.assert_not_called()

    @mock.patch('k8sapp_openstack.utils.delete_helmrelease_for_chart_rename',
                return_value=False)
    @mock.patch('k8sapp_openstack.utils.get_helmrelease_chart_name',
                return_value='cinder')
    def test__delete_cinder_helmrelease_for_chart_rename_noop(
            self, mock_chart, mock_delete):
        """A no-op result from the helper is not an error
        """
        app = mock.MagicMock()

        self.lifecycle._delete_cinder_helmrelease_for_chart_rename(app)

        mock_delete.assert_called_once()

    @mock.patch('k8sapp_openstack.utils.delete_helmrelease_for_chart_rename',
                return_value=None)
    @mock.patch('k8sapp_openstack.utils.get_helmrelease_chart_name',
                return_value='cinder')
    def test__delete_cinder_helmrelease_for_chart_rename_failure_raises(
            self, mock_chart, mock_delete):
        """A None result from the helper aborts the update
        """
        app = mock.MagicMock()
        app.name = 'stx-openstack'
        app.version = '26.10-0'

        error = self.assertRaises(
            exception.KubeAppApplyFailure,
            self.lifecycle._delete_cinder_helmrelease_for_chart_rename, app)

        self.assertIn('stx-openstack', str(error))
        self.assertIn('26.10-0', str(error))

    @mock.patch('k8sapp_openstack.utils.delete_helmrelease_for_chart_rename')
    @mock.patch('k8sapp_openstack.utils.get_helmrelease_chart_name',
                return_value='cinder')
    def test__delete_cinder_helmrelease_for_chart_rename_no_raise_on_bool(
            self, mock_chart, mock_delete):
        """True and False results from the helper do not raise
        """
        app = mock.MagicMock()

        for result in (True, False):
            mock_delete.return_value = result
            self.lifecycle._delete_cinder_helmrelease_for_chart_rename(app)

        self.assertEqual(2, mock_delete.call_count)

    @mock.patch('k8sapp_openstack.utils.get_app_version_list',
                return_value=['25.03-0', '25.09-0'])
    @mock.patch('k8sapp_openstack.utils.delete_helmrelease_for_chart_rename',
                return_value=None)
    @mock.patch('k8sapp_openstack.utils.get_helmrelease_chart_name',
                return_value='cinder')
    def test__pre_update_actions_propagates_helmrelease_failure(self, *_):
        """A failed HelmRelease deletion makes _pre_update_actions raise
        """
        app = mock.MagicMock()
        app.name = 'stx-openstack'
        app.version = '26.10-0'
        app.sync_imgfile = ("/opt/platform/fluxcd/<stx version>/stx-openstack/"
                            "25.03-0/stx-openstack-images.yaml")
        self.lifecycle._pre_update_backup_actions = mock.Mock()

        self.assertRaises(
            exception.KubeAppApplyFailure,
            self.lifecycle._pre_update_actions, app)

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_snapshot_class_for_provisioner')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_pvc_provisioner')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils')
    def test__pre_update_backup_actions_uses_discovered_class(
            self, mock_app_utils, mock_get_provisioner,
            mock_get_snapshot_class, *_):
        """A snapshot class discovered from the PVC's backend is used as-is.

        This is the generic path that covers NetApp (and any other backend)
        whose VolumeSnapshotClass already exists on the system.
        """
        app = mock.Mock(inst_path='test_path')

        number_of_controllers = 2

        PVC_PREFIX = 'mysql-data-mariadb-server'
        SNAPSHOT_NAME_PREFIX = 'snapshot-of'
        NETAPP_SNAPSHOT_CLASS_NAME = "csi-snapclass"

        mock_app_utils.get_num_provisioned_controllers.return_value = \
            number_of_controllers
        mock_app_utils.get_user_override.return_value = (False, None)
        mock_get_provisioner.return_value = \
            app_constants.NETAPP_STORAGECLASS_PROVISIONER
        mock_get_snapshot_class.return_value = NETAPP_SNAPSHOT_CLASS_NAME
        mock_app_utils.delete_snapshot.return_value = True
        mock_app_utils.create_pvc_snapshot.return_value = True
        mock_app_utils.wait_for_snapshot_ready.return_value = True

        calls = []
        for i in range(0, number_of_controllers):
            pvc_name = f"{PVC_PREFIX}-{i}"
            snapshot_name = f"{SNAPSHOT_NAME_PREFIX}-{pvc_name}"
            calls.append(mock.call(snapshot_name, pvc_name,
                                   NETAPP_SNAPSHOT_CLASS_NAME,
                                   path=app.inst_path,
                                   annotations=mock.ANY))

        self.lifecycle._pre_update_backup_actions(app)

        mock_app_utils.create_pvc_snapshot.assert_has_calls(calls)

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_snapshot_class_for_provisioner')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_pvc_provisioner')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils')
    def test__pre_update_backup_actions_ceph_fallback(
            self, mock_app_utils, mock_get_provisioner,
            mock_get_snapshot_class, *_):
        """On Rook Ceph RBD with no existing class, fall back to 'rbd-snapshot'.

        Preserves the legacy behaviour where create_pvc_snapshot() /
        check_and_create_rook_ceph_snapshot_class() auto-creates the Ceph class.
        """
        app = mock.Mock(inst_path='test_path')

        number_of_controllers = 2

        PVC_PREFIX = 'mysql-data-mariadb-server'
        SNAPSHOT_NAME_PREFIX = 'snapshot-of'
        SNAPSHOT_CLASS_NAME = "rbd-snapshot"

        mock_app_utils.get_num_provisioned_controllers.return_value = \
            number_of_controllers
        mock_app_utils.get_user_override.return_value = (False, None)
        mock_get_provisioner.return_value = app_constants.CEPH_ROOK_RBD_DRIVER
        # No existing VolumeSnapshotClass matches the Rook Ceph driver.
        mock_get_snapshot_class.return_value = ""
        mock_app_utils.delete_snapshot.return_value = True
        mock_app_utils.create_pvc_snapshot.return_value = True
        mock_app_utils.wait_for_snapshot_ready.return_value = True

        calls = []
        for i in range(0, number_of_controllers):
            pvc_name = f"{PVC_PREFIX}-{i}"
            snapshot_name = f"{SNAPSHOT_NAME_PREFIX}-{pvc_name}"
            calls.append(mock.call(snapshot_name, pvc_name,
                                   SNAPSHOT_CLASS_NAME, path=app.inst_path,
                                   annotations=mock.ANY))

        self.lifecycle._pre_update_backup_actions(app)

        mock_app_utils.create_pvc_snapshot.assert_has_calls(calls)

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_snapshot_class_for_provisioner')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_pvc_provisioner')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils')
    def test__pre_update_backup_actions_no_class_non_ceph_raises(
            self, mock_app_utils, mock_get_provisioner,
            mock_get_snapshot_class, *_):
        """A non-Ceph backend with no VolumeSnapshotClass fails the upgrade.

        No snapshot is attempted (no incompatible class is fabricated), so the
        pre-update step raises before any charts are applied.
        """
        app = mock.Mock(inst_path='test_path')

        mock_app_utils.get_num_provisioned_controllers.return_value = 1
        mock_app_utils.get_user_override.return_value = (False, None)
        mock_get_provisioner.return_value = \
            app_constants.NETAPP_STORAGECLASS_PROVISIONER
        mock_get_snapshot_class.return_value = ""

        self.assertRaises(
            exception.LifecycleSemanticCheckException,
            self.lifecycle._pre_update_backup_actions,
            app)

        mock_app_utils.create_pvc_snapshot.assert_not_called()

    def _backup_app(self, app_id=7, version='2.0-0'):
        app = mock.Mock(inst_path='test_path', id=app_id, version=version)
        return app

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_snapshot_class_for_provisioner',
                return_value='rbd-snapshot')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_pvc_provisioner')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils')
    def test__pre_update_backup_actions_fresh_annotated_parallel(
            self, mock_app_utils, *_):
        """Each snapshot left by an earlier update is deleted before its new
        one is created; the new ones carry this update's app id and version;
        all are created before any wait, and the waits share one deadline."""
        app = self._backup_app()
        mock_app_utils.get_num_provisioned_controllers.return_value = 2
        mock_app_utils.get_user_override.return_value = (False, None)
        mock_app_utils.delete_snapshot.return_value = True
        mock_app_utils.create_pvc_snapshot.return_value = True
        mock_app_utils.wait_for_snapshot_ready.return_value = True
        annotations = {
            app_constants.MARIADB_SNAPSHOT_UPDATE_APP_ID_ANNOTATION: '7',
            app_constants.MARIADB_SNAPSHOT_UPDATE_APP_VERSION_ANNOTATION:
                '2.0-0',
        }

        self.lifecycle._pre_update_backup_actions(app)

        steps = [c for c in mock_app_utils.mock_calls
                 if c[0] in ('delete_snapshot', 'create_pvc_snapshot',
                             'wait_for_snapshot_ready')]
        self.assertEqual([c[0] for c in steps], [
            'delete_snapshot', 'create_pvc_snapshot',
            'delete_snapshot', 'create_pvc_snapshot',
            'wait_for_snapshot_ready', 'wait_for_snapshot_ready'])
        for i in (0, 1):
            pvc = f'mysql-data-mariadb-server-{i}'
            self.assertEqual(steps[2 * i], mock.call.delete_snapshot(
                f'snapshot-of-{pvc}', ignore_not_found=True,
                timeout=app_constants.MARIADB_SNAPSHOT_READY_TIMEOUT))
            self.assertEqual(steps[2 * i + 1], mock.call.create_pvc_snapshot(
                f'snapshot-of-{pvc}', pvc, 'rbd-snapshot',
                path='test_path', annotations=annotations))
        for wait in steps[4:]:
            self.assertLessEqual(wait[1][1],
                                 app_constants.MARIADB_SNAPSHOT_READY_TIMEOUT)

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_snapshot_class_for_provisioner',
                return_value='rbd-snapshot')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_pvc_provisioner')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils')
    def test__pre_update_backup_actions_old_snapshot_not_deleted_fails(
            self, mock_app_utils, *_):
        """If the old snapshot cannot be deleted the update fails before
        any new snapshot is created (the CGTS case kept the old one)."""
        app = self._backup_app()
        mock_app_utils.get_num_provisioned_controllers.return_value = 1
        mock_app_utils.get_user_override.return_value = (False, None)
        mock_app_utils.delete_snapshot.return_value = False

        err = self.assertRaises(
            exception.LifecycleSemanticCheckException,
            self.lifecycle._pre_update_backup_actions, app)

        self.assertIn("could not delete the previous snapshot "
                      "'snapshot-of-mysql-data-mariadb-server-0'", str(err))
        mock_app_utils.create_pvc_snapshot.assert_not_called()
        mock_app_utils.wait_for_snapshot_ready.assert_not_called()

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_snapshot_class_for_provisioner',
                return_value='rbd-snapshot')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_pvc_provisioner')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils')
    def test__pre_update_backup_actions_create_failure_cleans_up(
            self, mock_app_utils, *_):
        """server-1's create fails: whatever the failed create left of
        server-1's snapshot and server-0's new snapshot are deleted before
        raising, so the recovery restores nothing."""
        app = self._backup_app()
        mock_app_utils.get_num_provisioned_controllers.return_value = 2
        mock_app_utils.get_user_override.return_value = (False, None)
        mock_app_utils.delete_snapshot.return_value = True
        mock_app_utils.create_pvc_snapshot.side_effect = [True, False]

        err = self.assertRaises(
            exception.LifecycleSemanticCheckException,
            self.lifecycle._pre_update_backup_actions, app)

        self.assertIn("could not create snapshot "
                      "'snapshot-of-mysql-data-mariadb-server-1'", str(err))
        mock_app_utils.wait_for_snapshot_ready.assert_not_called()
        self.assertEqual(
            mock_app_utils.delete_snapshot.call_args_list[-2:],
            [mock.call('snapshot-of-mysql-data-mariadb-server-1',
                       ignore_not_found=True,
                       timeout=app_constants.MARIADB_SNAPSHOT_READY_TIMEOUT),
             mock.call('snapshot-of-mysql-data-mariadb-server-0',
                       ignore_not_found=True,
                       timeout=app_constants.MARIADB_SNAPSHOT_READY_TIMEOUT)])
        # Two deletes before the creates, then the clean-up of server-1's
        # failed create and of server-0.
        self.assertEqual(mock_app_utils.delete_snapshot.call_count, 4)

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_snapshot_class_for_provisioner',
                return_value='rbd-snapshot')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_pvc_provisioner')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils')
    def test__pre_update_backup_actions_not_ready_cleans_up(
            self, mock_app_utils, *_):
        """server-1's snapshot is not ready in time: both new snapshots are
        deleted and the update fails."""
        app = self._backup_app()
        mock_app_utils.get_num_provisioned_controllers.return_value = 2
        mock_app_utils.get_user_override.return_value = (False, None)
        mock_app_utils.delete_snapshot.return_value = True
        mock_app_utils.create_pvc_snapshot.return_value = True
        mock_app_utils.wait_for_snapshot_ready.side_effect = [True, False]

        err = self.assertRaises(
            exception.LifecycleSemanticCheckException,
            self.lifecycle._pre_update_backup_actions, app)

        self.assertIn("'snapshot-of-mysql-data-mariadb-server-1' was not "
                      "ready to use", str(err))
        self.assertEqual(
            mock_app_utils.delete_snapshot.call_args_list[-2:],
            [mock.call('snapshot-of-mysql-data-mariadb-server-0',
                       ignore_not_found=True,
                       timeout=app_constants.MARIADB_SNAPSHOT_READY_TIMEOUT),
             mock.call('snapshot-of-mysql-data-mariadb-server-1',
                       ignore_not_found=True,
                       timeout=app_constants.MARIADB_SNAPSHOT_READY_TIMEOUT)])

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_snapshot_class_for_provisioner')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_pvc_provisioner')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils')
    def test__pre_update_backup_actions_class_checked_before_any_change(
            self, mock_app_utils, mock_get_provisioner,
            mock_get_snapshot_class):
        """A missing class on server-1 fails the update before server-0's
        old snapshot is deleted or a new one created."""
        app = self._backup_app()
        mock_app_utils.get_num_provisioned_controllers.return_value = 2
        mock_app_utils.get_user_override.return_value = (False, None)
        mock_get_provisioner.return_value = \
            app_constants.NETAPP_STORAGECLASS_PROVISIONER
        mock_get_snapshot_class.side_effect = ['csi-snapclass', '']

        self.assertRaises(exception.LifecycleSemanticCheckException,
                          self.lifecycle._pre_update_backup_actions, app)

        mock_app_utils.delete_snapshot.assert_not_called()
        mock_app_utils.create_pvc_snapshot.assert_not_called()

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils')
    def test__get_mariadb_snapshot_ready_timeout_default(
            self, mock_app_utils):
        """No override, a null one or no override row: the default."""
        app = self._backup_app()
        mock_app_utils.get_user_override.side_effect = [
            (False, None), (True, None),
            exception.HelmOverrideNotFound(name='mariadb', namespace='openstack')]

        for _ in range(3):
            self.assertEqual(
                app_constants.MARIADB_SNAPSHOT_READY_TIMEOUT,
                self.lifecycle._get_mariadb_snapshot_ready_timeout(app))

        mock_app_utils.get_user_override.assert_called_with(
            app_constants.HELM_CHART_MARIADB,
            app_constants.OVERRIDE_MARIADB_SNAPSHOT_READY_TIMEOUT, app_id=7)

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils')
    def test__get_mariadb_snapshot_ready_timeout_user_override(
            self, mock_app_utils):
        """A user override of 0 or more seconds is used as is."""
        app = self._backup_app()
        for value in (0, 1, 600):
            mock_app_utils.get_user_override.return_value = (True, value)
            self.assertEqual(
                value,
                self.lifecycle._get_mariadb_snapshot_ready_timeout(app))

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils')
    def test__get_mariadb_snapshot_ready_timeout_invalid_raises(
            self, mock_app_utils):
        """A negative, non-integer or boolean override fails the update."""
        app = self._backup_app()
        for value in (-1, '300', 1.5, True, False, [300]):
            mock_app_utils.get_user_override.return_value = (True, value)
            err = self.assertRaises(
                exception.LifecycleSemanticCheckException,
                self.lifecycle._get_mariadb_snapshot_ready_timeout, app)
            self.assertIn(
                app_constants.OVERRIDE_MARIADB_SNAPSHOT_READY_TIMEOUT,
                str(err))

    def test_mariadb_snapshot_ready_timeout_matches_static_overrides(self):
        """The plugin default matches mariadb-static-overrides.yaml.

        The plugin never reads the static overrides, so both copies must be
        kept in sync by hand. The manifests are not part of the package
        source used for the Debian build, so the test is skipped there.
        """
        repo_root = os.path.abspath(os.path.join(
            os.path.dirname(__file__), '..', '..', '..', '..', '..'))
        static_file = os.path.join(
            repo_root, 'stx-openstack-helm-fluxcd',
            'stx-openstack-helm-fluxcd', 'manifests', 'mariadb',
            'mariadb-static-overrides.yaml')
        if not os.path.isfile(static_file):
            self.skipTest('mariadb static overrides are not available in '
                          'this source tree')
        with open(static_file) as f:
            values = yaml.safe_load(f)

        value = values
        for key in app_constants.OVERRIDE_MARIADB_SNAPSHOT_READY_TIMEOUT.split(
                '.'):
            value = value[key]
        self.assertEqual(app_constants.MARIADB_SNAPSHOT_READY_TIMEOUT, value)

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.LOG')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_snapshot_class_for_provisioner',
                return_value='rbd-snapshot')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_pvc_provisioner')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils')
    def test__pre_update_backup_actions_user_timeout(
            self, mock_app_utils, mock_get_provisioner,
            mock_get_snapshot_class, mock_log):
        """A user override sets the shared deadline of the waits."""
        app = self._backup_app()
        mock_app_utils.get_user_override.return_value = (True, 600)
        mock_app_utils.get_num_provisioned_controllers.return_value = 2
        mock_app_utils.delete_snapshot.return_value = True
        mock_app_utils.create_pvc_snapshot.return_value = True
        mock_app_utils.wait_for_snapshot_ready.return_value = True

        self.lifecycle._pre_update_backup_actions(app)

        waits = mock_app_utils.wait_for_snapshot_ready.call_args_list
        self.assertEqual(2, len(waits))
        for wait in waits:
            self.assertLessEqual(wait[0][1], 600)
            self.assertGreater(wait[0][1],
                               app_constants.MARIADB_SNAPSHOT_READY_TIMEOUT)
        mock_log.info.assert_any_call(
            "Waiting up to 600s for the pre-update MariaDB snapshots to be "
            "ready to use")
        mock_log.warning.assert_not_called()
        # The deletes of the old snapshots share the same limit.
        for delete in mock_app_utils.delete_snapshot.call_args_list:
            self.assertEqual(600, delete[1]['timeout'])

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.LOG')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_snapshot_class_for_provisioner',
                return_value='rbd-snapshot')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_pvc_provisioner')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils')
    def test__pre_update_backup_actions_zero_timeout_skips_wait(
            self, mock_app_utils, mock_get_provisioner,
            mock_get_snapshot_class, mock_log):
        """0 takes the snapshots, skips the wait and logs a warning."""
        app = self._backup_app()
        mock_app_utils.get_user_override.return_value = (True, 0)
        mock_app_utils.get_num_provisioned_controllers.return_value = 2
        mock_app_utils.delete_snapshot.return_value = True
        mock_app_utils.create_pvc_snapshot.return_value = True

        self.lifecycle._pre_update_backup_actions(app)

        self.assertEqual(2, mock_app_utils.create_pvc_snapshot.call_count)
        mock_app_utils.wait_for_snapshot_ready.assert_not_called()
        mock_log.warning.assert_called_once()
        self.assertIn(app_constants.OVERRIDE_MARIADB_SNAPSHOT_READY_TIMEOUT,
                      mock_log.warning.call_args[0][0])
        # Only the deletes of the old snapshots, no clean-up. They still
        # wait for the old snapshot to be gone, limited by the default.
        self.assertEqual(2, mock_app_utils.delete_snapshot.call_count)
        for delete in mock_app_utils.delete_snapshot.call_args_list:
            self.assertEqual(app_constants.MARIADB_SNAPSHOT_READY_TIMEOUT,
                             delete[1]['timeout'])

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_snapshot_class_for_provisioner')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack'
                '.get_pvc_provisioner')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils')
    def test__pre_update_backup_actions_invalid_timeout_before_any_change(
            self, mock_app_utils, mock_get_provisioner,
            mock_get_snapshot_class):
        """An invalid wait time fails the update before any snapshot class
        lookup, delete or create."""
        app = self._backup_app()
        mock_app_utils.get_user_override.return_value = (True, -1)
        mock_app_utils.get_num_provisioned_controllers.return_value = 2

        self.assertRaises(exception.LifecycleSemanticCheckException,
                          self.lifecycle._pre_update_backup_actions, app)

        mock_get_provisioner.assert_not_called()
        mock_get_snapshot_class.assert_not_called()
        mock_app_utils.delete_snapshot.assert_not_called()
        mock_app_utils.create_pvc_snapshot.assert_not_called()

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils')
    def test__recover_backup_snapshot(self, mock_app_utils, *_):
        PVC_PREFIX = 'mysql-data-mariadb-server'
        SNAPSHOT_NAME_PREFIX = 'snapshot-of'
        STATEFULSET_NAME = 'mariadb-server'

        for number_of_controllers in (1, 2):
            mock_app_utils.reset_mock()
            app = mock.Mock(inst_path='test_path')

            restore_calls = []
            for i in range(0, number_of_controllers):
                pvc_name = f"{PVC_PREFIX}-{i}"
                snapshot_name = f"{SNAPSHOT_NAME_PREFIX}-{pvc_name}"
                restore_calls.append(
                    mock.call(snapshot_name, pvc_name, STATEFULSET_NAME,
                              path=app.inst_path, update_app_id=app.id))

            # Both the restore loop and the scale-up now use the same
            # provisioned-controller count.
            mock_app_utils.get_num_provisioned_controllers.return_value = \
                number_of_controllers
            # A snapshot was found and restored for each server.
            mock_app_utils.restore_pvc_snapshot.return_value = \
                RestoreResult.RESTORED

            self.lifecycle._recover_backup_snapshot(app)

            # One restore per server (bounded by the provisioned count).
            mock_app_utils.restore_pvc_snapshot.assert_has_calls(restore_calls)
            self.assertEqual(
                mock_app_utils.restore_pvc_snapshot.call_count,
                number_of_controllers)

            # The StatefulSet is scaled up exactly once, after the loop, to the
            # provisioned-controller count.
            mock_app_utils.scale_statefulset.assert_called_once_with(
                STATEFULSET_NAME, number_of_controllers)

    def test__recover_backup_snapshot_uses_provisioned_count_for_loop_and_scale(
            self, *_):
        """Both the restore loop and the scale-up use the provisioned-
        controller count (the value the mariadb chart override uses for
        pod.replicas.server, and hence the number of server PVCs that exist).
        On a duplex with only one controller provisioned, one PVC is restored
        and the StatefulSet is scaled to one."""
        with mock.patch(
                'k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils') \
                as mock_app_utils:
            app = mock.Mock(inst_path='test_path')
            # Only 1 controller provisioned -> 1 server PVC exists.
            mock_app_utils.get_num_provisioned_controllers.return_value = 1
            mock_app_utils.restore_pvc_snapshot.return_value = \
                RestoreResult.RESTORED

            self.lifecycle._recover_backup_snapshot(app)

            # One restore (the single existing PVC)...
            self.assertEqual(
                mock_app_utils.restore_pvc_snapshot.call_count, 1)
            # ...and the StatefulSet is scaled to the provisioned count.
            mock_app_utils.scale_statefulset.assert_called_once_with(
                'mariadb-server', 1)

    def test__recover_backup_snapshot_no_restore_no_scale(self, *_):
        """When no snapshots exist, restore_pvc_snapshot returns NOT_FOUND
        (StatefulSet never scaled down) and the StatefulSet must not be
        scaled."""
        with mock.patch(
                'k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils') \
                as mock_app_utils:
            app = mock.Mock(inst_path='test_path')
            mock_app_utils.get_num_provisioned_controllers.return_value = 2
            # No snapshot found for any server.
            mock_app_utils.restore_pvc_snapshot.return_value = \
                RestoreResult.NOT_FOUND

            self.lifecycle._recover_backup_snapshot(app)

            # Restore was attempted per server, but since nothing was restored
            # and nothing was scaled down, the StatefulSet is left untouched.
            self.assertEqual(
                mock_app_utils.restore_pvc_snapshot.call_count, 2)
            mock_app_utils.scale_statefulset.assert_not_called()

    def test__recover_backup_snapshot_failed_after_scaledown_still_scales(
            self, *_):
        """If a snapshot existed and the StatefulSet was scaled to 0 but the
        restore then failed (FAILED_AFTER_SCALEDOWN), the caller must still
        scale the StatefulSet back up so MariaDB is not stranded at zero
        replicas."""
        with mock.patch(
                'k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils') \
                as mock_app_utils:
            app = mock.Mock(inst_path='test_path')
            mock_app_utils.get_num_provisioned_controllers.return_value = 2
            mock_app_utils.restore_pvc_snapshot.return_value = \
                RestoreResult.FAILED_AFTER_SCALEDOWN

            self.lifecycle._recover_backup_snapshot(app)

            # Even though no restore succeeded, the StatefulSet was left at 0
            # by the restore attempt, so it must be scaled back up.
            mock_app_utils.scale_statefulset.assert_called_once_with(
                'mariadb-server', 2)

    def test__recover_backup_snapshot_zero_provisioned_returns_early(
            self, *_):
        """If get_num_provisioned_controllers() is 0 (count could not be
        determined), the restore is skipped entirely - no restore attempts,
        no scale."""
        with mock.patch(
                'k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils') \
                as mock_app_utils:
            app = mock.Mock(inst_path='test_path')
            mock_app_utils.get_num_provisioned_controllers.return_value = 0

            self.lifecycle._recover_backup_snapshot(app)

            mock_app_utils.restore_pvc_snapshot.assert_not_called()
            mock_app_utils.scale_statefulset.assert_not_called()

    def test__recover_actions(self, *_):
        """Test _recover_actions
        """
        app = mock.Mock()
        app.version = 'FAILED_VERSION'
        app_op = mock.Mock()

        hook_info = {
            LifecycleConstants.EXTRA: {
                LifecycleConstants.FROM_APP_VERSION: 'FAILED_VERSION',
            }
        }

        self.lifecycle._recover_backup_snapshot = mock.Mock()
        self.lifecycle._recover_app_resources_failed_update = mock.Mock()
        self.lifecycle._undeploy_ansible = mock.Mock()

        self.lifecycle._recover_actions(app_op, app, hook_info)

        self.lifecycle._recover_backup_snapshot.assert_called_once_with(app)
        self.lifecycle._recover_app_resources_failed_update.\
            assert_called_once_with(app_op, app)

    def test__recover_actions_skips_restore_for_recovered_version(self, *_):
        """The MariaDB PVC restore must not run on the second recover dispatch.

        sysinv raises the recover hook again once recovery has completed,
        carrying the version that was restored. Re-running the destructive PVC
        restore then would scale the freshly reinstalled MariaDB back down and
        re-restore already-restored data.
        """
        app = mock.Mock()
        app.name = 'stx-openstack'
        app.version = 'RECOVERED_VERSION'
        app_op = mock.Mock()

        hook_info = {
            LifecycleConstants.EXTRA: {
                LifecycleConstants.FROM_APP_VERSION: 'FAILED_VERSION',
            }
        }

        self.lifecycle._recover_backup_snapshot = mock.Mock()
        self.lifecycle._recover_app_resources_failed_update = mock.Mock()
        self.lifecycle._undeploy_ansible = mock.Mock()

        self.lifecycle._recover_actions(app_op, app, hook_info)

        self.lifecycle._recover_backup_snapshot.assert_not_called()

    def test__recover_actions_undeploys_failed_version(self, *_):
        """The dispatch carrying the failed version retires its playbooks."""
        app = mock.Mock()
        app.name = 'stx-openstack'
        app.version = 'FAILED_VERSION'
        app_op = mock.Mock()

        hook_info = {
            LifecycleConstants.EXTRA: {
                LifecycleConstants.FROM_APP_VERSION: 'FAILED_VERSION',
            }
        }

        self.lifecycle._recover_backup_snapshot = mock.Mock()
        self.lifecycle._recover_app_resources_failed_update = mock.Mock()
        self.lifecycle._undeploy_ansible = mock.Mock()

        self.lifecycle._recover_actions(app_op, app, hook_info)

        self.lifecycle._undeploy_ansible.assert_called_once_with(app)

    def test__recover_actions_skips_undeploy_for_recovered_version(self, *_):
        """The second dispatch must not retire the recovered version.

        sysinv raises the recover hook again once recovery has completed, that
        time carrying the version that was restored. Undeploying then would
        delete the tree that was just recovered to.
        """
        app = mock.Mock()
        app.name = 'stx-openstack'
        app.version = 'RECOVERED_VERSION'
        app_op = mock.Mock()

        hook_info = {
            LifecycleConstants.EXTRA: {
                LifecycleConstants.FROM_APP_VERSION: 'FAILED_VERSION',
            }
        }

        self.lifecycle._recover_backup_snapshot = mock.Mock()
        self.lifecycle._recover_app_resources_failed_update = mock.Mock()
        self.lifecycle._undeploy_ansible = mock.Mock()

        self.lifecycle._recover_actions(app_op, app, hook_info)

        self.lifecycle._undeploy_ansible.assert_not_called()

    def test__is_failed_update_version_missing_payload(self, *_):
        """A hook with no FROM_APP_VERSION is treated as the failed version."""
        app = mock.Mock()
        app.version = 'SOME_VERSION'

        self.assertTrue(
            self.lifecycle._is_failed_update_version(app, {}))
        self.assertTrue(
            self.lifecycle._is_failed_update_version(
                app, {LifecycleConstants.EXTRA: {}}))
        self.assertTrue(
            self.lifecycle._is_failed_update_version(app, None))

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.lifecycle_utils')
    def test__app_lifecycle_actions(self, mock_lifecycle_utils, *_):
        app = mock.Mock()
        app.name = 'test'

        self.lifecycle.pre_apply = mock.Mock()
        self.lifecycle.post_apply = mock.Mock()
        self.lifecycle.pre_remove = mock.Mock()
        self.lifecycle.post_remove = mock.Mock()

        self.lifecycle._create_app_specific_resources_pre_apply = mock.Mock()
        self.lifecycle._delete_app_specific_resources_post_remove = mock.Mock()
        self.lifecycle._recover_actions = mock.Mock()

        self.lifecycle._semantic_check_evaluate_app_reapply = mock.Mock()
        self.lifecycle._pre_apply_check = mock.Mock()
        self.lifecycle._pre_remove_check = mock.Mock()

        self.lifecycle._pre_update_actions = mock.Mock()
        self.lifecycle._post_update_image_actions = mock.Mock()
        self.lifecycle.post_apply_manifest = mock.Mock()

        mocked_methods = [
            self.lifecycle.pre_apply,
            self.lifecycle.post_apply,
            self.lifecycle.post_apply_manifest,
            self.lifecycle.pre_remove,
            self.lifecycle.post_remove,
            self.lifecycle._create_app_specific_resources_pre_apply,
            self.lifecycle._delete_app_specific_resources_post_remove,
            self.lifecycle._recover_actions,
            self.lifecycle._semantic_check_evaluate_app_reapply,
            self.lifecycle._pre_apply_check,
            self.lifecycle._pre_remove_check,
            self.lifecycle._pre_update_actions,
            self.lifecycle._post_update_image_actions,
        ]

        class FakeHookInfo(mock.Mock):
            """Mock hook_info: a field set to an exception raises it when read."""
            def __getattribute__(self, name):
                value = super().__getattribute__(name)
                if not name.startswith('_') and \
                        name in object.__getattribute__(self, '__dict__') and \
                        (isinstance(value, BaseException) or
                        (isinstance(value, type) and issubclass(value, BaseException))):
                    raise value
                return value

        operation_cases = [
            {
                'hook_info': mock.Mock(
                    lifecycle_type=LifecycleConstants.APP_LIFECYCLE_TYPE_OPERATION,
                    operation=constants.APP_APPLY_OP,
                    relative_timing=LifecycleConstants.APP_LIFECYCLE_TIMING_PRE,
                ),
                'assertions': [
                    self.lifecycle.pre_apply.assert_called_once,
                    self.lifecycle.post_apply.assert_not_called,
                ]
            },
            {
                'hook_info': mock.Mock(
                    lifecycle_type=LifecycleConstants.APP_LIFECYCLE_TYPE_OPERATION,
                    operation=constants.APP_APPLY_OP,
                    relative_timing=LifecycleConstants.APP_LIFECYCLE_TIMING_POST,
                ),
                'assertions': [
                    self.lifecycle.pre_apply.assert_not_called,
                    self.lifecycle.post_apply.assert_called_once,
                ]
            },
            {
                'hook_info': mock.Mock(
                    lifecycle_type=LifecycleConstants.APP_LIFECYCLE_TYPE_OPERATION,
                    operation=constants.APP_REMOVE_OP,
                    relative_timing=LifecycleConstants.APP_LIFECYCLE_TIMING_PRE,
                ),
                'assertions': [
                    self.lifecycle.pre_remove.assert_called,
                    self.lifecycle.post_remove.assert_not_called,
                ]
            },
            {
                'hook_info': mock.Mock(
                    lifecycle_type=LifecycleConstants.APP_LIFECYCLE_TYPE_OPERATION,
                    operation=constants.APP_REMOVE_OP,
                    relative_timing=LifecycleConstants.APP_LIFECYCLE_TIMING_POST,
                ),
                'assertions': [
                    self.lifecycle.pre_remove.assert_not_called,
                    self.lifecycle.post_remove.assert_called_once,
                ]
            },
        ]

        resource_cases = [
            {
                'hook_info': mock.Mock(
                    lifecycle_type=LifecycleConstants.APP_LIFECYCLE_TYPE_RESOURCE,
                    operation=constants.APP_APPLY_OP,
                    relative_timing=LifecycleConstants.APP_LIFECYCLE_TIMING_PRE,
                ),
                'assertions': [
                    self.lifecycle._create_app_specific_resources_pre_apply.assert_called_once,
                    self.lifecycle._delete_app_specific_resources_post_remove.assert_not_called,
                    self.lifecycle._recover_actions.assert_not_called,
                ]
            },
            {
                'hook_info': mock.Mock(
                    lifecycle_type=LifecycleConstants.APP_LIFECYCLE_TYPE_RESOURCE,
                    operation=constants.APP_REMOVE_OP,
                    relative_timing=LifecycleConstants.APP_LIFECYCLE_TIMING_POST,
                ),
                'assertions': [
                    self.lifecycle._create_app_specific_resources_pre_apply.assert_not_called,
                    self.lifecycle._delete_app_specific_resources_post_remove.assert_called_once,
                    self.lifecycle._recover_actions.assert_not_called,
                ]
            },
            {
                'hook_info': FakeHookInfo(
                    lifecycle_type=LifecycleConstants.APP_LIFECYCLE_TYPE_RESOURCE,
                    operation=constants.APP_RECOVER_OP,
                    relative_timing=NotImplementedError(
                        "Cannot load 'relative_timing' in the base class"),
                ),
                'assertions': [
                    self.lifecycle._create_app_specific_resources_pre_apply.assert_not_called,
                    self.lifecycle._delete_app_specific_resources_post_remove.assert_not_called,
                    self.lifecycle._recover_actions.assert_called_once,
                ],
                # recover should not require 'relative_timing' to be set
                'except': None
            },
            {
                'hook_info': FakeHookInfo(
                    lifecycle_type=LifecycleConstants.APP_LIFECYCLE_TYPE_RESOURCE,
                    operation=constants.APP_APPLY_OP,
                    relative_timing=NotImplementedError(
                            "Cannot load 'relative_timing' in the base class")
                ),
                'assertions': [
                    self.lifecycle._create_app_specific_resources_pre_apply.assert_not_called,
                    self.lifecycle._delete_app_specific_resources_post_remove.assert_not_called,
                    self.lifecycle._recover_actions.assert_not_called,
                ],
                'except': NotImplementedError
            }
        ]

        semantic_cases = [
            {
                'hook_info': mock.Mock(
                    lifecycle_type=LifecycleConstants.APP_LIFECYCLE_TYPE_SEMANTIC_CHECK,
                    operation=constants.APP_EVALUATE_REAPPLY_OP,
                    mode=LifecycleConstants.APP_LIFECYCLE_MODE_AUTO,
                ),
                'assertions': [
                    self.lifecycle._semantic_check_evaluate_app_reapply.assert_called_once,
                    self.lifecycle._pre_apply_check.assert_not_called,
                    self.lifecycle._pre_remove_check.assert_not_called,
                ]
            },
            {
                'hook_info': mock.Mock(
                    lifecycle_type=LifecycleConstants.APP_LIFECYCLE_TYPE_SEMANTIC_CHECK,
                    operation=constants.APP_APPLY_OP,
                    mode=LifecycleConstants.APP_LIFECYCLE_MODE_AUTO,
                    relative_timing=LifecycleConstants.APP_LIFECYCLE_TIMING_PRE,
                ),
                'assertions': [
                    self.lifecycle._semantic_check_evaluate_app_reapply.assert_not_called,
                    self.lifecycle._pre_apply_check.assert_called_once,
                    self.lifecycle._pre_remove_check.assert_not_called,
                ]
            },
            {
                'hook_info': mock.Mock(
                    lifecycle_type=LifecycleConstants.APP_LIFECYCLE_TYPE_SEMANTIC_CHECK,
                    operation=constants.APP_APPLY_OP,
                    mode=LifecycleConstants.APP_LIFECYCLE_MODE_MANUAL,
                    relative_timing=LifecycleConstants.APP_LIFECYCLE_TIMING_PRE,
                ),
                'assertions': [
                    self.lifecycle._semantic_check_evaluate_app_reapply.assert_not_called,
                    self.lifecycle._pre_apply_check.assert_called_once,
                    self.lifecycle._pre_remove_check.assert_not_called,
                ]
            },
            {
                'hook_info': mock.Mock(
                    lifecycle_type=LifecycleConstants.APP_LIFECYCLE_TYPE_SEMANTIC_CHECK,
                    operation=constants.APP_REMOVE_OP,
                    mode=LifecycleConstants.APP_LIFECYCLE_MODE_MANUAL,
                    relative_timing=LifecycleConstants.APP_LIFECYCLE_TIMING_PRE,
                ),
                'assertions': [
                    self.lifecycle._semantic_check_evaluate_app_reapply.assert_not_called,
                    self.lifecycle._pre_apply_check.assert_not_called,
                    self.lifecycle._pre_remove_check.assert_called_once,
                ]
            },
        ]

        manifest_cases = [
            {
                'hook_info': mock.Mock(
                    lifecycle_type=LifecycleConstants.APP_LIFECYCLE_TYPE_MANIFEST,
                    operation=constants.APP_APPLY_OP,
                    relative_timing=LifecycleConstants.APP_LIFECYCLE_TIMING_PRE,
                ),
                'assertions': [
                    self.lifecycle._pre_update_actions.assert_called,
                    self.lifecycle.post_apply_manifest.assert_not_called,
                ]
            },
            {
                'hook_info': mock.Mock(
                    lifecycle_type=LifecycleConstants.APP_LIFECYCLE_TYPE_MANIFEST,
                    operation=constants.APP_APPLY_OP,
                    relative_timing=LifecycleConstants.APP_LIFECYCLE_TIMING_POST,
                ),
                'assertions': [
                    self.lifecycle._pre_update_actions.assert_not_called,
                    self.lifecycle.post_apply_manifest.assert_called,
                ]
            },
        ]

        cases = operation_cases + resource_cases + semantic_cases + manifest_cases

        for case in cases:
            hook_info = case['hook_info']
            expected = case.get('except')
            try:
                self.lifecycle.app_lifecycle_actions(None, 'conductor_obj_test', None, app, hook_info)
            except Exception as e:
                self.assertIsNotNone(expected, "unexpected %r in case except" % e)
                self.assertTrue(issubclass(expected, BaseException))
                self.assertIsInstance(e, expected)
            else:
                self.assertIsNone(expected, "expected %r was not raised" % expected)

            for assertion in case['assertions']:
                assertion()

            for mocked_method in mocked_methods:
                mocked_method.reset_mock()

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils')
    def test__post_update_image_actions(self, mock_app_utils, *_):
        app = mock.Mock(
            sync_imgfile='sample_name_test',
        )
        app.name = 'name'

        mocked_methods = [
            mock_app_utils.get_residual_images,
            mock_app_utils.delete_residual_images,
        ]

        cases = [
            {
                'version_list': [],
                'residual_images': [],
                'assertions': [
                    mock_app_utils.get_residual_images.assert_not_called,
                    mock_app_utils.delete_residual_images.assert_not_called,
                ]
            },
            {
                'version_list': ['1.1', '2.0'],
                'residual_images': [],
                'assertions': [
                    mock_app_utils.get_residual_images.assert_called_once,
                    mock_app_utils.delete_residual_images.assert_not_called,
                ]
            },
            {
                'version_list': ['1.1', '2.0'],
                'residual_images': ['test'],
                'assertions': [
                    mock_app_utils.get_residual_images.assert_called_once,
                    mock_app_utils.delete_residual_images.assert_called_once
                ]
            },
        ]

        for case in cases:
            mock_app_utils.get_app_version_list.return_value = case['version_list']
            mock_app_utils.get_residual_images.return_value = case['residual_images']

            self.lifecycle._post_update_image_actions(app)

            for assertion in case['assertions']:
                assertion()

            for mocked_method in mocked_methods:
                mocked_method.reset_mock()

    def _create_hosts_and_labels(self, host_cfgs):
        last_octet = 0
        for name, config in host_cfgs.items():
            subfunctions = [config["personality"]]
            if subfunction := config.get("subfunction", None):  # noqa: E225,E231,E701,E999
                subfunctions.append(subfunction)
            host = dbutils.create_test_ihost(
                uuid=None,
                forisystemid=self.system.id,
                hostname=name,
                personality=config["personality"],
                subfunctions=','.join(subfunctions),
                invprovision=config.get("invprovision", constants.PROVISIONED),
                mgmt_mac=f"1E:AA:03:4F:C0:{last_octet:02x}"
            )
            for label_key, label_value in config.get("labels", dict()).items():
                self.dbapi.label_create(host.uuid, {"host_id": host.id,
                                                    "label_key": label_key,
                                                    "label_value": label_value})
            last_octet += 1

    def _test_semantic_check_vswitch_config(self, host_cfgs, exception_msg_regex=None):
        self._create_hosts_and_labels(host_cfgs)
        if exception_msg_regex:
            self.assertRaisesRegex(
                exception.LifecycleSemanticCheckException,
                exception_msg_regex,
                self.lifecycle._semantic_check_vswitch_config,
                self.dbapi
            )
        else:
            self.lifecycle._semantic_check_vswitch_config(self.dbapi)

    def test_semantic_check_vswitch_config_pass_aio_sx(self):
        self._test_semantic_check_vswitch_config({
            "controller-0": {
                "personality": constants.CONTROLLER,
                "subfunction": constants.WORKER,
                "labels": {
                    "openstack-compute-node": "enabled",
                    "openvswitch": "enabled",
                }
            },
        })

    @mock.patch.object(lifecycle_openstack.OpenstackAppLifecycleOperator,
                       '_get_vswitch_label_combinations',
                       return_value=EXTENDED_VSWITCH_ALLOWED_COMBINATIONS)
    def test_semantic_check_vswitch_config_fail_aio_sx_conflicting(self, *_):
        self._test_semantic_check_vswitch_config(
            {
                "controller-0": {
                    "personality": constants.CONTROLLER,
                    "subfunction": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "openvswitch": "enabled",
                        "other-vswitch": "enabled",
                    }
                },
            },
            "^There are conflicting vswitch configurations: "
            "openvswitch=enabled, other-vswitch=enabled$"
        )

    def test_semantic_check_vswitch_config_fail_aio_sx_dpdk_only(self, *_):
        self._test_semantic_check_vswitch_config(
            {
                "controller-0": {
                    "personality": constants.CONTROLLER,
                    "subfunction": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "dpdk": "enabled",
                    }
                },
            },
            "^There are conflicting vswitch configurations: "
            "dpdk=enabled$"
        )

    def test_semantic_check_vswitch_config_fail_aio_sx_no_label(self):
        self._test_semantic_check_vswitch_config(
            {
                "controller-0": {
                    "personality": constants.CONTROLLER,
                    "subfunction": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                    }
                },
            },
            "^None of the openstack-enabled compute nodes have vswitch configured$"
        )

    @mock.patch.object(lifecycle_openstack.OpenstackAppLifecycleOperator,
                       '_get_vswitch_label_combinations',
                       return_value=EXTENDED_VSWITCH_ALLOWED_COMBINATIONS)
    def test_semantic_check_vswitch_config_pass_standard(self, *_):
        self._test_semantic_check_vswitch_config({
            "controller-0": {
                "personality": constants.CONTROLLER,
                "labels": {
                    "openstack-compute-node": "enabled",
                    "openvswitch": "enabled",
                    "other-vswitch": "enabled",
                }
            },
            "controller-1": {
                "personality": constants.CONTROLLER,
                "labels": {
                    "openstack-compute-node": "enabled",
                }
            },
            "worker-0": {
                "personality": constants.WORKER,
                "labels": {
                    "openstack-compute-node": "enabled",
                    "openvswitch": "enabled",
                }
            },
            "worker-1": {
                "personality": constants.WORKER,
                "labels": {
                    "openstack-compute-node": "enabled",
                    "openvswitch": "enabled",
                }
            },
            "worker-2": {
                "personality": constants.WORKER,
                "invprovision": constants.UNPROVISIONED,
                "labels": {
                    "openstack-compute-node": "enabled",
                    "openvswitch": "enabled",
                    "other-vswitch": "enabled",
                }
            },
            "worker-3": {
                "personality": constants.WORKER,
                "labels": {
                    "openvswitch": "enabled",
                    "other-vswitch": "enabled",
                }
            },
            "worker-4": {
                "personality": constants.WORKER,
                "labels": {
                    "not-a-vswitch-label": "enabled",
                }
            },
        })

    @mock.patch.object(lifecycle_openstack.OpenstackAppLifecycleOperator,
                       '_get_vswitch_label_combinations',
                       return_value=EXTENDED_VSWITCH_ALLOWED_COMBINATIONS)
    def test_semantic_check_vswitch_config_fail_standard_conflicting(self, *_):
        self._test_semantic_check_vswitch_config(
            {
                "controller-0": {
                    "personality": constants.CONTROLLER,
                },
                "worker-0": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "openvswitch": "enabled",
                        "other-vswitch": "enabled",
                    }
                },
                "worker-1": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "openvswitch": "enabled",
                        "dpdk": "enabled",
                        "other-vswitch": "enabled",
                    }
                },
                "worker-2": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "openvswitch": "enabled",
                        "other-vswitch": "enabled",
                    }
                },
                "worker-3": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "openvswitch": "enabled",
                        "dpdk": "enabled",
                        "other-vswitch": "enabled",
                    }
                },
                "worker-4": {
                    "personality": constants.WORKER,
                    "invprovision": constants.UNPROVISIONED,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "openvswitch": "enabled",
                        "other-vswitch": "enabled",
                        "other-vswitch": "enabled",
                    }
                },
                "worker-5": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openvswitch": "enabled",
                        "dpdk": "enabled",
                        "other-vswitch": "enabled",
                    }
                },
            },
            "^There are conflicting vswitch configurations: "
            "dpdk=enabled, openvswitch=enabled, other-vswitch=enabled$"
        )

    def test_semantic_check_vswitch_config_fail_standard_no_labels(self):
        self._test_semantic_check_vswitch_config(
            {
                "controller-0": {
                    "personality": constants.CONTROLLER,
                },
                "worker-0": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "not-a-vswitch-label": "enabled",
                    }
                },
                "worker-1": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "openvswitch": "disabled",
                    }
                },
                "worker-2": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                    }
                },
                "worker-3": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "openvswitch": "enabled",
                    }
                },
                "worker-4": {
                    "personality": constants.WORKER,
                    "invprovision": constants.UNPROVISIONED,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "openvswitch": "enabled",
                    }
                },
                "worker-5": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openvswitch": "enabled",
                        "dpdk": "enabled",
                    }
                },
            },
            "^There are openstack-enabled compute nodes with no vswitch configuration$"
        )

    @mock.patch.object(lifecycle_openstack.OpenstackAppLifecycleOperator,
                       '_get_vswitch_label_combinations',
                       return_value=EXTENDED_VSWITCH_ALLOWED_COMBINATIONS)
    def test_semantic_check_vswitch_config_fail_standard_misconfigured(self, *_):
        self._test_semantic_check_vswitch_config(
            {
                "controller-0": {
                    "personality": constants.CONTROLLER,
                },
                "worker-0": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "other-vswitch": "enabled",
                    }
                },
                "worker-1": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "other-vswitch": "enabled",
                    }
                },
                "worker-2": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "openvswitch": "enabled",
                    }
                },
                "worker-3": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "other-vswitch": "enabled",
                    }
                },
                "worker-4": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "openvswitch": "enabled",
                        "dpdk": "enabled",
                    }
                },
                "worker-5": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "openvswitch": "enabled",
                    }
                },
                "worker-6": {
                    "personality": constants.WORKER,
                    "invprovision": constants.UNPROVISIONED,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "other-vswitch": "enabled",
                        "openvswitch": "enabled",
                        "dpdk": "enabled",
                    }
                },
                "worker-7": {
                    "personality": constants.WORKER,
                    "labels": {
                        "other-vswitch": "enabled",
                        "openvswitch": "enabled",
                        "dpdk": "enabled",
                    }
                },
            },
            "^There are conflicting vswitch configurations: "
            "dpdk=enabled, openvswitch=enabled, other-vswitch=enabled$"
        )

    @mock.patch.object(lifecycle_openstack.OpenstackAppLifecycleOperator,
                       '_get_vswitch_label_combinations',
                       return_value=EXTENDED_VSWITCH_ALLOWED_COMBINATIONS)
    def test_semantic_check_vswitch_config_fail_standard_no_labels_conflicting(self, *_):
        self._test_semantic_check_vswitch_config(
            {
                "controller-0": {
                    "personality": constants.CONTROLLER,
                },
                "worker-0": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "other-vswitch": "enabled",
                    }
                },
                "worker-1": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "openvswitch": "enabled",
                        "dpdk": "enabled",
                        "other-vswitch": "enabled"
                    }
                },
                "worker-2": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                    }
                },
                "worker-3": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "openvswitch": "enabled",
                    }
                },
                "worker-4": {
                    "personality": constants.WORKER,
                    "invprovision": constants.UNPROVISIONED,
                    "labels": {
                        "openstack-compute-node": "enabled",
                        "openvswitch": "enabled",
                    }
                },
                "worker-5": {
                    "personality": constants.WORKER,
                    "labels": {
                        "openvswitch": "enabled",
                        "dpdk": "enabled",
                    }
                },
            },
            "^There are openstack-enabled compute nodes with no vswitch configuration and "
            "there are conflicting vswitch configurations: "
            "dpdk=enabled, openvswitch=enabled, other-vswitch=enabled$"
        )

    @mock.patch('k8sapp_openstack.utils.create_aodh_rest_notifier_ca_cert_secret')
    @mock.patch('k8sapp_openstack.helpers.ldap.check_group', return_value=False)
    @mock.patch('k8sapp_openstack.helpers.ldap.add_group', return_value=True)
    @mock.patch('k8sapp_openstack.utils.create_clients_working_directory', return_value=True)
    @mock.patch('k8sapp_openstack.utils.get_clients_working_directory', return_value='/custom/path')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.lifecycle_utils.create_local_registry_secrets')
    @mock.patch('k8sapp_openstack.utils.create_storage_ca_cert_secret')
    @mock.patch('k8sapp_openstack.utils.migrate_legacy_netapp_ca_cert_secret')
    @mock.patch('k8sapp_openstack.utils.pre_apply_create_dex_resources_secret')
    @mock.patch('sysinv.common.kubernetes.KubeOperator')
    def test_create_app_specific_resources_pre_apply_success(
        self,
        mock_kube_operator,
        mock_create_dex_credentials_secret,
        mock_migrate_legacy_netapp_ca_cert_secret,
        mock_create_storage_ca_cert_secret,
        mock_create_local_registry_secrets,
        mock_get_working_dir,
        mock_create_dir,
        mock_add_group,
        mock_check_group,
        mock_create_aodh_rest_notifier_ca_cert_secret,
        *_
    ):
        """ Test the pre-apply actions for creating app-specific resources. """

        app_op = mock.Mock()
        app = mock.Mock(name='test_app', version='1.0')
        hook_info = mock.Mock()

        mock_kube = mock_kube_operator.return_value
        mock_kube.kube_get_config_map.return_value = True

        self.lifecycle._create_app_specific_resources_pre_apply(app_op, app, hook_info)

        mock_create_dex_credentials_secret.assert_called_once()
        mock_migrate_legacy_netapp_ca_cert_secret.assert_called_once()
        mock_create_storage_ca_cert_secret.assert_called_once()
        mock_create_aodh_rest_notifier_ca_cert_secret.assert_called_once()
        mock_create_local_registry_secrets.assert_called_once()
        mock_kube.kube_delete_config_map.assert_called_once()
        mock_check_group.assert_called_once()
        mock_add_group.assert_called_once()
        mock_create_dir.assert_called_once_with(path='/custom/path')

    @mock.patch('k8sapp_openstack.utils.create_aodh_rest_notifier_ca_cert_secret')
    @mock.patch('k8sapp_openstack.helpers.ldap.check_group', return_value=False)
    @mock.patch('k8sapp_openstack.helpers.ldap.add_group', return_value=True)
    @mock.patch('k8sapp_openstack.utils.create_clients_working_directory', return_value=True)
    @mock.patch('k8sapp_openstack.utils.get_clients_working_directory', return_value='/custom/path')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.lifecycle_utils.create_local_registry_secrets')
    @mock.patch('sysinv.common.kubernetes.KubeOperator')
    def test_create_app_specific_resources_pre_apply_failed(
            self,
            mock_kube_operator,
            mock_create_local_registry_secrets,
            mock_get_working_dir,
            mock_create_dir,
            mock_add_group,
            mock_check_group,
            mock_create_aodh_rest_notifier_ca_cert_secret):
        """ Test the pre-apply actions for creating app-specific resources with a failure. """

        mock_kube = mock_kube_operator.return_value
        mock_kube.kube_get_config_map.side_effect = RuntimeError("Simulated kube failure")

        app_op = mock.Mock()
        app = mock.Mock(name='test_app', version='1.0')
        hook_info = mock.Mock()

        self.assertRaises(
            RuntimeError,
            self.lifecycle._create_app_specific_resources_pre_apply,
            app_op,
            app,
            hook_info
        )

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.is_ceph_backend_available')
    def test_pre_apply_copy_storage_backend_config_rook_ceph_success(
        self,
        mock_is_ceph_backend_available,
        *_
    ):
        """Test when rook-ceph backend is available."""

        mock_kube = mock.Mock()
        fake_configmap = mock.Mock()
        fake_configmap.metadata.resource_version = "1.0"
        fake_configmap.metadata.namespace = "rook-ceph"
        fake_configmap.metadata.name = "rook-ceph"

        mock_is_ceph_backend_available.return_value = (True, "")
        mock_kube.kube_read_config_map.return_value = fake_configmap

        self.lifecycle._pre_apply_copy_storage_backend_config(mock_kube)

        mock_kube.kube_read_config_map.assert_called_once_with(
            self.lifecycle.APP_OPENSTACK_RESOURCE_CONFIG_MAP,
            app_constants.HELM_NS_ROOK_CEPH
        )
        mock_kube.kube_create_config_map.assert_called_once_with(
            common.HELM_NS_OPENSTACK,
            fake_configmap
        )
        assert fake_configmap.metadata.resource_version is None
        assert fake_configmap.metadata.namespace == common.HELM_NS_OPENSTACK
        assert fake_configmap.metadata.name == self.lifecycle.APP_OPENSTACK_RESOURCE_CONFIG_MAP

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.is_ceph_backend_available')
    def test_pre_apply_copy_storage_backend_config_rook_ceph_missing_configmap(
        self,
        mock_is_ceph_backend_available,
        *_
    ):
        """Test when rook-ceph backend is available but configmap is missing."""

        mock_kube = mock.Mock()

        mock_is_ceph_backend_available.return_value = (True, "")
        mock_kube.kube_read_config_map.return_value = None

        self.assertRaises(
            exception.LifecycleMissingInfo,
            self.lifecycle._pre_apply_copy_storage_backend_config,
            mock_kube
        )

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.is_ceph_backend_available',
                return_value=(False, "Other reason"))
    def test_pre_apply_copy_storage_backend_config_backend_not_configured(
        self,
        *_
    ):
        """Test when Host Ceph and Rook-ceph are not available."""

        mock_kube = mock.Mock()
        mock_kube.kube_read_config_map.return_value = None

        self.lifecycle._pre_apply_copy_storage_backend_config(mock_kube)

        mock_kube.kube_read_config_map.assert_not_called()

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.is_ceph_backend_available')
    def test_pre_apply_copy_storage_backend_config_rook_unavailable_skips(
        self,
        mock_is_ceph_backend_available,
        *_
    ):
        """Host-based Ceph support has been removed.

        When Rook Ceph is not available the Ceph ConfigMap copy is skipped
        entirely; there is no longer a host-ceph fallback namespace.
        """
        mock_kube = mock.Mock()

        mock_is_ceph_backend_available.return_value = (False, "Other reason")
        mock_kube.kube_read_config_map.return_value = mock.Mock()

        self.lifecycle._pre_apply_copy_storage_backend_config(mock_kube)

        mock_kube.kube_read_config_map.assert_not_called()
        mock_kube.kube_create_config_map.assert_not_called()

    @mock.patch('k8sapp_openstack.utils.force_finalize_namespace')
    @mock.patch('k8sapp_openstack.utils.strip_stuck_pvc_finalizers')
    @mock.patch('k8sapp_openstack.utils.delete_aodh_rest_notifier_ca_cert_secret')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.lifecycle_utils')
    @mock.patch('k8sapp_openstack.utils.delete_storage_ca_cert_secret')
    @mock.patch('k8sapp_openstack.utils.delete_dex_secret')
    @mock.patch(
        'k8sapp_openstack.lifecycle.lifecycle_openstack.OpenstackAppLifecycleOperator._post_remove_ldap_actions'
    )
    def test_delete_app_specific_resources_post_remove(
            self,
            mock_post_remove_ldap_actions,
            mock_delete_dex_secret,
            mock_delete_storage_ca_cert_secret,
            mock_lifecycle_utils,
            mock_delete_aodh_rest_notifier_ca_cert_secret,
            mock_strip_stuck_pvc_finalizers,
            mock_force_finalize_namespace):
        """ Test the post-remove actions for deleting app-specific resources. """

        app_op = mock.Mock()
        app = mock.Mock()
        hook_info = mock.Mock()

        self.lifecycle._delete_app_specific_resources_post_remove(app_op, app, hook_info)

        mock_lifecycle_utils.delete_local_registry_secrets.assert_called_once()
        mock_lifecycle_utils.delete_persistent_volume_claim.assert_called_once()
        mock_lifecycle_utils.delete_configmap.assert_called_once()
        mock_delete_dex_secret.assert_called_once()
        mock_delete_storage_ca_cert_secret.assert_called_once()
        mock_delete_aodh_rest_notifier_ca_cert_secret.assert_called_once()
        mock_strip_stuck_pvc_finalizers.assert_called_once()
        mock_lifecycle_utils.delete_namespace.assert_called_once()
        mock_post_remove_ldap_actions.assert_called_once()

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.utils.HostHelper.get_active_controller')
    @mock.patch(
        'k8sapp_openstack.lifecycle.lifecycle_openstack.utils.is_host_simplex_controller',
        return_value=True
    )
    def test_pre_apply_check_fail_vim_services(self, mock_simplex, mock_get_active_controller):
        """ Test the pre-apply check for VIM services when they are not enabled. """

        active_controller = mock.Mock(vim_progress_status="not-enabled")
        active_controller.hostname = 'controller-0'
        mock_get_active_controller.return_value = active_controller

        self.assertRaises(
            exception.LifecycleSemanticCheckException,
            self.lifecycle._pre_apply_check,
            mock.Mock(),
            mock.Mock(name='test_app'),
            mock.Mock()
        )

    @mock.patch('k8sapp_openstack.helpers.ldap.check_group', return_value=False)
    @mock.patch('k8sapp_openstack.helpers.ldap.add_group', return_value=True)
    @mock.patch('k8sapp_openstack.utils.create_clients_working_directory', return_value=True)
    @mock.patch('k8sapp_openstack.utils.get_clients_working_directory', return_value='/custom/path')
    def test_pre_apply_ldap_actions_success(
            self,
            mock_get_dir,
            mock_create_dir,
            mock_add_group,
            mock_check_group):
        """ Test the pre-apply LDAP actions for creating a group and directory. """

        app = mock.Mock(name='test_app', version='1.0')

        self.lifecycle._pre_apply_ldap_actions(app)

        mock_check_group.assert_called_once()
        mock_add_group.assert_called_once()
        mock_create_dir.assert_called_once_with(path='/custom/path')

    @mock.patch('k8sapp_openstack.helpers.ldap.check_group', return_value=True)
    @mock.patch('k8sapp_openstack.helpers.ldap.delete_group')
    @mock.patch('k8sapp_openstack.utils.delete_clients_working_directory', return_value=True)
    def test_post_remove_ldap_actions_success(self, mock_delete_dir, mock_delete_group, mock_check_group):
        """ Test the post-remove LDAP actions for deleting a group and directory. """

        self.lifecycle._post_remove_ldap_actions()

        mock_delete_dir.assert_called_once()
        mock_check_group.assert_called_once()
        mock_delete_group.assert_called_once()

    def test__post_remove_missing_extra(self):
        """ Test post_remove with missing extra information. """

        context = mock.Mock()
        conductor_obj = mock.Mock()
        hook_info = {}

        self.assertRaises(
            exception.LifecycleMissingInfo,
            self.lifecycle.post_remove,
            context,
            conductor_obj,
            hook_info
        )

    def test__post_remove_missing_app_removed(self):
        """ Test post_remove with missing app_removed information. """

        context = mock.Mock()
        conductor_obj = mock.Mock()
        hook_info = {
            LifecycleConstants.EXTRA: {}
        }

        self.assertRaises(
            exception.LifecycleMissingInfo,
            self.lifecycle.post_remove,
            context,
            conductor_obj,
            hook_info
        )

    def test__post_remove_app_removed_true(self):
        """ Test post_remove with app_removed set to True. """

        context = mock.Mock()
        conductor_obj = mock.Mock()
        hook_info = {
            LifecycleConstants.EXTRA: {
                LifecycleConstants.APP_REMOVED: True
            }
        }

        self.lifecycle.post_remove(context, conductor_obj, hook_info)

        conductor_obj._update_vim_config.assert_called_once_with(context)
        conductor_obj._update_radosgw_config.assert_called_once_with(context)

    def test__post_remove_app_removed_false(self):
        """ Test post_remove with app_removed set to False. """

        context = mock.Mock()
        conductor_obj = mock.Mock()
        hook_info = {
            LifecycleConstants.EXTRA: {
                LifecycleConstants.APP_REMOVED: False
            }
        }

        self.lifecycle.post_remove(context, conductor_obj, hook_info)

        conductor_obj._update_vim_config.assert_not_called()
        conductor_obj._update_radosgw_config.assert_not_called()

    def test_semantic_check_datanet_config_fail_multiple_datanets_in_same_interface(self):
        """
        Simulates configurations where multiple data networks are associated with the same
        interface, in multiple openstack-enabled worker nodes, to assert that the semantic check
        fails with the proper messages.
        """

        datanetworks = []
        for dn_id in range(3):
            datanetworks.append(dbutils.create_test_datanetwork(
                name=f"dn{dn_id}",
                network_type=constants.DATANETWORK_TYPE_VLAN,
                mtu=1500))

        def create_host_and_iface(index):
            host = dbutils.create_test_ihost(
                uuid=None,
                forisystemid=self.system.id,
                hostname=f"compute-{index}",
                personality=constants.WORKER,
                subfunctions=constants.WORKER,
                invprovision=constants.PROVISIONED,
                mgmt_mac=f"1E:AA:03:4F:C0:{index:02x}"
            )

            self.dbapi.label_create(host.uuid, {"host_id": host.id,
                                                "label_key": "openstack-compute-node",
                                                "label_value": "enabled"})

            iface = dbutils.create_test_interface(
                ifname=f"data{index}",
                ifclass=constants.INTERFACE_CLASS_DATA,
                forihostid=host.id,
                ihost_uuid=host.uuid)

            for dn in datanetworks:
                dbutils.create_test_interface_datanetwork(interface_id=iface.id,
                                                          datanetwork_id=dn.id)

        for index in range(3):
            create_host_and_iface(index)

        # When host count is MAX_HOSTS_FOR_DETAILED_MSG or less, throws detailed message
        self.assertRaisesRegex(
            exception.LifecycleSemanticCheckException,
            r"^Interfaces cannot have multiple associated data networks: data0 in compute-0 "
            r"\(dn0, dn1, dn2\), data1 in compute-1 \(dn0, dn1, dn2\), "
            r"data2 in compute-2 \(dn0, dn1, dn2\)$",
            self.lifecycle._semantic_check_datanetwork_config,
            self.dbapi
        )

        for index in range(3, 6):
            create_host_and_iface(index)

        # When host count is greater than MAX_HOSTS_FOR_DETAILED_MSG, throws generic message
        self.assertRaisesRegex(
            exception.LifecycleSemanticCheckException,
            r"^There are 6 hosts in which multiple data networks are associated with the same "
            r"interface$",
            self.lifecycle._semantic_check_datanetwork_config,
            self.dbapi
        )

    def test_semantic_check_datanet_config_fail_hosts_with_no_datanets(self):
        """
        Simulates configurations where openstack-enabled worker nodes have no data networks
        associated with interfaces, to assert that the semantic check fails with the proper
        messages.
        """

        def create_host(index):
            host = dbutils.create_test_ihost(
                uuid=None,
                forisystemid=self.system.id,
                hostname=f"compute-{index}",
                personality=constants.WORKER,
                subfunctions=constants.WORKER,
                invprovision=constants.PROVISIONED,
                mgmt_mac=f"1E:AA:03:4F:C0:{index:02x}"
            )

            self.dbapi.label_create(host.uuid, {"host_id": host.id,
                                                "label_key": "openstack-compute-node",
                                                "label_value": "enabled"})

        for index in range(3):
            create_host(index)

        # When host count is MAX_HOSTS_FOR_DETAILED_MSG or less, throws detailed message
        self.assertRaisesRegex(
            exception.LifecycleSemanticCheckException,
            r"^The following hosts have no data networks associated with interfaces: compute-0, "
            r"compute-1, compute-2$",
            self.lifecycle._semantic_check_datanetwork_config,
            self.dbapi
        )

        for index in range(3, 6):
            create_host(index)

        # When host count is greater than MAX_HOSTS_FOR_DETAILED_MSG, throws generic message
        self.assertRaisesRegex(
            exception.LifecycleSemanticCheckException,
            r"^There are 6 hosts in which no data network is associated with an interface$",
            self.lifecycle._semantic_check_datanetwork_config,
            self.dbapi
        )

    def test_semantic_check_datanet_config_pass(self):
        """
        Simulates a valid configuration for data networks to validate that the semantic check
        passes and no exception is thrown.
        """

        datanets = []
        for dn_id in range(2):
            datanet = dbutils.create_test_datanetwork(
                name=f"dn{dn_id}",
                network_type=constants.DATANETWORK_TYPE_VLAN,
                mtu=1500)
            datanets.append(datanet)

        for index in range(2):
            host = dbutils.create_test_ihost(
                uuid=None,
                forisystemid=self.system.id,
                hostname=f"compute-{index}",
                personality=constants.WORKER,
                subfunctions=constants.WORKER,
                invprovision=constants.PROVISIONED,
                mgmt_mac=f"1E:AA:03:4F:C0:{index:02x}"
            )

            self.dbapi.label_create(host.uuid, {"host_id": host.id,
                                                "label_key": "openstack-compute-node",
                                                "label_value": "enabled"})

            if_id = 0
            for datanet in datanets:
                iface = dbutils.create_test_interface(
                    ifname=f"data-{index}-{if_id}",
                    ifclass=constants.INTERFACE_CLASS_DATA,
                    forihostid=host.id,
                    ihost_uuid=host.uuid)
                dbutils.create_test_interface_datanetwork(
                    interface_id=iface.id, datanetwork_id=datanet.id)
                if_id += 1

        compute_2 = dbutils.create_test_ihost(
            uuid=None,
            forisystemid=self.system.id,
            hostname="compute-2",
            personality=constants.WORKER,
            subfunctions=constants.WORKER,
            invprovision=constants.UNPROVISIONED,
            mgmt_mac="1E:AA:03:4F:C0:02"
        )

        self.dbapi.label_create(host.uuid, {"host_id": compute_2.id,
                                            "label_key": "openstack-compute-node",
                                            "label_value": "enabled"})

        # compute-2 does not have datanets associated to interfaces, but it is not provisioned,
        # so the config is still valid.

        compute_3 = dbutils.create_test_ihost(
            uuid=None,
            forisystemid=self.system.id,
            hostname="compute-3",
            personality=constants.WORKER,
            subfunctions=constants.WORKER,
            invprovision=constants.PROVISIONED,
            mgmt_mac="1E:AA:03:4F:C0:03"
        )

        data_3_0 = dbutils.create_test_interface(
            ifname="data-3-0",
            ifclass=constants.INTERFACE_CLASS_DATA,
            forihostid=compute_3.id,
            ihost_uuid=compute_3.uuid)

        for datanet in datanets:
            dbutils.create_test_interface_datanetwork(
                interface_id=data_3_0.id, datanetwork_id=datanet.id)

        # compute-3 has two datanets associated to the same interface but it is not
        # openstack-enabled, so the config is still valid.

        self.lifecycle._semantic_check_datanetwork_config(self.dbapi)

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils')
    def test__semantic_check_dc_system_type_rejects_central(self, mock_app_utils):
        """Verify that application apply is rejected on Central Cloud (SystemController)."""
        app = mock.Mock()

        # Simulate Central Cloud
        mock_app_utils.is_central_cloud.return_value = True

        exc = self.assertRaises(
            exception.LifecycleSemanticCheckException,
            self.lifecycle._semantic_check_dc_system_type,
            app
        )
        self.assertIn("cannot be applied on Central Controller", str(exc))
        mock_app_utils.is_central_cloud.assert_called()

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.app_utils')
    def test__semantic_check_dc_system_type_allows_subcloud(self, mock_app_utils):
        """Verify that application apply is allowed on Subcloud (not SystemController)."""
        app = mock.Mock()

        # Simulate Subcloud
        mock_app_utils.is_central_cloud.return_value = False
        self.lifecycle._semantic_check_dc_system_type(app)
        mock_app_utils.is_central_cloud.assert_called()

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.is_dex_enabled', return_value=True)
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.get_endpoint_domain')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.oidc_parameters_exist')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.check_dex_healthy')
    def test_semantic_check_oidc_config_get_endpoint_domain_fail(
        self, mock_check_dex_healthy, mock_oidc_parameters_exist, mock_get_endpoint_domain,
        mock_is_dex_enabled
    ):
        """Ensure OIDC check fails when Endpoint Domain, should not verify
        parameters and Dex healthy"""
        mock_get_endpoint_domain.return_value = False
        fake_db = mock.MagicMock()

        with self.assertRaisesRegex(
            exception.LifecycleSemanticCheckException,
            "Missing the endpoint_domain configuration for OpenStack,"
            " mandatory for DEX integration."
        ):
            self.lifecycle._semantic_check_oidc_config(fake_db)

        mock_is_dex_enabled.assert_called_once()
        mock_get_endpoint_domain.assert_called_once_with(fake_db)
        mock_oidc_parameters_exist.assert_not_called()
        mock_check_dex_healthy.assert_not_called()

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.is_dex_enabled', return_value=True)
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.get_endpoint_domain')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.oidc_parameters_exist')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.check_dex_healthy')
    def test_semantic_check_oidc_config_parameters_missing(
        self, mock_check_dex_healthy, mock_oidc_parameters_exist, mock_get_endpoint_domain,
        mock_is_dex_enabled
    ):
        """Ensure OIDC check fails when mandatory parameters are missing."""
        mock_get_endpoint_domain.return_value = True
        mock_oidc_parameters_exist.return_value = False

        with self.assertRaisesRegex(
            exception.LifecycleSemanticCheckException, "Missing OIDC parameters"
        ):
            self.lifecycle._semantic_check_oidc_config(mock.MagicMock())

        mock_is_dex_enabled.assert_called_once()
        mock_get_endpoint_domain.assert_called_once()
        mock_oidc_parameters_exist.assert_called_once()
        mock_check_dex_healthy.assert_not_called()

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.is_dex_enabled', return_value=True)
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.get_endpoint_domain')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.oidc_parameters_exist')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.check_dex_healthy')
    def test_semantic_check_oidc_config_dex_health_fail(
        self, mock_check_dex_healthy, mock_oidc_parameters_exist, mock_get_endpoint_domain,
        mock_is_dex_enabled
    ):
        """Ensure OIDC check fails when Dex health check reports unhealthy."""
        mock_get_endpoint_domain.return_value = True
        mock_oidc_parameters_exist.return_value = True
        mock_check_dex_healthy.return_value = False
        fake_db = mock.MagicMock()

        with self.assertRaisesRegex(
            exception.LifecycleSemanticCheckException, "Dex health check failed"
        ):
            self.lifecycle._semantic_check_oidc_config(fake_db)

        mock_is_dex_enabled.assert_called_once()
        mock_get_endpoint_domain.assert_called_once()
        mock_oidc_parameters_exist.assert_called_once_with(fake_db)
        mock_check_dex_healthy.assert_called_once_with(fake_db, True)

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.is_dex_enabled', return_value=True)
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.get_endpoint_domain')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.oidc_parameters_exist')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.check_dex_healthy')
    def test_semantic_check_oidc_config_success(
        self, mock_check_dex_healthy, mock_oidc_parameters_exist, mock_get_endpoint_domain,
        mock_is_dex_enabled
    ):
        """Verify OIDC semantic check passes when parameters, Dex and Endpoint Domain are OK."""
        mock_get_endpoint_domain.return_value = True
        mock_oidc_parameters_exist.return_value = True
        mock_check_dex_healthy.return_value = True
        fake_db = mock.MagicMock()

        self.lifecycle._semantic_check_oidc_config(fake_db)

        mock_is_dex_enabled.assert_called_once()
        mock_get_endpoint_domain.assert_called_once_with(fake_db)
        mock_oidc_parameters_exist.assert_called_once_with(fake_db)
        mock_check_dex_healthy.assert_called_once_with(fake_db, True)

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.check_if_namespace_exists')
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.check_if_pvc_exists_in_a_namespace')
    def test_semantic_check_backend_storageclass_no_namespace(
        self,
        mock_check_if_pvc_exists,
        mock_check_if_namespace_exists,
    ):
        """Test if _check_storageclass_immutability returns when there is no namespace"""
        mock_check_if_namespace_exists.return_value = False

        self.lifecycle._check_storageclass_immutability()

        mock_check_if_pvc_exists.assert_not_called()

    @mock.patch("k8sapp_openstack.lifecycle.lifecycle_openstack.LOG")
    @mock.patch("k8sapp_openstack.lifecycle.lifecycle_openstack.check_if_pvc_exists_in_a_namespace")
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.check_if_namespace_exists')
    def test_semantic_check_backend_storageclass_no_pvc(
        self,
        mock_check_if_namespace_exists,
        mock_check_if_pvc_exists_in_a_namespace,
        mock_log,
    ):
        """Test if _check_storageclass_immutability returns when there is no pvc in the namespace"""
        mock_check_if_namespace_exists.return_value = True
        mock_check_if_pvc_exists_in_a_namespace.return_value = False

        self.assertIsNone(self.lifecycle._check_storageclass_immutability())
        msg = mock_log.info.call_args[0][0]
        mock_log.info.assert_called_once()
        self.assertIn("no PVCs", msg)

    @mock.patch("k8sapp_openstack.lifecycle.lifecycle_openstack.get_pvc_storageclass")
    @mock.patch(
        "k8sapp_openstack.lifecycle.lifecycle_openstack."
        "get_pvc_storageclass_immutability_requirements"
    )
    @mock.patch(
        "k8sapp_openstack.lifecycle.lifecycle_openstack."
        "check_if_pvc_exists_in_a_namespace", return_value=True
    )
    @mock.patch(
        "k8sapp_openstack.lifecycle.lifecycle_openstack.check_if_namespace_exists",
        return_value=True,
    )
    def test_storageclass_immutability_checks_managed_pvcs(
        self,
        mock_check_if_namespace_exists,
        mock_check_if_pvc_exists_in_a_namespace,
        mock_get_requirements,
        mock_get_pvc_storageclass,
    ):
        """Every configured PVC is compared with its desired StorageClass."""
        requirements = [
            {
                'chart': 'mariadb',
                'pvc_name': app_constants.MARIADB_PVC_NAME,
                'storage_class': 'general',
            },
            {
                'chart': 'rabbitmq',
                'pvc_name': app_constants.RABBITMQ_PVC_NAME,
                'storage_class': 'general',
            },
            {
                'chart': 'glance (PVC image store)',
                'pvc_name': app_constants.GLANCE_PVC_NAME,
                'storage_class': 'dell-nfs',
            },
            {
                'chart': 'nova (ephemeral PVC)',
                'pvc_name': app_constants.DEFAULT_NOVA_PVC_NAME,
                'storage_class': 'dell-nfs',
            },
            {
                'chart': 'cinder (backup)',
                'pvc_name': app_constants.CINDER_BACKUP_PVC_NAME,
                'storage_class': None,
            },
        ]
        mock_get_requirements.return_value = requirements
        mock_get_pvc_storageclass.side_effect = [
            'general', 'general', 'dell-nfs', 'dell-nfs', '',
        ]

        self.assertIsNone(self.lifecycle._check_storageclass_immutability())
        self.assertEqual(
            [mock.call(req['pvc_name']) for req in requirements],
            mock_get_pvc_storageclass.call_args_list,
        )

    @mock.patch("k8sapp_openstack.lifecycle.lifecycle_openstack.get_pvc_storageclass")
    @mock.patch(
        "k8sapp_openstack.lifecycle.lifecycle_openstack."
        "get_pvc_storageclass_immutability_requirements"
    )
    @mock.patch(
        "k8sapp_openstack.lifecycle.lifecycle_openstack."
        "check_if_pvc_exists_in_a_namespace", return_value=True
    )
    @mock.patch(
        "k8sapp_openstack.lifecycle.lifecycle_openstack.check_if_namespace_exists",
        return_value=True,
    )
    def test_storageclass_immutability_rejects_managed_pvc_changes(
        self,
        mock_check_if_namespace_exists,
        mock_check_if_pvc_exists_in_a_namespace,
        mock_get_requirements,
        mock_get_pvc_storageclass,
    ):
        """StorageClass changes are rejected for every managed PVC."""
        consumers = [
            ('mariadb', app_constants.MARIADB_PVC_NAME),
            ('rabbitmq', app_constants.RABBITMQ_PVC_NAME),
            ('glance (PVC image store)', app_constants.GLANCE_PVC_NAME),
            ('nova (ephemeral PVC)', app_constants.DEFAULT_NOVA_PVC_NAME),
            ('cinder (backup)', app_constants.CINDER_BACKUP_PVC_NAME),
        ]

        for chart, pvc_name in consumers:
            with self.subTest(chart=chart):
                mock_get_requirements.return_value = [{
                    'chart': chart,
                    'pvc_name': pvc_name,
                    'storage_class': 'dell-nfs',
                }]
                mock_get_pvc_storageclass.return_value = 'dell-iscsi'

                try:
                    self.lifecycle._check_storageclass_immutability()
                    self.fail("Expected LifecycleSemanticCheckException")
                except exception.LifecycleSemanticCheckException as error:
                    message = str(error)
                self.assertIn(chart, message)
                self.assertIn(pvc_name, message)
                self.assertIn('dell-iscsi', message)
                self.assertIn('dell-nfs', message)

    @mock.patch(
        "k8sapp_openstack.lifecycle.lifecycle_openstack.get_pvc_storageclass",
        return_value='dell-iscsi',
    )
    @mock.patch(
        "k8sapp_openstack.lifecycle.lifecycle_openstack."
        "get_pvc_storageclass_immutability_requirements",
        return_value=[{
            'chart': 'cinder (backup)',
            'pvc_name': app_constants.CINDER_BACKUP_PVC_NAME,
            'storage_class': None,
        }],
    )
    @mock.patch(
        "k8sapp_openstack.lifecycle.lifecycle_openstack."
        "check_if_pvc_exists_in_a_namespace", return_value=True
    )
    @mock.patch(
        "k8sapp_openstack.lifecycle.lifecycle_openstack.check_if_namespace_exists",
        return_value=True,
    )
    def test_storageclass_immutability_rejects_pvc_to_non_pvc_transition(
        self,
        mock_check_if_namespace_exists,
        mock_check_if_pvc_exists_in_a_namespace,
        mock_get_requirements,
        mock_get_pvc_storageclass,
    ):
        """An existing Posix backup PVC cannot be dropped in-place."""
        try:
            self.lifecycle._check_storageclass_immutability()
            self.fail("Expected LifecycleSemanticCheckException")
        except exception.LifecycleSemanticCheckException as error:
            self.assertIn('cinder (backup)', str(error))
            self.assertIn('no PVC', str(error))

    @mock.patch("k8sapp_openstack.lifecycle.lifecycle_openstack.get_pvc_storageclass_requirements")
    def test_check_storageclass_resolution_pass(
        self,
        mock_get_requirements,
    ):
        """Resolution check passes when every requirement resolves a StorageClass."""
        mock_get_requirements.return_value = [
            {'chart': 'mariadb', 'priority_list': ['ceph'], 'storage_class': 'general'},
            {'chart': 'rabbitmq', 'priority_list': ['ceph'], 'storage_class': 'general'},
        ]
        self.assertIsNone(self.lifecycle._check_storageclass_resolution())

    @mock.patch("k8sapp_openstack.lifecycle.lifecycle_openstack.get_pvc_storageclass_requirements")
    def test_check_storageclass_resolution_mariadb_unresolved_raises(
        self,
        mock_get_requirements,
    ):
        """Resolution check blocks apply and names the chart + priority list."""
        mock_get_requirements.return_value = [
            {
                'chart': 'mariadb',
                'priority_list': ['unknown-backend'],
                'storage_class': None,
            },
        ]
        try:
            self.lifecycle._check_storageclass_resolution()
            self.fail("Expected LifecycleSemanticCheckException")
        except exception.LifecycleSemanticCheckException as e:
            msg = str(e).lower()
            self.assertIn("mariadb", msg)
            self.assertIn("unknown-backend", msg)

    @mock.patch("k8sapp_openstack.lifecycle.lifecycle_openstack.get_pvc_storageclass_requirements")
    def test_check_storageclass_resolution_glance_pvc_unresolved_raises(
        self,
        mock_get_requirements,
    ):
        """Glance PVC-mode with an unresolvable priority list blocks apply."""
        mock_get_requirements.return_value = [
            {'chart': 'mariadb', 'priority_list': ['ceph'], 'storage_class': 'general'},
            {'chart': 'rabbitmq', 'priority_list': ['ceph'], 'storage_class': 'general'},
            {
                'chart': 'glance (PVC image store)',
                'priority_list': ['dell-nfs'],
                'storage_class': None,
            },
        ]
        try:
            self.lifecycle._check_storageclass_resolution()
            self.fail("Expected LifecycleSemanticCheckException")
        except exception.LifecycleSemanticCheckException as e:
            self.assertIn("glance", str(e).lower())

    @mock.patch("k8sapp_openstack.lifecycle.lifecycle_openstack.get_pvc_storageclass_requirements")
    def test_check_storageclass_resolution_cinder_backup_unresolved_raises(
        self,
        mock_get_requirements,
    ):
        """Cinder backup requiring a PVC with no resolution blocks apply."""
        mock_get_requirements.return_value = [
            {'chart': 'mariadb', 'priority_list': ['ceph'], 'storage_class': 'general'},
            {'chart': 'rabbitmq', 'priority_list': ['ceph'], 'storage_class': 'general'},
            {
                'chart': 'cinder (backup)',
                'priority_list': ['dell-iscsi'],
                'storage_class': None,
            },
        ]
        try:
            self.lifecycle._check_storageclass_resolution()
            self.fail("Expected LifecycleSemanticCheckException")
        except exception.LifecycleSemanticCheckException as e:
            self.assertIn("cinder", str(e).lower())

    @mock.patch(
        "k8sapp_openstack.lifecycle.lifecycle_openstack.OpenstackAppLifecycleOperator."
        "_check_storageclass_immutability"
    )
    @mock.patch(
        "k8sapp_openstack.lifecycle.lifecycle_openstack.OpenstackAppLifecycleOperator."
        "_check_storageclass_resolution"
    )
    def test_semantic_check_backend_storageclass_orchestrates_both(
        self,
        mock_resolution,
        mock_immutability,
    ):
        """The orchestrator runs resolution first, then immutability."""
        self.lifecycle._semantic_check_backend_storageclass()
        mock_resolution.assert_called_once()
        mock_immutability.assert_called_once()

    @mock.patch('k8sapp_openstack.helpers.ldap.add_group', return_value=True)
    @mock.patch('k8sapp_openstack.helpers.ldap.check_group', return_value=False)
    @mock.patch('k8sapp_openstack.utils.is_central_cloud', return_value=True)
    def test_post_upload_creates_ldap_group_on_central_cloud(
        self,
        mock_is_central_cloud,
        mock_check_group,
        mock_add_group
    ):
        """Test that LDAP group is created on central cloud during post upload."""
        app = mock.Mock()
        self.lifecycle._post_upload_ldap_actions(app)
        mock_is_central_cloud.assert_called_once()
        mock_check_group.assert_called_once_with(
            app_constants.CLIENTS_WORKING_DIR_GROUP
        )
        mock_add_group.assert_called_once_with(
            app_constants.CLIENTS_WORKING_DIR_GROUP
        )

    @mock.patch('k8sapp_openstack.helpers.ldap.add_group')
    @mock.patch('k8sapp_openstack.helpers.ldap.check_group')
    @mock.patch('k8sapp_openstack.utils.is_central_cloud', return_value=False)
    def test_post_upload_skips_on_non_central_cloud(
        self,
        mock_is_central_cloud,
        mock_check_group,
        mock_add_group
    ):
        """Test that LDAP actions are skipped on non-central cloud."""
        app = mock.Mock()
        self.lifecycle._post_upload_ldap_actions(app)
        mock_is_central_cloud.assert_called_once()
        mock_check_group.assert_not_called()
        mock_add_group.assert_not_called()

    @mock.patch('k8sapp_openstack.helpers.ldap.add_group')
    @mock.patch('k8sapp_openstack.helpers.ldap.check_group', return_value=True)
    @mock.patch('k8sapp_openstack.utils.is_central_cloud', return_value=True)
    def test_post_upload_skips_if_group_exists(
        self,
        mock_is_central_cloud,
        mock_check_group,
        mock_add_group
    ):
        """Test that LDAP group creation is skipped if group already exists."""
        app = mock.Mock()
        self.lifecycle._post_upload_ldap_actions(app)
        mock_check_group.assert_called_once_with(
            app_constants.CLIENTS_WORKING_DIR_GROUP
        )
        mock_add_group.assert_not_called()

    @mock.patch('k8sapp_openstack.helpers.ldap.add_group', return_value=False)
    @mock.patch('k8sapp_openstack.helpers.ldap.check_group', return_value=False)
    @mock.patch('k8sapp_openstack.utils.is_central_cloud', return_value=True)
    def test_post_upload_logs_error_on_failure(
        self,
        mock_is_central_cloud,
        mock_check_group,
        mock_add_group
    ):
        """Test that LDAP group creation failure logs error but does not raise."""
        app = mock.Mock()
        self.lifecycle._post_upload_ldap_actions(app)
        mock_add_group.assert_called_once_with(
            app_constants.CLIENTS_WORKING_DIR_GROUP
        )


class OpenstackAppLifecycleEsbSemanticCheckTest(dbbase.BaseHostTestCase):
    """Unit tests for the ESB pre-apply semantic checks"""

    def setUp(self):
        super(OpenstackAppLifecycleEsbSemanticCheckTest, self).setUp()
        self.lifecycle = lifecycle_openstack.OpenstackAppLifecycleOperator()

    # ------------------------------------------------------------------
    # _validate_esb_entry (required-field validation for a single entry)
    # ------------------------------------------------------------------
    def test_validate_esb_entry_valid_iscsi_none(self):
        """A valid iSCSI entry with k8s_storage_class 'none' produces no error."""
        entry = {"name": "dell-iscsi", "protocol": "iscsi",
                 "k8s_storage_class": "none", "volume_backend": {}}
        self.assertEqual(
            self.lifecycle._validate_esb_entry("dell-iscsi", entry), [])

    def test_validate_esb_entry_valid_local(self):
        """protocol 'local' is accepted (experimental/internal)."""
        entry = {"name": "cns", "protocol": "local", "k8s_storage_class": "none"}
        self.assertEqual(self.lifecycle._validate_esb_entry("cns", entry), [])

    def test_validate_esb_entry_missing_protocol(self):
        """Missing protocol is reported with the backend name and field."""
        entry = {"name": "dell-iscsi", "k8s_storage_class": "none"}
        errors = self.lifecycle._validate_esb_entry("dell-iscsi", entry)
        self.assertEqual(len(errors), 1)
        self.assertIn("dell-iscsi", errors[0])
        self.assertIn("protocol", errors[0])

    def test_validate_esb_entry_invalid_protocol_fc(self):
        """An invalid protocol value (fc) is reported with the invalid value."""
        entry = {"name": "dell-fc", "protocol": "fc",
                 "k8s_storage_class": "none"}
        errors = self.lifecycle._validate_esb_entry("dell-fc", entry)
        self.assertEqual(len(errors), 1)
        self.assertIn("dell-fc", errors[0])
        self.assertIn("fc", errors[0])

    def test_validate_esb_entry_rbd_rejected(self):
        """protocol 'rbd' is rejected as internal-only."""
        entry = {"name": "myrbd", "protocol": "rbd",
                 "k8s_storage_class": "none"}
        errors = self.lifecycle._validate_esb_entry("myrbd", entry)
        self.assertEqual(len(errors), 1)
        self.assertIn("rbd", errors[0])
        self.assertIn("internal-only", errors[0])

    def test_validate_esb_entry_missing_k8s_storage_class_not_required(self):
        """Missing k8s_storage_class is NOT an entry error (only protocol is
        required). Necessity is enforced by the resolution/backup checks."""
        entry = {"name": "dell-iscsi", "protocol": "iscsi"}
        self.assertEqual(
            self.lifecycle._validate_esb_entry("dell-iscsi", entry), [])

    def test_validate_esb_entry_volume_backend_not_validated(self):
        """volume_backend contents are not validated (opaque pass-through)."""
        entry = {"name": "dell-iscsi", "protocol": "iscsi",
                 "k8s_storage_class": "dell-sc", "volume_backend": {}}
        self.assertEqual(
            self.lifecycle._validate_esb_entry("dell-iscsi", entry), [])

    # ------------------------------------------------------------------
    # _validate_esb_backend_configs (enabled non-strict entries)
    # ------------------------------------------------------------------
    @mock.patch('k8sapp_openstack.utils.get_backends_conf')
    @mock.patch('k8sapp_openstack.utils.get_enabled_storage_backends_from_override')
    def test_validate_esb_backend_configs_strict_ignored(
        self, mock_enabled, mock_backends_conf
    ):
        """Strict names are skipped; a matching backends_conf entry is ignored."""
        mock_enabled.return_value = [app_constants.CEPH_BACKEND_NAME,
                                     "dell-iscsi"]
        mock_backends_conf.return_value = {
            # A backends_conf entry matching a strict name is silently ignored.
            app_constants.CEPH_BACKEND_NAME: {"name": "ceph",
                                              "protocol": "rbd"},
            "dell-iscsi": {"name": "dell-iscsi", "protocol": "iscsi",
                           "k8s_storage_class": "none"},
        }
        available, errors = self.lifecycle._validate_esb_backend_configs()
        self.assertTrue(available)
        self.assertEqual(errors, [])

    @mock.patch('k8sapp_openstack.utils.get_backends_conf', return_value={})
    @mock.patch('k8sapp_openstack.utils.get_enabled_storage_backends_from_override')
    def test_validate_esb_backend_configs_orphan_name(
        self, mock_enabled, mock_backends_conf
    ):
        """An enabled ESB name with no backends_conf entry is an error."""
        mock_enabled.return_value = ["dell-iscsi"]
        available, errors = self.lifecycle._validate_esb_backend_configs()
        self.assertFalse(available)
        self.assertEqual(len(errors), 1)
        self.assertIn("dell-iscsi", errors[0])
        self.assertIn("no matching", errors[0])

    @mock.patch('k8sapp_openstack.utils.get_backends_conf')
    @mock.patch('k8sapp_openstack.utils.get_enabled_storage_backends_from_override')
    def test_validate_esb_backend_configs_only_strict_conf_ignored(
        self, mock_enabled, mock_backends_conf
    ):
        """Only strict backends enabled: no ESB availability, no errors."""
        mock_enabled.return_value = [app_constants.CEPH_BACKEND_NAME]
        mock_backends_conf.return_value = {
            app_constants.CEPH_BACKEND_NAME: {"name": "ceph",
                                              "protocol": "rbd"},
        }
        available, errors = self.lifecycle._validate_esb_backend_configs()
        self.assertFalse(available)
        self.assertEqual(errors, [])

    # ------------------------------------------------------------------
    # _semantic_check_storage_backend_available (ESB-only + hybrid)
    # ------------------------------------------------------------------
    @mock.patch('k8sapp_openstack.utils.get_backends_conf')
    @mock.patch('k8sapp_openstack.utils.get_enabled_storage_backends_from_override')
    def test_storage_backend_available_esb_only_valid_proceeds(
        self, mock_enabled, mock_backends_conf
    ):
        """A valid ESB backend satisfies availability when no strict backend."""
        mock_enabled.return_value = ["dell-iscsi"]
        mock_backends_conf.return_value = {
            "dell-iscsi": {"name": "dell-iscsi", "protocol": "iscsi",
                           "k8s_storage_class": "none"},
        }
        # strict_available=False, but a valid ESB entry is present -> no raise.
        self.lifecycle._semantic_check_storage_backend_available(False, "")

    @mock.patch('k8sapp_openstack.utils.get_backends_conf')
    @mock.patch('k8sapp_openstack.utils.get_enabled_storage_backends_from_override')
    def test_storage_backend_available_esb_only_invalid_blocked(
        self, mock_enabled, mock_backends_conf
    ):
        """An invalid ESB backend with no strict backend blocks apply."""
        mock_enabled.return_value = ["dell-iscsi"]
        mock_backends_conf.return_value = {
            "dell-iscsi": {"name": "dell-iscsi",
                           "k8s_storage_class": "none"},  # missing protocol
        }
        try:
            self.lifecycle._semantic_check_storage_backend_available(False, "")
        except exception.LifecycleSemanticCheckException as e:
            self.assertIn("protocol", str(e))
            self.assertIn("dell-iscsi", str(e))
        else:
            self.fail("LifecycleSemanticCheckException was not raised")

    @mock.patch('k8sapp_openstack.utils.get_backends_conf')
    @mock.patch('k8sapp_openstack.utils.get_enabled_storage_backends_from_override')
    def test_storage_backend_available_invalid_esb_logged_when_strict_available(
        self, mock_enabled, mock_backends_conf
    ):
        """Invalid ESB entries are logged (not blocking) when strict is up."""
        mock_enabled.return_value = ["dell-iscsi"]
        mock_backends_conf.return_value = {
            "dell-iscsi": {"name": "dell-iscsi",
                           "k8s_storage_class": "none"},  # missing protocol
        }
        # strict_available=True -> invalid ESB entry logged, no raise.
        self.lifecycle._semantic_check_storage_backend_available(True, "")

    # ------------------------------------------------------------------
    # _semantic_check_secretref
    # ------------------------------------------------------------------
    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.kubernetes.KubeOperator')
    @mock.patch('k8sapp_openstack.utils.get_backends_conf')
    @mock.patch('k8sapp_openstack.utils.get_enabled_storage_backends_from_override')
    def test_secretref_valid(self, mock_enabled, mock_backends_conf, mock_kube):
        """A secretRef whose Secret exists with all declared keys passes."""
        mock_enabled.return_value = ["dell-iscsi"]
        mock_backends_conf.return_value = {
            "dell-iscsi": {"name": "dell-iscsi", "protocol": "iscsi",
                           "k8s_storage_class": "none",
                           "secretRef": {"name": "esb-creds",
                                         "keys": {"san_login": "username",
                                                  "san_password": "password"}}},
        }
        secret = mock.Mock()
        secret.data = {"username": "YWRtaW4=", "password": "czNjcmV0"}
        mock_kube.return_value.kube_get_secret.return_value = secret
        # Should not raise.
        self.lifecycle._semantic_check_secretref()

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.kubernetes.KubeOperator')
    @mock.patch('k8sapp_openstack.utils.get_backends_conf')
    @mock.patch('k8sapp_openstack.utils.get_enabled_storage_backends_from_override')
    def test_secretref_no_secretref_skipped(
        self, mock_enabled, mock_backends_conf, mock_kube
    ):
        """A backend without secretRef requires no Secret lookup."""
        mock_enabled.return_value = ["dell-iscsi"]
        mock_backends_conf.return_value = {
            "dell-iscsi": {"name": "dell-iscsi", "protocol": "iscsi",
                           "k8s_storage_class": "none"},
        }
        self.lifecycle._semantic_check_secretref()
        mock_kube.return_value.kube_get_secret.assert_not_called()

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.kubernetes.KubeOperator')
    @mock.patch('k8sapp_openstack.utils.get_backends_conf')
    @mock.patch('k8sapp_openstack.utils.get_enabled_storage_backends_from_override')
    def test_secretref_missing_secret_blocked(
        self, mock_enabled, mock_backends_conf, mock_kube
    ):
        """A secretRef to a non-existent Secret blocks (ESB-only)."""
        mock_enabled.return_value = ["dell-iscsi"]
        mock_backends_conf.return_value = {
            "dell-iscsi": {"name": "dell-iscsi", "protocol": "iscsi",
                           "k8s_storage_class": "none",
                           "secretRef": {"name": "does-not-exist",
                                         "keys": {"san_login": "username"}}},
        }
        mock_kube.return_value.kube_get_secret.return_value = None
        try:
            self.lifecycle._semantic_check_secretref()
        except exception.LifecycleSemanticCheckException as e:
            self.assertIn("does-not-exist", str(e))
            self.assertIn("not found", str(e))
        else:
            self.fail("LifecycleSemanticCheckException was not raised")

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.kubernetes.KubeOperator')
    @mock.patch('k8sapp_openstack.utils.get_backends_conf')
    @mock.patch('k8sapp_openstack.utils.get_enabled_storage_backends_from_override')
    def test_secretref_missing_key_blocked(
        self, mock_enabled, mock_backends_conf, mock_kube
    ):
        """A secretRef whose Secret lacks a declared key blocks (ESB-only)."""
        mock_enabled.return_value = ["dell-iscsi"]
        mock_backends_conf.return_value = {
            "dell-iscsi": {"name": "dell-iscsi", "protocol": "iscsi",
                           "k8s_storage_class": "none",
                           "secretRef": {"name": "esb-creds",
                                         "keys": {"san_login": "username",
                                                  "san_password": "password"}}},
        }
        secret = mock.Mock()
        secret.data = {"username": "YWRtaW4="}  # missing 'password'
        mock_kube.return_value.kube_get_secret.return_value = secret
        try:
            self.lifecycle._semantic_check_secretref()
        except exception.LifecycleSemanticCheckException as e:
            self.assertIn("password", str(e))
        else:
            self.fail("LifecycleSemanticCheckException was not raised")

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.kubernetes.KubeOperator')
    @mock.patch('k8sapp_openstack.utils.get_backends_conf')
    @mock.patch('k8sapp_openstack.utils.get_enabled_storage_backends_from_override')
    def test_secretref_empty_secret_reports_missing_keys(
        self, mock_enabled, mock_backends_conf, mock_kube
    ):
        """An existing but empty Secret (data is None) reports the missing
        keys instead of misreporting the Secret as 'not found'."""
        mock_enabled.return_value = ["dell-iscsi"]
        mock_backends_conf.return_value = {
            "dell-iscsi": {"name": "dell-iscsi", "protocol": "iscsi",
                           "k8s_storage_class": "none",
                           "secretRef": {"name": "my-secret",
                                         "keys": {"san_login": "username",
                                                  "san_password": "password"}}},
        }
        secret = mock.Mock()
        secret.data = None  # Secret exists but has no data.
        mock_kube.return_value.kube_get_secret.return_value = secret
        try:
            self.lifecycle._semantic_check_secretref()
        except exception.LifecycleSemanticCheckException as e:
            msg = str(e)
            self.assertNotIn("not found", msg)
            self.assertIn("missing required key(s)", msg)
            self.assertIn("password", msg)
            self.assertIn("username", msg)
        else:
            self.fail("LifecycleSemanticCheckException was not raised")

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.kubernetes.KubeOperator')
    @mock.patch('k8sapp_openstack.utils.get_backends_conf')
    @mock.patch('k8sapp_openstack.utils.get_enabled_storage_backends_from_override')
    def test_secretref_custom_namespace(
        self, mock_enabled, mock_backends_conf, mock_kube
    ):
        """A custom secretRef.namespace is honored on the Secret lookup."""
        mock_enabled.return_value = ["dell-iscsi"]
        mock_backends_conf.return_value = {
            "dell-iscsi": {"name": "dell-iscsi", "protocol": "iscsi",
                           "k8s_storage_class": "none",
                           "secretRef": {"name": "esb-creds",
                                         "namespace": "custom-ns",
                                         "keys": {"san_login": "username"}}},
        }
        secret = mock.Mock()
        secret.data = {"username": "YWRtaW4="}
        mock_kube.return_value.kube_get_secret.return_value = secret
        self.lifecycle._semantic_check_secretref()
        mock_kube.return_value.kube_get_secret.assert_called_once_with(
            "esb-creds", "custom-ns")

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.kubernetes.KubeOperator')
    @mock.patch('k8sapp_openstack.utils.get_backends_conf')
    @mock.patch('k8sapp_openstack.utils.get_enabled_storage_backends_from_override')
    def test_secretref_missing_name_blocked(
        self, mock_enabled, mock_backends_conf, mock_kube
    ):
        """A secretRef without a 'name' field blocks (ESB-only)."""
        mock_enabled.return_value = ["dell-iscsi"]
        mock_backends_conf.return_value = {
            "dell-iscsi": {"name": "dell-iscsi", "protocol": "iscsi",
                           "k8s_storage_class": "none",
                           "secretRef": {"keys": {"san_login": "username"}}},
        }
        try:
            self.lifecycle._semantic_check_secretref()
        except exception.LifecycleSemanticCheckException as e:
            self.assertIn("name", str(e))
        else:
            self.fail("LifecycleSemanticCheckException was not raised")

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.kubernetes.KubeOperator')
    @mock.patch('k8sapp_openstack.utils.get_backends_conf')
    @mock.patch('k8sapp_openstack.utils.get_enabled_storage_backends_from_override')
    def test_secretref_blocks_even_with_strict_available(
        self, mock_enabled, mock_backends_conf, mock_kube
    ):
        """secretRef failures always block, regardless of strict availability
        (the check no longer takes a strict flag)."""
        mock_enabled.return_value = ["dell-iscsi"]
        mock_backends_conf.return_value = {
            "dell-iscsi": {"name": "dell-iscsi", "protocol": "iscsi",
                           "k8s_storage_class": "none",
                           "secretRef": {"name": "does-not-exist",
                                         "keys": {"san_login": "username"}}},
        }
        mock_kube.return_value.kube_get_secret.return_value = None
        self.assertRaises(
            exception.LifecycleSemanticCheckException,
            self.lifecycle._semantic_check_secretref)

    # ------------------------------------------------------------------
    # _semantic_check_reserved_backend_names
    # ------------------------------------------------------------------
    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_reserved_backend_names_no_overrides_passes(self, mock_get):
        """Default empty backends_conf → no violation, no exception."""
        mock_get.return_value = []
        # Must not raise.
        self.lifecycle._semantic_check_reserved_backend_names()

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_reserved_backend_names_only_valid_esb_passes(self, mock_get):
        """A legitimate ESB entry (non-reserved name) is accepted."""
        mock_get.return_value = [
            {"name": "dell-powerstore-iscsi", "protocol": "iscsi",
             "k8s_storage_class": "none"},
        ]
        self.lifecycle._semantic_check_reserved_backend_names()

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_reserved_backend_names_netapp_nfs_rejected(self, mock_get):
        """A backends_conf entry named 'netapp-nfs' is rejected."""
        mock_get.return_value = [
            {"name": "netapp-nfs", "protocol": "nfs",
             "k8s_storage_class": "netapp-nas-backend",
             "volume_backend": {"volume_backend_name": "netapp-nfs"}},
        ]
        try:
            self.lifecycle._semantic_check_reserved_backend_names()
        except exception.LifecycleSemanticCheckException as e:
            msg = str(e)
            self.assertIn("netapp-nfs", msg)
            self.assertIn("reserved", msg.lower())
            self.assertIn("user-defined cinder backend", msg)
        else:
            self.fail("LifecycleSemanticCheckException was not raised")

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_reserved_backend_names_netapp_iscsi_rejected(self, mock_get):
        mock_get.return_value = [
            {"name": "netapp-iscsi", "protocol": "iscsi"},
        ]
        self.assertRaises(
            exception.LifecycleSemanticCheckException,
            self.lifecycle._semantic_check_reserved_backend_names)

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_reserved_backend_names_netapp_fc_rejected(self, mock_get):
        mock_get.return_value = [
            {"name": "netapp-fc", "protocol": "fcp"},
        ]
        self.assertRaises(
            exception.LifecycleSemanticCheckException,
            self.lifecycle._semantic_check_reserved_backend_names)

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_reserved_backend_names_case_insensitive_rejected(self, mock_get):
        """Case-insensitive matching: 'NETAPP-NFS' collides with 'netapp-nfs'
        and the operator's original spelling is quoted in the error."""
        mock_get.return_value = [
            {"name": "NETAPP-NFS", "protocol": "nfs"},
        ]
        try:
            self.lifecycle._semantic_check_reserved_backend_names()
        except exception.LifecycleSemanticCheckException as e:
            # Original (operator-supplied) spelling must appear verbatim.
            self.assertIn("'NETAPP-NFS'", str(e))
        else:
            self.fail("LifecycleSemanticCheckException was not raised")

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_reserved_backend_names_mixed_case_rejected(self, mock_get):
        """Mixed-case 'NetApp-Nfs' also collides with the reserved name."""
        mock_get.return_value = [
            {"name": "NetApp-Nfs", "protocol": "nfs"},
        ]
        try:
            self.lifecycle._semantic_check_reserved_backend_names()
        except exception.LifecycleSemanticCheckException as e:
            self.assertIn("'NetApp-Nfs'", str(e))
        else:
            self.fail("LifecycleSemanticCheckException was not raised")

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_reserved_backend_names_multiple_violations_reported(self, mock_get):
        """All distinct reserved-name violations appear in a single message."""
        mock_get.return_value = [
            {"name": "netapp-nfs", "protocol": "nfs"},
            {"name": "netapp-iscsi", "protocol": "iscsi"},
            {"name": "my-good-esb", "protocol": "iscsi"},
            {"name": "NETAPP-FC", "protocol": "fcp"},
        ]
        try:
            self.lifecycle._semantic_check_reserved_backend_names()
        except exception.LifecycleSemanticCheckException as e:
            msg = str(e)
            self.assertIn("'netapp-nfs'", msg)
            self.assertIn("'netapp-iscsi'", msg)
            self.assertIn("'NETAPP-FC'", msg)
            # Non-reserved entry must not appear in the report.
            self.assertNotIn("my-good-esb", msg)
            # Suggested reference list is sorted alphabetically.
            self.assertIn(
                "netapp-fc, netapp-iscsi, netapp-nfs", msg)
        else:
            self.fail("LifecycleSemanticCheckException was not raised")

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_reserved_backend_names_duplicate_case_variants_deduplicated(
            self, mock_get):
        """Repeated reserved names (same spelling) are reported once."""
        mock_get.return_value = [
            {"name": "netapp-nfs", "protocol": "nfs"},
            {"name": "netapp-nfs", "protocol": "nfs"},
        ]
        try:
            self.lifecycle._semantic_check_reserved_backend_names()
        except exception.LifecycleSemanticCheckException as e:
            # 'netapp-nfs' appears once as the offending name and once in the
            # suggested reference list — exactly two occurrences overall.
            self.assertEqual(str(e).count("netapp-nfs"), 2)
        else:
            self.fail("LifecycleSemanticCheckException was not raised")

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_reserved_backend_names_ceph_not_rejected(self, mock_get):
        """Ceph is a strict name but is NOT in the NetApp reserved set.

        The ticket limits the semantic check to NetApp names; a
        backends_conf entry named 'ceph' is left to the downstream
        availability check to handle (currently silently ignored by
        get_available_volume_backends())."""
        mock_get.return_value = [
            {"name": "ceph", "protocol": "rbd"},
        ]
        # Must not raise.
        self.lifecycle._semantic_check_reserved_backend_names()

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_reserved_backend_names_entry_without_name_is_skipped(
            self, mock_get):
        """Malformed entries without 'name' are skipped (handled elsewhere)."""
        mock_get.return_value = [
            {"protocol": "iscsi", "k8s_storage_class": "none"},
            {"name": "", "protocol": "nfs"},
            {"name": None, "protocol": "nfs"},
        ]
        # Must not raise — no reserved-name collisions.
        self.lifecycle._semantic_check_reserved_backend_names()

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_reserved_backend_names_non_dict_entry_is_skipped(self, mock_get):
        """Non-dict list entries are skipped silently."""
        mock_get.return_value = [
            "netapp-nfs",  # malformed, not a dict
            None,
            {"name": "my-good-esb", "protocol": "iscsi"},
        ]
        self.lifecycle._semantic_check_reserved_backend_names()

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_reserved_backend_names_non_list_payload_is_skipped(
            self, mock_get):
        """A non-list payload is tolerated — not this check's concern."""
        mock_get.return_value = {"name": "netapp-nfs"}  # dict, not list
        # Must not raise. A later/other check reports malformed overrides.
        self.lifecycle._semantic_check_reserved_backend_names()

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_reserved_backend_names_none_payload_is_skipped(self, mock_get):
        """None (no override at all) is a no-op."""
        mock_get.return_value = None
        self.lifecycle._semantic_check_reserved_backend_names()

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_reserved_backend_names_singular_vs_plural_wording(self, mock_get):
        """Error message uses singular 'name' for one violation, 'names' for
        two or more."""
        mock_get.return_value = [{"name": "netapp-nfs", "protocol": "nfs"}]
        try:
            self.lifecycle._semantic_check_reserved_backend_names()
        except exception.LifecycleSemanticCheckException as e:
            self.assertIn("Storage class name 'netapp-nfs'", str(e))

        mock_get.return_value = [
            {"name": "netapp-nfs", "protocol": "nfs"},
            {"name": "netapp-fc", "protocol": "fcp"},
        ]
        try:
            self.lifecycle._semantic_check_reserved_backend_names()
        except exception.LifecycleSemanticCheckException as e:
            self.assertIn("Storage class names ", str(e))

    # ------------------------------------------------------------------
    # _semantic_check_storage_backends (generic orchestrator)
    # ------------------------------------------------------------------
    @mock.patch.object(lifecycle_openstack.OpenstackAppLifecycleOperator,
                       '_semantic_check_backend_storageclass')
    @mock.patch.object(lifecycle_openstack.OpenstackAppLifecycleOperator,
                       '_semantic_check_secretref')
    @mock.patch.object(lifecycle_openstack.OpenstackAppLifecycleOperator,
                       '_semantic_check_storage_backend_available')
    @mock.patch.object(lifecycle_openstack.OpenstackAppLifecycleOperator,
                       '_is_strict_backend_available')
    @mock.patch.object(lifecycle_openstack.OpenstackAppLifecycleOperator,
                       '_semantic_check_reserved_backend_names')
    def test_storage_backends_orchestrates_all_subchecks(
        self, mock_reserved, mock_probe, mock_available, mock_secretref,
        mock_storageclass
    ):
        """The generic orchestrator probes strict availability once, shares it
        with the availability check, and runs every storage-backend sub-check
        (including the reserved-name check and StorageClass
        resolution/immutability)."""
        mock_probe.return_value = (True, "status-str")
        self.lifecycle._semantic_check_storage_backends()
        mock_reserved.assert_called_once_with()
        mock_probe.assert_called_once_with()
        mock_available.assert_called_once_with(True, "status-str")
        mock_secretref.assert_called_once_with()
        mock_storageclass.assert_called_once_with()

    @mock.patch.object(lifecycle_openstack.OpenstackAppLifecycleOperator,
                       '_semantic_check_backend_storageclass')
    @mock.patch.object(lifecycle_openstack.OpenstackAppLifecycleOperator,
                       '_semantic_check_secretref')
    @mock.patch.object(lifecycle_openstack.OpenstackAppLifecycleOperator,
                       '_semantic_check_storage_backend_available')
    @mock.patch.object(lifecycle_openstack.OpenstackAppLifecycleOperator,
                       '_is_strict_backend_available')
    @mock.patch.object(lifecycle_openstack.OpenstackAppLifecycleOperator,
                       '_semantic_check_reserved_backend_names')
    def test_storage_backends_reserved_name_fails_fast(
        self, mock_reserved, mock_probe, mock_available, mock_secretref,
        mock_storageclass
    ):
        """A reserved-name collision short-circuits the orchestrator before
        any other sub-check runs."""
        mock_reserved.side_effect = exception.LifecycleSemanticCheckException(
            "reserved name 'netapp-nfs' in backends_conf")

        self.assertRaises(
            exception.LifecycleSemanticCheckException,
            self.lifecycle._semantic_check_storage_backends)

        mock_reserved.assert_called_once_with()
        mock_probe.assert_not_called()
        mock_available.assert_not_called()
        mock_secretref.assert_not_called()
        mock_storageclass.assert_not_called()


class TestSemanticCheckNetappSanStorageclasses(
        OpenstackAppLifecycleOperatorTest):
    """Tests for _semantic_check_netapp_san_storageclasses."""

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _both_san_enabled(self):
        return {
            app_constants.NETAPP_NFS_BACKEND_NAME: False,
            app_constants.NETAPP_ISCSI_BACKEND_NAME: True,
            app_constants.NETAPP_FC_BACKEND_NAME: True,
        }

    def _iscsi_only(self):
        return {
            app_constants.NETAPP_NFS_BACKEND_NAME: False,
            app_constants.NETAPP_ISCSI_BACKEND_NAME: True,
            app_constants.NETAPP_FC_BACKEND_NAME: False,
        }

    def _fc_only(self):
        return {
            app_constants.NETAPP_NFS_BACKEND_NAME: False,
            app_constants.NETAPP_ISCSI_BACKEND_NAME: False,
            app_constants.NETAPP_FC_BACKEND_NAME: True,
        }

    def _no_san(self):
        return {
            app_constants.NETAPP_NFS_BACKEND_NAME: True,
            app_constants.NETAPP_ISCSI_BACKEND_NAME: False,
            app_constants.NETAPP_FC_BACKEND_NAME: False,
        }

    # ------------------------------------------------------------------
    # Short-circuit cases (check should pass without kubectl)
    # ------------------------------------------------------------------

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.check_netapp_backends')
    def test_only_iscsi_enabled_skips_check(self, mock_backends):
        """Single iSCSI backend — sanType not required, no kubectl call."""
        mock_backends.return_value = self._iscsi_only()
        with mock.patch(
            'k8sapp_openstack.utils.send_cmd_read_response'
        ) as mock_cmd:
            self.lifecycle._semantic_check_netapp_san_storageclasses()
            mock_cmd.assert_not_called()

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.check_netapp_backends')
    def test_only_fc_enabled_skips_check(self, mock_backends):
        """Single FC backend — sanType not required, no kubectl call."""
        mock_backends.return_value = self._fc_only()
        with mock.patch(
            'k8sapp_openstack.utils.send_cmd_read_response'
        ) as mock_cmd:
            self.lifecycle._semantic_check_netapp_san_storageclasses()
            mock_cmd.assert_not_called()

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.check_netapp_backends')
    def test_no_san_backends_skips_check(self, mock_backends):
        """No SAN backends enabled — check is skipped entirely."""
        mock_backends.return_value = self._no_san()
        with mock.patch(
            'k8sapp_openstack.utils.send_cmd_read_response'
        ) as mock_cmd:
            self.lifecycle._semantic_check_netapp_san_storageclasses()
            mock_cmd.assert_not_called()

    # ------------------------------------------------------------------
    # Both SAN enabled — kubectl output variations
    # ------------------------------------------------------------------

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.check_netapp_backends')
    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response', return_value='')
    def test_no_ontap_san_storageclasses_passes(self, mock_cmd, mock_backends):
        """Both SAN enabled but no ontap-san StorageClasses — check passes."""
        mock_backends.return_value = self._both_san_enabled()
        self.lifecycle._semantic_check_netapp_san_storageclasses()
        mock_cmd.assert_called_once()

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.check_netapp_backends')
    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response',
                return_value='netapp-iscsi\tiscsi\nnetapp-fc\tfcp\n')
    def test_both_san_with_san_type_passes(self, mock_cmd, mock_backends):
        """Both SAN enabled and StorageClasses have sanType — check passes."""
        mock_backends.return_value = self._both_san_enabled()
        self.lifecycle._semantic_check_netapp_san_storageclasses()
        mock_cmd.assert_called_once()

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.check_netapp_backends')
    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response',
                return_value='netapp-iscsi\tiscsi\n')
    def test_only_iscsi_san_type_missing_fc_raises(self, mock_cmd, mock_backends):
        """FC sanType absent — both must be present, so raises."""
        mock_backends.return_value = self._both_san_enabled()
        self.assertRaises(
            exception.LifecycleSemanticCheckException,
            self.lifecycle._semantic_check_netapp_san_storageclasses,
        )
        mock_cmd.assert_called_once()

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.check_netapp_backends')
    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response',
                return_value='netapp-fc\tfcp\n')
    def test_only_fc_san_type_missing_iscsi_raises(self, mock_cmd, mock_backends):
        """iSCSI sanType absent — both must be present, so raises."""
        mock_backends.return_value = self._both_san_enabled()
        self.assertRaises(
            exception.LifecycleSemanticCheckException,
            self.lifecycle._semantic_check_netapp_san_storageclasses,
        )
        mock_cmd.assert_called_once()

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.check_netapp_backends')
    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response',
                return_value='netapp-san\t\n')
    def test_both_san_no_san_type_raises(self, mock_cmd, mock_backends):
        """Both SAN enabled and no StorageClass defines sanType — raises."""
        mock_backends.return_value = self._both_san_enabled()
        self.assertRaises(
            exception.LifecycleSemanticCheckException,
            self.lifecycle._semantic_check_netapp_san_storageclasses,
        )
        mock_cmd.assert_called_once()

    # ------------------------------------------------------------------
    # kubectl failure — should warn and pass gracefully
    # ------------------------------------------------------------------

    @mock.patch('k8sapp_openstack.lifecycle.lifecycle_openstack.check_netapp_backends')
    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response',
                side_effect=Exception("kubectl unavailable"))
    def test_kubectl_failure_skips_gracefully(self, mock_cmd, mock_backends):
        """kubectl failure logs a warning and does not raise."""
        mock_backends.return_value = self._both_san_enabled()
        # Should not raise
        self.lifecycle._semantic_check_netapp_san_storageclasses()
        mock_cmd.assert_called_once()


class OpenstackAppAnsibleDeliveryTest(base.TestCase):
    """Unit tests for application-owned ansible playbook delivery.

    Covers the post_upload deploy hook, the single-generation retention cap,
    the rollback promote used by the update-recover path, and the full purge
    performed on application-delete.

    These exercise the real filesystem: ANSIBLE_DEPLOY_BASE is redirected to a
    temporary directory so the symlink rotation and directory pruning are
    verified as actually performed on disk rather than mocked away.
    """

    APP_NAME = 'stx-openstack'
    RELEASE = '26.10'
    PLAYBOOK = 'backup-restore/restore_openstack.yml'

    def setUp(self):
        super(OpenstackAppAnsibleDeliveryTest, self).setUp()
        self.lifecycle = lifecycle_openstack.OpenstackAppLifecycleOperator()

        self.tmp = tempfile.mkdtemp(prefix='ansible-delivery-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

        self.deploy_base = os.path.join(self.tmp, 'opt-platform-ansible')
        self.scratch = os.path.join(self.tmp, 'scratch')
        os.makedirs(self.deploy_base)
        os.makedirs(self.scratch)

        base_patch = mock.patch.object(
            lifecycle_openstack.app_constants, 'ANSIBLE_DEPLOY_BASE',
            self.deploy_base)
        base_patch.start()
        self.addCleanup(base_patch.stop)

        version_patch = mock.patch.object(
            lifecycle_openstack.tsc, 'SW_VERSION', self.RELEASE)
        version_patch.start()
        self.addCleanup(version_patch.stop)

        self.app_base = os.path.join(
            self.deploy_base, self.RELEASE, self.APP_NAME)

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _make_app(self, version, with_ansible=True):
        """Build an app whose inst_path mimics an extracted tarball."""
        inst_path = os.path.join(self.scratch, version)
        if with_ansible:
            playbook = os.path.join(
                inst_path, lifecycle_openstack.app_constants.
                ANSIBLE_TARBALL_SUBDIR, self.PLAYBOOK)
            os.makedirs(os.path.dirname(playbook), exist_ok=True)
            with open(playbook, 'w') as f:
                f.write('# playbook for {}\n'.format(version))
        else:
            os.makedirs(inst_path, exist_ok=True)

        app = mock.MagicMock()
        app.name = self.APP_NAME
        app.version = version
        app.inst_path = inst_path
        return app

    def _link(self, name):
        return os.path.join(self.app_base, name)

    def _link_target(self, name):
        return os.path.basename(os.readlink(self._link(name)))

    def _version_dirs(self):
        """Real version directories present, excluding tracking symlinks."""
        if not os.path.isdir(self.app_base):
            return []
        return sorted(
            e for e in os.listdir(self.app_base)
            if os.path.isdir(os.path.join(self.app_base, e))
            and not os.path.islink(os.path.join(self.app_base, e)))

    def _deploy(self, version):
        app = self._make_app(version)
        self.lifecycle._deploy_ansible(app)
        return app

    # ------------------------------------------------------------------
    # deploy
    # ------------------------------------------------------------------
    def test_deploy_ansible_success(self):
        """Playbooks land under <release>/<app>/<version>/ and current points
        at the deployed version.
        """
        self._deploy('1.0-1')

        deployed = os.path.join(self.app_base, '1.0-1', self.PLAYBOOK)
        self.assertTrue(os.path.isfile(deployed))
        self.assertTrue(os.path.islink(self._link('current')))
        self.assertEqual('1.0-1', self._link_target('current'))
        # Resolvable through the symlink, which is how the platform
        # delegation check reaches it.
        self.assertTrue(os.path.isfile(
            os.path.join(self._link('current'), self.PLAYBOOK)))
        # No rollback generation exists yet on a first deploy.
        self.assertFalse(os.path.lexists(self._link('previous')))

    def test_deploy_ansible_no_source(self):
        """A tarball without ansible/ is skipped without error and without
        creating any tree.
        """
        app = self._make_app('1.0-1', with_ansible=False)

        self.lifecycle._deploy_ansible(app)

        self.assertFalse(os.path.exists(self.app_base))

    def test_deploy_ansible_replaces_existing_version(self):
        """Re-deploying the same version succeeds and refreshes the content."""
        self._deploy('1.0-1')

        # Rewrite the source so the replacement is detectable.
        app = self._make_app('1.0-1')
        playbook = os.path.join(
            app.inst_path,
            lifecycle_openstack.app_constants.ANSIBLE_TARBALL_SUBDIR,
            self.PLAYBOOK)
        with open(playbook, 'w') as f:
            f.write('# redeployed\n')

        self.lifecycle._deploy_ansible(app)

        with open(os.path.join(self.app_base, '1.0-1', self.PLAYBOOK)) as f:
            self.assertEqual('# redeployed\n', f.read())
        self.assertEqual('1.0-1', self._link_target('current'))
        self.assertEqual(['1.0-1'], self._version_dirs())

    def test_deploy_ansible_atomic_on_copy_failure(self):
        """A copy failure leaves the previously deployed version and current
        untouched, and cleans the staging directory.
        """
        self._deploy('1.0-1')

        app = self._make_app('2.0-1')
        with mock.patch.object(lifecycle_openstack.shutil, 'copytree',
                               side_effect=OSError('disk full')):
            self.assertRaises(OSError, self.lifecycle._deploy_ansible, app)

        self.assertEqual('1.0-1', self._link_target('current'))
        self.assertEqual(['1.0-1'], self._version_dirs())
        # No staging directory left behind.
        self.assertEqual(
            [], [e for e in os.listdir(self.app_base)
                 if e.startswith('.2.0-1-')])

    def test_deploy_ansible_atomic_on_rename_failure(self):
        """A failed publish of 'current' cleans the staging pointer rather
        than leaving a stray current.new behind.
        """
        self._deploy('1.0-1')

        real_rename = os.rename

        def fail_link_swap(src, dst):
            if str(src).endswith('.new'):
                raise OSError('rename failed')
            return real_rename(src, dst)

        app = self._make_app('2.0-1')
        with mock.patch.object(lifecycle_openstack.os, 'rename',
                               side_effect=fail_link_swap):
            self.assertRaises(OSError, self.lifecycle._deploy_ansible, app)

        self.assertFalse(os.path.lexists(self._link('current.new')))
        # The prior version's tree survives, so a rollback target remains.
        self.assertIn('1.0-1', self._version_dirs())

    def test_post_upload_calls_deploy_ansible(self):
        """post_upload wires through to the playbook deploy."""
        app = self._make_app('1.0-1')

        with mock.patch.object(self.lifecycle,
                               '_post_upload_ldap_actions') as mock_ldap, \
                mock.patch.object(self.lifecycle,
                                  '_deploy_ansible') as mock_deploy:
            self.lifecycle.post_upload(mock.Mock(), mock.Mock(), app,
                                       mock.Mock())

        mock_ldap.assert_called_once_with(app)
        mock_deploy.assert_called_once_with(app)

    # ------------------------------------------------------------------
    # retention cap (one prior generation)
    # ------------------------------------------------------------------
    def test_deploy_ansible_rotates_current_to_previous(self):
        """The version being replaced becomes the rollback target."""
        self._deploy('1.0-1')
        self._deploy('2.0-1')

        self.assertEqual('2.0-1', self._link_target('current'))
        self.assertEqual('1.0-1', self._link_target('previous'))
        self.assertEqual(['1.0-1', '2.0-1'], self._version_dirs())

    def test_deploy_ansible_retention_capped_at_one_generation(self):
        """Repeated deploys never accumulate a third generation.

        The deploy hook keeps the version being replaced as the rollback
        target and prunes anything older, so even without the post-apply
        cleanup the tree never grows past two generations.
        """
        for version in ('1.0-1', '2.0-1', '3.0-1', '4.0-1'):
            self._deploy(version)

        self.assertEqual('4.0-1', self._link_target('current'))
        self.assertEqual('3.0-1', self._link_target('previous'))
        # Two directories, never three: 1.0-1 and 2.0-1 were pruned.
        self.assertEqual(['3.0-1', '4.0-1'], self._version_dirs())
        self.assertFalse(os.path.lexists(self._link('previous_previous')))

    # ------------------------------------------------------------------
    # post-apply cleanup: at rest only the running version remains
    # ------------------------------------------------------------------
    def _applied_hook_info(self, applied=True):
        hook_info = {LifecycleConstants.EXTRA: {
            LifecycleConstants.APP_APPLIED: applied,
            self.lifecycle.WAS_APPLIED: True,
        }}
        return hook_info

    def test_prune_previous_ansible_leaves_only_current(self):
        """REQ-3: after a successful apply no prior version remains on disk."""
        self._deploy('1.0-1')
        app = self._deploy('2.0-1')
        # Mid-update state: the replaced version is the rollback target.
        self.assertEqual('1.0-1', self._link_target('previous'))

        self.lifecycle._prune_previous_ansible(app)

        self.assertEqual('2.0-1', self._link_target('current'))
        self.assertFalse(os.path.lexists(self._link('previous')))
        self.assertEqual(['2.0-1'], self._version_dirs())
        # The running version stays resolvable through 'current'.
        self.assertTrue(os.path.isfile(
            os.path.join(self._link('current'), self.PLAYBOOK)))

    def test_prune_previous_ansible_no_previous_is_noop(self):
        """Nothing to drop after a first deploy."""
        app = self._deploy('1.0-1')

        self.lifecycle._prune_previous_ansible(app)

        self.assertEqual('1.0-1', self._link_target('current'))
        self.assertEqual(['1.0-1'], self._version_dirs())

    def test_prune_previous_ansible_never_deletes_running_version(self):
        """A pointer aliasing the running version must not delete its tree."""
        self._deploy('1.0-1')
        app = self._deploy('2.0-1')
        # Repoint 'previous' at the running version to model a bad state.
        os.unlink(self._link('previous'))
        os.symlink('2.0-1', self._link('previous'))

        self.lifecycle._prune_previous_ansible(app)

        self.assertFalse(os.path.lexists(self._link('previous')))
        self.assertEqual('2.0-1', self._link_target('current'))
        # Protected: the running version's tree survives.
        self.assertIn('2.0-1', self._version_dirs())
        self.assertTrue(os.path.isfile(
            os.path.join(self._link('current'), self.PLAYBOOK)))

    def test_post_apply_prunes_on_success(self):
        """A successful apply drops the retained generation."""
        app = self._deploy('1.0-1')

        with mock.patch.object(self.lifecycle,
                               '_prune_previous_ansible') as mock_prune, \
                mock.patch.object(self.lifecycle,
                                  '_delete_maridb_pvc_snapshots_if_exists'), \
                mock.patch(_DEX_REDIRECT), \
                mock.patch(_RECOVER_SERVERS):
            self.lifecycle.post_apply(mock.Mock(), mock.Mock(), app,
                                      self._applied_hook_info(applied=True))

        mock_prune.assert_called_once_with(app)

    def test_post_apply_does_not_prune_on_failure(self):
        """A failed apply leaves the rollback target in place."""
        app = self._deploy('1.0-1')

        with mock.patch.object(self.lifecycle,
                               '_prune_previous_ansible') as mock_prune, \
                mock.patch.object(self.lifecycle,
                                  '_delete_maridb_pvc_snapshots_if_exists'), \
                mock.patch(_DEX_REDIRECT), \
                mock.patch(_RECOVER_SERVERS):
            self.lifecycle.post_apply(mock.Mock(), mock.Mock(), app,
                                      self._applied_hook_info(applied=False))

        mock_prune.assert_not_called()

    def _manifest_hook_info(self, applied=True):
        return {LifecycleConstants.EXTRA: {
            LifecycleConstants.MANIFEST_APPLIED: applied,
        }}

    def test_post_apply_manifest_prunes_on_success(self):
        """The manifest hook prunes too: it is the only one of the two that
        fires on an application-update, which is the only path that creates a
        retained generation.
        """
        app = self._deploy('1.0-1')

        with mock.patch.object(self.lifecycle,
                               '_prune_previous_ansible') as mock_prune, \
                mock.patch.object(self.lifecycle,
                                  '_post_update_image_actions') as mock_img, \
                mock.patch.object(self.lifecycle,
                                  '_delete_maridb_pvc_snapshots_if_exists'):
            self.lifecycle.post_apply_manifest(
                app, self._manifest_hook_info(applied=True))

        mock_prune.assert_called_once_with(app)
        mock_img.assert_called_once_with(app)

    def test_post_apply_manifest_deletes_snapshots_on_success(self):
        """post_apply never runs on an update, so the manifest hook deletes
        the pre-update MariaDB snapshots once the update has succeeded."""
        app = self._deploy('1.0-1')

        with mock.patch.object(self.lifecycle, '_prune_previous_ansible'), \
                mock.patch.object(self.lifecycle,
                                  '_post_update_image_actions'), \
                mock.patch.object(
                    self.lifecycle,
                    '_delete_maridb_pvc_snapshots_if_exists') as mock_delete:
            self.lifecycle.post_apply_manifest(
                app, self._manifest_hook_info(applied=True))

        mock_delete.assert_called_once_with()

    def test_post_apply_manifest_keeps_snapshots_on_failure(self):
        """A failed update keeps its snapshots for the recovery."""
        app = self._deploy('1.0-1')

        with mock.patch.object(self.lifecycle, '_prune_previous_ansible'), \
                mock.patch.object(self.lifecycle,
                                  '_post_update_image_actions'), \
                mock.patch.object(
                    self.lifecycle,
                    '_delete_maridb_pvc_snapshots_if_exists') as mock_delete:
            self.lifecycle.post_apply_manifest(
                app, self._manifest_hook_info(applied=False))

        mock_delete.assert_not_called()

    def test_post_apply_manifest_does_not_prune_on_failure(self):
        """Unlike post_apply, this hook also fires when the manifest failed;
        a failed update must keep its rollback target.
        """
        app = self._deploy('1.0-1')

        with mock.patch.object(self.lifecycle,
                               '_prune_previous_ansible') as mock_prune, \
                mock.patch.object(self.lifecycle,
                                  '_post_update_image_actions'):
            self.lifecycle.post_apply_manifest(
                app, self._manifest_hook_info(applied=False))

        mock_prune.assert_not_called()

    def test_post_apply_manifest_prune_failure_does_not_raise(self):
        """Cleanup failure must not fail an otherwise successful apply."""
        app = self._deploy('1.0-1')

        with mock.patch.object(self.lifecycle, '_prune_previous_ansible',
                               side_effect=OSError('boom')), \
                mock.patch.object(self.lifecycle,
                                  '_post_update_image_actions'), \
                mock.patch.object(self.lifecycle,
                                  '_delete_maridb_pvc_snapshots_if_exists'):
            # Must not raise.
            self.lifecycle.post_apply_manifest(
                app, self._manifest_hook_info(applied=True))

    def test_prune_previous_ansible_is_idempotent(self):
        """Both post_apply and post_apply_manifest fire on a plain apply, so
        the prune runs twice; the second call must be a no-op.
        """
        self._deploy('1.0-1')
        app = self._deploy('2.0-1')

        self.lifecycle._prune_previous_ansible(app)
        # Second call, as happens when both post hooks fire.
        self.lifecycle._prune_previous_ansible(app)

        self.assertEqual('2.0-1', self._link_target('current'))
        self.assertFalse(os.path.lexists(self._link('previous')))
        self.assertEqual(['2.0-1'], self._version_dirs())

    def test_prune_previous_failure_does_not_break_apply(self):
        """Cleanup failure must not fail an otherwise successful apply."""
        app = self._deploy('1.0-1')

        with mock.patch.object(self.lifecycle, '_prune_previous_ansible',
                               side_effect=OSError('boom')), \
                mock.patch.object(self.lifecycle,
                                  '_delete_maridb_pvc_snapshots_if_exists'), \
                mock.patch(_DEX_REDIRECT), \
                mock.patch(_RECOVER_SERVERS):
            # Must not raise.
            self.lifecycle.post_apply(mock.Mock(), mock.Mock(), app,
                                      self._applied_hook_info(applied=True))

    def test_deploy_ansible_prunes_dangling_previous(self):
        """A previous pointer whose tree is already gone is dropped without
        error and does not block the rotation.
        """
        self._deploy('1.0-1')
        self._deploy('2.0-1')
        # Simulate the retained tree having been removed out from under us.
        shutil.rmtree(os.path.join(self.app_base, '1.0-1'))

        self._deploy('3.0-1')

        self.assertEqual('3.0-1', self._link_target('current'))
        self.assertEqual('2.0-1', self._link_target('previous'))
        self.assertEqual(['2.0-1', '3.0-1'], self._version_dirs())

    # ------------------------------------------------------------------
    # undeploy / rollback promote
    # ------------------------------------------------------------------
    def test_undeploy_ansible_promotes_previous(self):
        """Removing the active version promotes the rollback target.

        This is the update-recover path: sysinv applies the old version
        through FluxCD without re-running the upload hook, so this promote is
        what leaves the recovered version with playbooks on disk.
        """
        self._deploy('1.0-1')
        failed_app = self._deploy('2.0-1')

        self.lifecycle._undeploy_ansible(failed_app)

        self.assertEqual('1.0-1', self._link_target('current'))
        self.assertEqual(['1.0-1'], self._version_dirs())
        self.assertTrue(os.path.isfile(
            os.path.join(self._link('current'), self.PLAYBOOK)))
        self.assertFalse(os.path.lexists(self._link('previous')))

    def test_undeploy_ansible_no_previous_leaves_no_dangling_current(self):
        """With nothing to promote, current is removed rather than left
        pointing at a deleted tree.
        """
        app = self._deploy('1.0-1')

        self.lifecycle._undeploy_ansible(app)

        self.assertFalse(os.path.lexists(self._link('current')))
        self.assertEqual([], self._version_dirs())

    def test_undeploy_ansible_drops_dangling_previous(self):
        """A dangling rollback pointer is dropped, not promoted, so current
        never resolves to a missing tree.
        """
        self._deploy('1.0-1')
        failed_app = self._deploy('2.0-1')
        shutil.rmtree(os.path.join(self.app_base, '1.0-1'))

        self.lifecycle._undeploy_ansible(failed_app)

        self.assertFalse(os.path.lexists(self._link('current')))
        self.assertFalse(os.path.lexists(self._link('previous')))

    def test_undeploy_ansible_other_version_leaves_pointers_intact(self):
        """Undeploying a version that is not active leaves the pointer chain
        alone.
        """
        self._deploy('1.0-1')
        self._deploy('2.0-1')

        stale = self._make_app('1.0-1')
        self.lifecycle._undeploy_ansible(stale)

        self.assertEqual('2.0-1', self._link_target('current'))
        self.assertEqual('1.0-1', self._link_target('previous'))
        self.assertEqual(['2.0-1'], self._version_dirs())

    def test_undeploy_ansible_missing_version_is_noop(self):
        """Undeploying a version that was never deployed does not raise."""
        self._deploy('1.0-1')

        never = self._make_app('9.9-9')
        self.lifecycle._undeploy_ansible(never)

        self.assertEqual('1.0-1', self._link_target('current'))
        self.assertEqual(['1.0-1'], self._version_dirs())

    # ------------------------------------------------------------------
    # purge on application-delete
    # ------------------------------------------------------------------
    def test_purge_ansible_removes_whole_tree(self):
        """application-delete leaves no version directory and no pointer."""
        self._deploy('1.0-1')
        self._deploy('2.0-1')
        app = self._make_app('2.0-1')

        self.lifecycle._purge_ansible(app)

        self.assertFalse(os.path.exists(self.app_base))

    def test_purge_ansible_missing_tree_is_noop(self):
        """Purging when nothing was deployed does not raise."""
        app = self._make_app('1.0-1', with_ansible=False)

        self.lifecycle._purge_ansible(app)

        self.assertFalse(os.path.exists(self.app_base))

    def test_pre_delete_purges_instead_of_undeploying(self):
        """pre_delete removes the whole tree, not just the active version."""
        app = self._make_app('1.0-1')

        with mock.patch.object(self.lifecycle,
                               '_purge_ansible') as mock_purge, \
                mock.patch.object(self.lifecycle,
                                  '_undeploy_ansible') as mock_undeploy:
            self.lifecycle.pre_delete(mock.Mock(), app)

        mock_purge.assert_called_once_with(app)
        mock_undeploy.assert_not_called()

    def test_purge_then_redeploy_restores_tree(self):
        """A re-upload after delete rebuilds the tree, which is what keeps the
        documented remove/delete/upload restore procedure working.
        """
        self._deploy('1.0-1')
        self.lifecycle._purge_ansible(self._make_app('1.0-1'))

        self._deploy('1.0-1')

        self.assertEqual('1.0-1', self._link_target('current'))
        self.assertTrue(os.path.isfile(
            os.path.join(self._link('current'), self.PLAYBOOK)))

    # ------------------------------------------------------------------
    # downgrade uses the rollback promote, not the purge
    # ------------------------------------------------------------------
    def test_pre_downgrade_undeploys_single_version(self):
        """pre_downgrade retires one version rather than purging the tree."""
        app = self._make_app('2.0-1')

        with mock.patch.object(self.lifecycle,
                               '_undeploy_ansible') as mock_undeploy, \
                mock.patch.object(self.lifecycle,
                                  '_purge_ansible') as mock_purge:
            self.lifecycle.pre_downgrade(mock.Mock(), app)

        mock_undeploy.assert_called_once_with(app)
        mock_purge.assert_not_called()

    # ------------------------------------------------------------------
    # dispatch contract: a hook is only reachable when type, operation and
    # timing all match what sysinv sends. These pin the combinations so a
    # mis-registered hook fails here instead of silently never running.
    # ------------------------------------------------------------------
    def _dispatch(self, lifecycle_type, timing, operation):
        hook_info = mock.MagicMock()
        hook_info.lifecycle_type = lifecycle_type
        hook_info.relative_timing = timing
        hook_info.operation = operation
        return hook_info

    def test_downgrade_dispatched_as_resource_pre_reaches_pre_downgrade(self):
        """sysinv sends APP_DOWNGRADE_OP as RESOURCE + PRE.

        Verified against sysinv/conductor/kube_app.py, which sets
        lifecycle_type=RESOURCE and relative_timing=PRE on the downgrade hook.
        Registering it as OPERATION or POST makes it unreachable.
        """
        hook_info = self._dispatch(
            LifecycleConstants.APP_LIFECYCLE_TYPE_RESOURCE,
            LifecycleConstants.APP_LIFECYCLE_TIMING_PRE,
            constants.APP_DOWNGRADE_OP)
        app = self._make_app('2.0-1')

        with mock.patch.object(self.lifecycle, 'pre_downgrade') as mock_hook:
            self.lifecycle.app_lifecycle_actions(
                mock.Mock(), mock.Mock(), mock.Mock(), app, hook_info)

        mock_hook.assert_called_once()

    def test_delete_dispatched_as_operation_pre_reaches_pre_delete(self):
        """sysinv sends APP_DELETE_OP as OPERATION + PRE."""
        hook_info = self._dispatch(
            LifecycleConstants.APP_LIFECYCLE_TYPE_OPERATION,
            LifecycleConstants.APP_LIFECYCLE_TIMING_PRE,
            constants.APP_DELETE_OP)
        app = self._make_app('1.0-1')

        with mock.patch.object(self.lifecycle, 'pre_delete') as mock_hook:
            self.lifecycle.app_lifecycle_actions(
                mock.Mock(), mock.Mock(), mock.Mock(), app, hook_info)

        mock_hook.assert_called_once()

    def test_upload_dispatched_as_operation_post_reaches_post_upload(self):
        """sysinv sends APP_UPLOAD_OP as OPERATION + POST."""
        hook_info = self._dispatch(
            LifecycleConstants.APP_LIFECYCLE_TYPE_OPERATION,
            LifecycleConstants.APP_LIFECYCLE_TIMING_POST,
            constants.APP_UPLOAD_OP)
        app = self._make_app('1.0-1')

        with mock.patch.object(self.lifecycle, 'post_upload') as mock_hook:
            self.lifecycle.app_lifecycle_actions(
                mock.Mock(), mock.Mock(), mock.Mock(), app, hook_info)

        mock_hook.assert_called_once()


class RabbitmqFeatureFlagsTest(dbbase.BaseHostTestCase):
    """Tests for the pre-update RabbitMQ feature-flag enable."""

    _LIFECYCLE = 'k8sapp_openstack.lifecycle.lifecycle_openstack'
    _POD = "osh-openstack-rabbitmq-rabbitmq-0"

    def setUp(self):
        super(RabbitmqFeatureFlagsTest, self).setUp()
        self.lifecycle = lifecycle_openstack.OpenstackAppLifecycleOperator()

    def _pod_list(self, entries):
        """Build the get-pods jsonpath output: [(name, phase, ready), ...]."""
        return "\n".join(f"{n} {p} {r}" for n, p, r in entries)

    def _flags(self, all_enabled=True):
        """Build list_feature_flags 'name state stability' output."""
        state = "enabled" if all_enabled else "disabled"
        return (f"quorum_queue {state} required\n"
                f"stream_queue {state} stable\n"
                "khepri_db disabled experimental\n")

    @mock.patch(_LIFECYCLE + '.app_utils.send_cmd_read_response')
    def test_enable_runs_against_a_ready_broker(self, mock_cmd):
        """Picks a ready broker pod and runs enable_feature_flag all on it."""
        mock_cmd.side_effect = [
            self._pod_list([(self._POD, "Running", "true"),
                            ("osh-openstack-rabbitmq-rabbitmq-1", "Running",
                             "true")]),
            "",  # enable
            self._flags(all_enabled=True),  # verify
        ]
        self.lifecycle._enable_rabbitmq_feature_flags()
        # Second call is the exec of enable_feature_flag all on the ready pod.
        enable_cmd = mock_cmd.call_args_list[1].args[0]
        self.assertIn("rabbitmqctl", enable_cmd)
        self.assertIn("enable_feature_flag", enable_cmd)
        self.assertIn("all", enable_cmd)
        self.assertIn(self._POD, enable_cmd)

    @mock.patch(_LIFECYCLE + '.app_utils.send_cmd_read_response')
    def test_skips_first_not_ready_broker(self, mock_cmd):
        """A not-ready ordinal-0 is skipped for a ready peer, not failed."""
        mock_cmd.side_effect = [
            self._pod_list([(self._POD, "Running", "false"),
                            ("osh-openstack-rabbitmq-rabbitmq-1", "Running",
                             "true")]),
            "",  # enable
            self._flags(all_enabled=True),  # verify
        ]
        self.lifecycle._enable_rabbitmq_feature_flags()
        enable_cmd = mock_cmd.call_args_list[1].args[0]
        self.assertIn("osh-openstack-rabbitmq-rabbitmq-1", enable_cmd)

    @mock.patch(_LIFECYCLE + '.app_utils.send_cmd_read_response')
    def test_no_ready_broker_skips_without_enabling(self, mock_cmd):
        """No ready broker -> skip (no enable), do not raise."""
        mock_cmd.return_value = self._pod_list(
            [(self._POD, "Running", "false")])
        self.lifecycle._enable_rabbitmq_feature_flags()
        # Only the list call happened; enable was never attempted.
        self.assertEqual(mock_cmd.call_count, 1)

    @mock.patch(_LIFECYCLE + '.app_utils.send_cmd_read_response')
    def test_enable_failure_is_swallowed(self, mock_cmd):
        """A broker/exec failure on enable must not raise (retriable)."""
        mock_cmd.side_effect = [
            self._pod_list([(self._POD, "Running", "true")]),
            Exception("broker unreachable"),
        ]
        # Should not raise; no verify attempted after a failed enable.
        self.lifecycle._enable_rabbitmq_feature_flags()

    @mock.patch(_LIFECYCLE + '.app_utils.send_cmd_read_response')
    def test_verify_warns_when_flags_still_disabled(self, mock_cmd):
        """Enable ran but a stable flag is still disabled -> warn, not raise."""
        mock_cmd.side_effect = [
            self._pod_list([(self._POD, "Running", "true")]),
            "",  # enable
            self._flags(all_enabled=False),  # verify: still disabled
        ]
        with mock.patch.object(lifecycle_openstack.LOG, "warning") as mock_warn:
            # Should not raise.
            self.lifecycle._enable_rabbitmq_feature_flags()
            self.assertTrue(mock_warn.called)

    @mock.patch(_LIFECYCLE +
                '.OpenstackAppLifecycleOperator._enable_rabbitmq_feature_flags')
    @mock.patch(_LIFECYCLE +
                '.OpenstackAppLifecycleOperator._deploy_ansible')
    def test_pre_update_invokes_enable(self, _mock_deploy, mock_enable):
        """pre_update wires the feature-flag enable in."""
        self.lifecycle.pre_update(mock.Mock(), mock.Mock())
        mock_enable.assert_called_once()


class OpenstackRemoveCleanupLifecycleTest(dbbase.BaseHostTestCase):
    """Covers the remove lifecycle hooks that recover a stx-openstack
    application wedged by an aborted apply.
    """

    def setUp(self):
        super(OpenstackRemoveCleanupLifecycleTest, self).setUp()
        self.lifecycle = lifecycle_openstack.OpenstackAppLifecycleOperator()

    @mock.patch(_LIFECYCLE_MOD + '.app_utils.uninstall_stuck_helmreleases',
                return_value=2)
    def test_pre_remove_uninstalls_stuck_releases(self, mock_uninstall):
        """pre_remove uninstalls stuck releases before the manifest delete."""
        conductor = mock.Mock()
        self.lifecycle.pre_remove(mock.Mock(), conductor, mock.Mock())
        conductor._config_sm_stx_openstack.assert_called_once()
        mock_uninstall.assert_called_once()

    @mock.patch(_LIFECYCLE_MOD + '.app_utils.uninstall_stuck_helmreleases',
                side_effect=Exception("boom"))
    def test_pre_remove_uninstall_failure_does_not_raise(self, _mock_uninstall):
        """A cleanup failure in pre_remove must not abort the remove."""
        conductor = mock.Mock()
        # Should not raise.
        self.lifecycle.pre_remove(mock.Mock(), conductor, mock.Mock())
        conductor._config_sm_stx_openstack.assert_called_once()

    @mock.patch(_LIFECYCLE_MOD + '.app_utils.uninstall_stuck_helmreleases',
                return_value=1)
    def test_post_remove_recovers_after_failed_remove(self, mock_uninstall):
        """When the remove did not complete, post_remove retries the uninstall
        so a system left wedged by an earlier load recovers.
        """
        conductor = mock.Mock()
        hook_info = {LifecycleConstants.EXTRA:
                     {LifecycleConstants.APP_REMOVED: False}}
        self.lifecycle.post_remove(mock.Mock(), conductor, hook_info)
        mock_uninstall.assert_called_once()
        conductor._update_vim_config.assert_not_called()

    @mock.patch(_LIFECYCLE_MOD + '.app_utils.uninstall_stuck_helmreleases')
    def test_post_remove_success_path_untouched(self, mock_uninstall):
        """On a successful remove, post_remove does its normal VIM/radosgw
        update and does not run the fallback cleanup.
        """
        conductor = mock.Mock()
        hook_info = {LifecycleConstants.EXTRA:
                     {LifecycleConstants.APP_REMOVED: True}}
        self.lifecycle.post_remove(mock.Mock(), conductor, hook_info)
        mock_uninstall.assert_not_called()
        conductor._update_vim_config.assert_called_once()
        conductor._update_radosgw_config.assert_called_once()

    @mock.patch(_LIFECYCLE_MOD + '.app_utils')
    @mock.patch(_LIFECYCLE_MOD + '.lifecycle_utils')
    def test_resource_post_remove_hardens_pvc_and_namespace(
            self, mock_lifecycle_utils, mock_app_utils):
        """The resource cleanup strips PVC finalizers before deleting the
        namespace and finalizes it normally when no timeout occurs.
        """
        self.lifecycle._post_remove_ldap_actions = mock.Mock()
        self.lifecycle._delete_app_specific_resources_post_remove(
            mock.Mock(), mock.Mock(), mock.Mock())
        mock_app_utils.strip_stuck_pvc_finalizers.assert_called_once()
        mock_lifecycle_utils.delete_namespace.assert_called_once()
        mock_app_utils.force_finalize_namespace.assert_not_called()

    @mock.patch(_LIFECYCLE_MOD + '.app_utils')
    @mock.patch(_LIFECYCLE_MOD + '.lifecycle_utils')
    def test_resource_post_remove_force_finalizes_on_timeout(
            self, mock_lifecycle_utils, mock_app_utils):
        """When delete_namespace times out, the namespace is force-finalized
        instead of failing the remove.
        """
        mock_lifecycle_utils.delete_namespace.side_effect = \
            exception.KubeNamespaceDeleteTimeout(name=common.HELM_NS_OPENSTACK)
        mock_app_utils.force_finalize_namespace.return_value = True
        self.lifecycle._post_remove_ldap_actions = mock.Mock()
        # Should not raise.
        self.lifecycle._delete_app_specific_resources_post_remove(
            mock.Mock(), mock.Mock(), mock.Mock())
        mock_app_utils.force_finalize_namespace.assert_called_once()

    @mock.patch(_LIFECYCLE_MOD + '.app_utils')
    @mock.patch(_LIFECYCLE_MOD + '.lifecycle_utils')
    def test_resource_post_remove_fails_if_namespace_still_stuck(
            self, mock_lifecycle_utils, mock_app_utils):
        """If force-finalize cannot remove the namespace, the timeout is
        raised again so the remove is reported as failed.
        """
        mock_lifecycle_utils.delete_namespace.side_effect = \
            exception.KubeNamespaceDeleteTimeout(name=common.HELM_NS_OPENSTACK)
        mock_app_utils.force_finalize_namespace.return_value = False
        self.lifecycle._post_remove_ldap_actions = mock.Mock()
        self.assertRaises(
            exception.KubeNamespaceDeleteTimeout,
            self.lifecycle._delete_app_specific_resources_post_remove,
            mock.Mock(), mock.Mock(), mock.Mock())
        # The LDAP step after the namespace delete is not reached.
        self.lifecycle._post_remove_ldap_actions.assert_not_called()


UNSET = object()


class OpenstackAppLifecycleArtifactSemanticCheckTest(dbbase.BaseHostTestCase):
    """Pre-apply checks for storage_conf.artifacts.

    The effective configuration is a dict keyed by dotted override name, so
    each test states what the operator stored. A missing key is not a null.
    """

    VOLUME = app_constants.ARTIFACT_COMPONENT_VOLUME
    BACKUP = app_constants.ARTIFACT_COMPONENT_BACKUP
    IMG = "registry.local:9001/partner/sdk@sha256:" + "a" * 64
    IMG2 = "registry.local:9001/partner/helpers@sha256:" + "b" * 64
    ARTIFACTS = app_constants.OVERRIDE_ARTIFACTS
    VOL_MOUNTS = "pod.mounts.cinder_volume.cinder_volume.volumeMounts"
    VOL_VOLUMES = "pod.mounts.cinder_volume.cinder_volume.volumes"
    EXTRA_VOLUME = app_constants.OVERRIDE_EXTRA_MOUNTS_VOLUME
    EXTRA_BACKUP = app_constants.OVERRIDE_EXTRA_MOUNTS_BACKUP

    def setUp(self):
        super(OpenstackAppLifecycleArtifactSemanticCheckTest, self).setUp()
        self.lifecycle = lifecycle_openstack.OpenstackAppLifecycleOperator()
        self.config = {}
        self.enabled = {self.VOLUME: True, self.BACKUP: True}
        self.certs = []
        self.cert_secret = True
        self.app = mock.Mock()
        self.app.name = 'wr-openstack'
        self.log = self._patch(lifecycle_openstack, 'LOG')
        self._patch(lifecycle_openstack.app_utils, 'get_user_override',
                    side_effect=self._lookup)
        # The plugin's real _get_mount_overrides, on the same configuration
        plugin = lifecycle_openstack.cinder
        self._patch(plugin, '_get_value_from_application',
                    side_effect=lambda default_value, chart_name, override_name:
                    self.config.get(override_name, default_value))
        self._patch(plugin, 'get_storage_tls_host_cert', return_value=None)
        self._patch(plugin, 'get_storage_tls_container_certs',
                    side_effect=lambda: list(self.certs))
        self._patch(plugin, 'is_storage_ca_cert_secret_available',
                    side_effect=lambda: self.cert_secret)
        self._patch(lifecycle_openstack.app_utils,
                    'is_cinder_component_enabled',
                    side_effect=lambda db, app, comp: self.enabled[comp])

    def _patch(self, target, name, **kwargs):
        patcher = mock.patch.object(target, name, **kwargs)
        started = patcher.start()
        self.addCleanup(patcher.stop)
        return started

    def _lookup(self, chart, name):
        self.assertEqual(app_constants.HELM_CHART_CINDER, chart)
        if name in self.config:
            return True, copy.deepcopy(self.config[name])
        return False, None

    # -- helpers -----------------------------------------------------------

    def python(self, image=None, **extra):
        entry = {"source": {"image": image or self.IMG}}
        entry.update(extra)
        return entry

    def mounts(self, *paths, **extra):
        entry = {"source": {"image": extra.pop("image", self.IMG2)},
                 "mounts": [{"mountPath": p} for p in paths]}
        entry.update(extra)
        return entry

    def check(self, entries=UNSET, **config):
        if entries is not UNSET:
            self.config[self.ARTIFACTS] = entries
        self.config.update(config)
        return self.lifecycle._semantic_check_artifacts(mock.Mock(), self.app)

    def raised(self, func, *args, **kwargs):
        """Call func, expect a semantic check failure and return its text."""
        try:
            func(*args, **kwargs)
        except exception.LifecycleSemanticCheckException as err:
            return str(err)
        self.fail("LifecycleSemanticCheckException was not raised")

    def rejected(self, entries=UNSET, *fragments, **config):
        """Run the check, expect a rejection and return its message."""
        message = self.raised(self.check, entries, **config)
        for fragment in fragments:
            self.assertIn(fragment, message)
        return message

    def warnings(self):
        return [call.args[0] % call.args[1:]
                for call in self.log.warning.call_args_list]

    def generated(self, entry):
        """(volume, mount) the plugin generates for the first target."""
        record = artifacts.normalize_artifacts([entry])[0]
        built = self.lifecycle._artifact_contribution(record)
        return built["volumes"][0], built["volumeMounts"][0]

    # -- no artifacts and valid declarations -------------------------------

    def test_absent_artifacts_do_nothing(self):
        spy = self._patch(lifecycle_openstack.app_utils,
                          'get_cinder_effective_mounts')
        self.check()
        spy.assert_not_called()
        self.assertEqual([], self.warnings())

    def test_empty_list_is_valid_and_reads_nothing_else(self):
        spy = self._patch(lifecycle_openstack.app_utils,
                          'get_cinder_effective_mounts')
        self.check([])
        spy.assert_not_called()
        self.assertEqual([], self.warnings())

    def test_valid_declarations_are_accepted(self):
        valid = {
            "image only": [self.python()],
            "root and nested python paths": [
                self.python(pythonPaths=[".", "opt/vendor/drivers"])],
            "whole image": [self.mounts("/opt/partner/helpers")],
            "backup only": [self.python(targets=["backup"])],
            "volume only": [self.mounts("/opt/x", targets=["volume"])],
            "repeated labels": [
                self.python(name="driver"),
                self.python(image=self.IMG2, name="driver")],
            "python and mounts of one image": [
                self.python(), self.mounts("/opt/x", image=self.IMG)],
            "sibling destinations": [
                self.mounts("/opt/vendor"),
                self.mounts("/opt/vendor2", image=self.IMG)],
            "equivalent entries": [self.mounts("/opt/x"), self.mounts("/opt/x")],
            "same destination in different containers": [
                self.mounts("/opt/x", targets=["volume"]),
                self.mounts("/opt/x", image=self.IMG, targets=["backup"])],
            "two destinations of one image": [self.mounts("/opt/a", "/opt/b")],
        }
        for label, entries in valid.items():
            with self.subTest(label):
                self.config[self.ARTIFACTS] = entries
                self.check()

    # -- schema, consumption, targets, paths -------------------------------

    def test_null_is_rejected(self):
        self.rejected(None, "storage_conf.artifacts", "null")
        # A key that is absent is a different thing (see the no-op test).
        self.config[self.ARTIFACTS] = None
        self.assertRaises(exception.LifecycleSemanticCheckException,
                          self.check)

    def test_malformed_declarations_name_the_field(self):
        base = self.python()
        cases = [
            ({"source": {"image": self.IMG}}, "storage_conf.artifacts"),
            ("images", "storage_conf.artifacts"),
            (False, "storage_conf.artifacts"),
            (["entry"], "storage_conf.artifacts[0]"),
            ([{}], "storage_conf.artifacts[0]"),
            ([{"source": "x"}], "'source' must be a mapping"),
            ([{"source": {}}], "storage_conf.artifacts[0].source.image"),
            ([{"source": {"image": 5}}],
             "storage_conf.artifacts[0].source.image"),
            ([{"source": {"image": ""}}],
             "storage_conf.artifacts[0].source.image"),
            ([{"source": {"image": self.IMG, "registry": "x"}}],
             "storage_conf.artifacts[0]"),
            ([dict(base, name="")], "storage_conf.artifacts[0].name"),
            ([dict(base, name=5)], "storage_conf.artifacts[0].name"),
            ([dict(base, module="x")], "storage_conf.artifacts[0]"),
            ([dict(base, id="abc")], "storage_conf.artifacts[0]"),
            ([dict(base, mountPath="/x")], "storage_conf.artifacts[0]"),
            ([dict(base, pythonPaths=["."], mounts=[{"mountPath": "/x"}])],
             "cannot be combined"),
            ([self.python(), dict(base, extra=1)],
             "storage_conf.artifacts[1]"),
        ]
        for entries, fragment in cases:
            with self.subTest(entries):
                self.config.clear()
                message = self.rejected(entries, fragment)
                self.assertIn("Invalid artifact configuration", message)

    def test_child_selectors_are_validated(self):
        base = self.python()
        python_paths = "storage_conf.artifacts[0].pythonPaths"
        mount_item = "storage_conf.artifacts[0].mounts[0]"
        targets = "storage_conf.artifacts[0].targets"
        cases = [
            (dict(base, pythonPaths=[]), python_paths),
            (dict(base, pythonPaths=None), python_paths),
            (dict(base, pythonPaths="opt"), python_paths),
            (dict(base, pythonPaths=[""]), python_paths + "[0]"),
            (dict(base, pythonPaths=["/abs"]), python_paths + "[0]"),
            (dict(base, pythonPaths=["a:b"]), python_paths + "[0]"),
            (dict(base, pythonPaths=["../x"]), python_paths + "[0]"),
            (dict(base, pythonPaths=["a/../b"]), python_paths + "[0]"),
            (dict(base, mounts=[]), "storage_conf.artifacts[0].mounts"),
            (dict(base, mounts=None), "storage_conf.artifacts[0].mounts"),
            (dict(base, mounts="x"), "storage_conf.artifacts[0].mounts"),
            (dict(base, mounts=["x"]), mount_item),
            (dict(base, mounts=[{}]), mount_item + ".mountPath"),
            (dict(base, mounts=[{"mountPath": ""}]),
             mount_item + ".mountPath"),
            (dict(base, mounts=[{"mountPath": "rel/x"}]),
             mount_item + ".mountPath"),
            (dict(base, mounts=[{"mountPath": "/a/../b"}]),
             mount_item + ".mountPath"),
            (dict(base, mounts=[{"mountPath": "/a", "source": {}}]),
             mount_item),
            (dict(base, mounts=[{"mountPath": "/a", "targets": ["volume"]}]),
             mount_item),
            (dict(base, targets=[]), targets),
            (dict(base, targets=None), targets),
            (dict(base, targets=["api"]), targets),
            (dict(base, targets="volume"), targets),
        ]
        for entry, fragment in cases:
            with self.subTest(entry):
                self.config.clear()
                self.rejected([entry], fragment)

    def test_subpath_is_rejected_without_a_fallback(self):
        for value in ("bin", "", None):
            with self.subTest(value):
                self.config.clear()
                entry = self.mounts("/opt/x", name="helpers")
                entry["mounts"][0]["subPath"] = value
                self.rejected(
                    [entry],
                    "storage_conf.artifacts[0].mounts[0].subPath",
                    "deferred capability",
                    "no whole-image fallback is performed",
                    "[helpers]")

    def test_artifact_level_subpath_is_an_unknown_key(self):
        self.rejected([self.python(subPath="bin")],
                      "storage_conf.artifacts[0]", "unknown key(s): subPath")

    def test_name_and_id_label_conflict_errors(self):
        first = self.mounts("/opt/x", name="first")
        second = self.mounts("/opt/x", name="second", image=self.IMG)
        message = self.rejected([first, second], "cinder-volume")
        record = artifacts.normalize_artifacts([second])[0]
        self.assertIn("storage_conf.artifacts[1] [second] (id=%s)"
                      % record["id"], message)
        self.assertNotIn("[first]", message)

    # -- mounts between artifacts and against the configuration ------------

    def test_same_destination_with_another_image_conflicts(self):
        self.rejected(
            [self.mounts("/opt/x"), self.mounts("/opt/x", image=self.IMG)],
            "cinder-volume", "/opt/x", "conflict")

    def test_parent_and_child_destinations_conflict(self):
        self.rejected(
            [self.mounts("/opt/vendor"),
             self.mounts("/opt/vendor/bin", image=self.IMG)],
            "overlap", "/opt/vendor/bin")

    def test_overlap_inside_one_artifact(self):
        self.rejected([self.mounts("/opt/a", "/opt/a/b")], "overlap")

    def test_conflict_is_reported_for_the_container_that_has_it(self):
        message = self.rejected(
            [self.mounts("/opt/x", targets=["backup"]),
             self.mounts("/opt/x/y", image=self.IMG, targets=["backup"])],
            "cinder-backup")
        self.assertNotIn("for cinder-volume", message)

    def test_extra_mounts_conflict_only_in_their_container(self):
        extra = {"volumeMounts": [{"name": "v", "mountPath": "/opt/x"}],
                 "volumes": [{"name": "v", "emptyDir": {}}]}
        self.config[self.EXTRA_VOLUME] = extra
        self.rejected([self.mounts("/opt/x")], "cinder-volume", "/opt/x")
        self.config.pop(self.ARTIFACTS)
        # The same destination in the backup container is another mount table.
        self.check([self.mounts("/opt/x", targets=["backup"])])

    def test_extra_mounts_under_an_artifact_destination_conflict(self):
        self.config[self.EXTRA_BACKUP] = {
            "volumeMounts": [{"name": "v", "mountPath": "/opt/vendor/bin"}]}
        self.rejected([self.mounts("/opt/vendor", targets=["backup"])],
                      "cinder-backup", "overlap")

    def test_user_pod_mounts_conflict(self):
        self.config[self.VOL_MOUNTS] = [
            {"name": "v", "mountPath": "/opt/vendor/bin"}]
        self.rejected([self.mounts("/opt/vendor")], "overlap")

    def test_user_pod_mounts_replace_the_extra_mounts(self):
        """Helm replaces the list, so the extra mount is not in the Pod."""
        self.config[self.EXTRA_VOLUME] = {
            "volumeMounts": [{"name": "v", "mountPath": "/opt/x"}]}
        self.config[self.VOL_MOUNTS] = [
            {"name": "other", "mountPath": "/opt/other"}]
        self.check([self.mounts("/opt/x")])

    def test_an_equivalent_existing_mapping_is_deduplicated(self):
        entry = self.mounts("/opt/x")
        volume, mount = self.generated(entry)
        self.config[self.VOL_MOUNTS] = [mount]
        self.config[self.VOL_VOLUMES] = [volume]
        self.check([entry])

    def test_the_same_destination_with_another_option_conflicts(self):
        entry = self.mounts("/opt/x")
        volume, mount = self.generated(entry)
        self.config[self.VOL_MOUNTS] = [dict(mount, readOnly=False)]
        self.rejected([entry], "conflict", "/opt/x")

    def test_volume_defined_with_another_definition_conflicts(self):
        entry = self.mounts("/opt/x")
        volume, _ = self.generated(entry)
        self.config[self.VOL_VOLUMES] = [
            {"name": volume["name"], "emptyDir": {}}]
        self.rejected([entry], "conflicting volume definitions",
                      volume["name"])

    def test_an_equal_existing_volume_is_accepted(self):
        entry = self.mounts("/opt/x")
        volume, _ = self.generated(entry)
        self.config[self.VOL_VOLUMES] = [volume]
        self.check([entry])

    def test_generated_python_mount_root_is_checked_too(self):
        self.config[self.VOL_MOUNTS] = [{"name": "v",
                                         "mountPath": "/opt/artifacts"}]
        self.rejected([self.python()], "overlap", "/opt/artifacts")

    def test_malformed_legacy_mount_entries_are_not_rejected(self):
        """The chart ignores them too; they must not raise either."""
        self.config[self.VOL_MOUNTS] = [
            "junk", {"name": "a"}, {"name": "b", "mountPath": 5}]
        self.config[self.VOL_VOLUMES] = ["junk", {"name": "a"}]
        self.check([self.mounts("/opt/x")])

    def test_a_user_mount_list_that_is_not_a_list_is_rejected(self):
        self.config[self.VOL_MOUNTS] = "not-a-list"
        self.rejected([self.python()], "cinder-volume", self.VOL_MOUNTS,
                      "expected a list")
        # A container that receives no artifact keeps its list untouched.
        self.config.pop(self.ARTIFACTS)
        self.check([self.python(targets=["backup"])])

    # -- destinations the chart and the plugin mount themselves ------------

    def test_chart_destinations_are_reserved(self):
        for path in ("/etc/cinder/vendor", "/etc/cinder", "/tmp/x", "/sys",
                     "/dev/x", "/var/lib/cinder/sub", "/etc/ceph/x",
                     "/run/lock", "/usr/local/sbin/x", "/etc", "//etc/cinder/x"):
            with self.subTest(path):
                self.config.pop(self.ARTIFACTS, None)
                self.rejected([self.mounts(path)], "mounts itself")

    def test_siblings_of_chart_destinations_are_valid(self):
        for path in ("/etc/cinder2", "/opt/vendor", "/var/lib/other",
                     "/usr/local/bin"):
            with self.subTest(path):
                self.check([self.mounts(path)])
                self.config.pop(self.ARTIFACTS)

    def test_default_lock_path_is_reserved(self):
        self.rejected([self.mounts("/var/lib/oslo-lock/x")],
                      "mounts itself")

    def test_configured_paths_replace_the_defaults(self):
        self.config.update({
            "conf.cinder.oslo_concurrency.lock_path": "/custom/lock",
            "conf.cinder.DEFAULT.backup_posix_path": "/custom/backup",
            "conf.cinder.coordination.backend_url": "file:///custom/coord"})
        for path in ("/custom/lock/x", "/custom/backup", "/custom/coord/x"):
            with self.subTest(path):
                self.config.pop(self.ARTIFACTS, None)
                self.rejected([self.mounts(path)],
                              "mounts itself")
        self.config.pop(self.ARTIFACTS)
        # The static default no longer applies once the user replaced it.
        self.check([self.mounts("/var/lib/oslo-lock/x")])

    def test_other_coordination_backends_reserve_nothing(self):
        self.config["conf.cinder.coordination.backend_url"] = \
            "memcached://memcached:11211"
        self.check([self.mounts("/opt/x")])

    def test_plugin_conversion_mount_is_reserved(self):
        self.rejected([self.mounts("/opt/conversion/x")],
                      "imageconversion", "/opt/conversion")

    def test_plugin_mounts_are_not_reserved_when_the_user_replaced_them(self):
        self.config[self.VOL_MOUNTS] = []
        self.check([self.mounts("/opt/conversion/x", targets=["volume"])])
        # cinder-backup still gets the plugin's mounts: its list is not replaced
        self.config.pop(self.ARTIFACTS)
        self.rejected([self.mounts("/opt/conversion/x", targets=["backup"])],
                      "cinder-backup", "/opt/conversion")

    def test_backup_mount_point_is_reserved_only_for_backup(self):
        self.config["conf.cinder.DEFAULT.backup_mount_point_base"] = \
            "/data/backup"
        self.rejected([self.mounts("/data/backup/x", targets=["backup"])],
                      "cinder-backup", "/data/backup")
        self.config.pop(self.ARTIFACTS)
        self.check([self.mounts("/data/backup/x", targets=["volume"])])

    def test_storage_ca_certificate_mounts_are_reserved(self):
        self.certs = ["/usr/lib/ssl/cert.pem"]
        self.rejected([self.mounts("/usr/lib/ssl/cert.pem")],
                      "/usr/lib/ssl/cert.pem")

    def test_certificate_path_is_free_when_the_plugin_does_not_mount_it(self):
        self.certs = ["/usr/lib/ssl/cert.pem"]
        self.cert_secret = False
        self.check([self.mounts("/usr/lib/ssl/cert.pem")])

    # -- PYTHONPATH --------------------------------------------------------

    def test_manual_pythonpath_string_is_composed(self):
        self.config["pod.env.cinder_volume.PYTHONPATH"] = "/opt/company/python"
        self.check([self.python()])

    def test_null_manual_pythonpath_is_accepted(self):
        self.config["pod.env.cinder_volume.PYTHONPATH"] = None
        self.check([self.python()])

    def test_unsupported_manual_pythonpath_types_are_rejected(self):
        for value in (["/a"], {"value": "/a"}, 5, True):
            with self.subTest(value):
                self.config.pop(self.ARTIFACTS, None)
                self.rejected(
                    [self.python()],
                    "pod.env.cinder_volume.PYTHONPATH", "expected a string",
                    "cinder-volume",
                    **{"pod.env.cinder_volume.PYTHONPATH": value})

    def test_backup_pythonpath_is_checked_for_backup(self):
        self.rejected(
            [self.python(targets=["backup"])],
            "pod.env.cinder_backup.PYTHONPATH", "cinder-backup",
            **{"pod.env.cinder_backup.PYTHONPATH": ["/a"]})

    def test_pythonpath_is_checked_only_where_artifacts_are_delivered(self):
        self.config["pod.env.cinder_backup.PYTHONPATH"] = ["/a"]
        self.check([self.python(targets=["volume"])])
        self.check([self.mounts("/opt/x", targets=["volume"])])
        self.rejected([self.python()], "pod.env.cinder_backup.PYTHONPATH",
                      "cinder-backup")

    def test_pythonpath_of_a_disabled_consumer_is_not_checked(self):
        self.config["pod.env.cinder_backup.PYTHONPATH"] = ["/a"]
        self.enabled[self.BACKUP] = False
        self.check([self.python()])

    def test_pythonpath_is_not_checked_without_artifacts(self):
        self.config["pod.env.cinder_volume.PYTHONPATH"] = ["/a"]
        self.check()
        self.check([])

    def test_other_environment_variables_are_not_validated(self):
        self.config["pod.env.cinder_volume.PATH"] = {"odd": ["x"]}
        self.config["pod.env.cinder_volume.LD_LIBRARY_PATH"] = ["/a"]
        self.check([self.python()])

    # -- warnings ----------------------------------------------------------

    def test_a_tag_warns_without_blocking(self):
        self.check([self.python(image="registry.local:9001/p/x:1.0",
                                name="driver")])
        warnings = self.warnings()
        self.assertEqual(1, len(warnings))
        self.assertIn("storage_conf.artifacts[0]", warnings[0])
        self.assertIn("[driver]", warnings[0])
        self.assertIn("no immutable digest", warnings[0])
        self.assertIn("registry.local:9001/p/x:1.0", warnings[0])

    def test_a_bare_reference_warns_too(self):
        self.check([self.mounts("/opt/x", image="registry.local:9001/p/x")])
        self.assertEqual(1, len(self.warnings()))

    def test_a_digest_does_not_warn(self):
        self.check([self.python(), self.mounts("/opt/x")])
        self.assertEqual([], self.warnings())

    def test_no_enabled_selected_consumer_warns(self):
        self.enabled = {self.VOLUME: False, self.BACKUP: False}
        self.check([self.python(name="driver")])
        warnings = self.warnings()
        self.assertEqual(1, len(warnings))
        self.assertIn("[driver]", warnings[0])
        self.assertIn("none of the selected consumers", warnings[0])
        self.assertIn("volume, backup", warnings[0])

    def test_one_enabled_consumer_is_enough(self):
        self.enabled = {self.VOLUME: True, self.BACKUP: False}
        self.check([self.python()])
        self.assertEqual([], self.warnings())

    def test_explicit_target_with_its_consumer_disabled_warns(self):
        self.enabled = {self.VOLUME: True, self.BACKUP: False}
        self.check([self.python(targets=["backup"])])
        warnings = self.warnings()
        self.assertEqual(1, len(warnings))
        self.assertIn("backup", warnings[0])

    def test_each_artifact_is_judged_by_its_own_targets(self):
        self.enabled = {self.VOLUME: True, self.BACKUP: False}
        self.check([self.python(targets=["volume"], name="vol"),
                    self.mounts("/opt/x", targets=["backup"], name="bak")])
        warnings = self.warnings()
        self.assertEqual(1, len(warnings))
        self.assertIn("[bak]", warnings[0])

    def test_structure_is_validated_even_when_nothing_is_enabled(self):
        self.enabled = {self.VOLUME: False, self.BACKUP: False}
        self.rejected([self.python(pythonPaths=[])], "pythonPaths")
        self.config.pop(self.ARTIFACTS)
        self.rejected([self.mounts("/opt/a", "/opt/a/b")], "overlap")

    # -- integration with _pre_apply_check ---------------------------------

    def run_pre_apply(self, storage_effect=None):
        """Run _pre_apply_check with every other check replaced."""
        order = []
        original = self.lifecycle._semantic_check_artifacts

        def artifact_check(dbapi, app):
            order.append('artifacts')
            return original(dbapi, app)

        def storage_check():
            order.append('storage')
            if storage_effect:
                raise storage_effect

        self._patch(self.lifecycle, '_semantic_check_artifacts',
                    side_effect=artifact_check)
        storage = self._patch(self.lifecycle, '_semantic_check_storage_backends',
                              side_effect=storage_check)
        for name in ('_semantic_check_dc_system_type',
                     '_semantic_check_vswitch_config',
                     '_semantic_check_datanetwork_config',
                     '_semantic_check_oidc_config',
                     '_semantic_check_netapp_san_storageclasses',
                     '_semantic_check_masakari_overrides'):
            self._patch(self.lifecycle, name)
        self._patch(lifecycle_openstack.utils.HostHelper,
                    'get_active_controller')
        self._patch(lifecycle_openstack.utils, 'is_host_simplex_controller',
                    return_value=False)
        try:
            self.lifecycle._pre_apply_check(mock.Mock(), self.app, mock.Mock())
        finally:
            self.order = order
            self.storage = storage

    def test_pre_apply_check_runs_the_artifact_check_first(self):
        self.config[self.ARTIFACTS] = [self.python()]
        self.run_pre_apply()
        self.assertEqual(['artifacts', 'storage'], self.order)

    def test_an_invalid_declaration_blocks_before_the_backend_checks(self):
        self.config[self.ARTIFACTS] = [self.python(pythonPaths=[])]
        self.assertRaises(exception.LifecycleSemanticCheckException,
                          self.run_pre_apply)
        self.storage.assert_not_called()

    def test_a_healthy_backend_cannot_downgrade_an_artifact_error(self):
        """The backend check passes (healthy), the artifact error still
        blocks, including for a backup-only declaration with no ESB entry."""
        self.config[self.ARTIFACTS] = [
            self.python(targets=["backup"], pythonPaths=["/abs"])]
        self.assertRaises(exception.LifecycleSemanticCheckException,
                          self.run_pre_apply)
        self.assertEqual(['artifacts'], self.order)

    def test_an_artifact_error_is_not_hidden_by_a_missing_backend(self):
        self.config[self.ARTIFACTS] = [self.python(pythonPaths=[])]
        message = self.raised(
            self.run_pre_apply,
            storage_effect=exception.LifecycleSemanticCheckException(
                "No storage backends available"))
        self.assertIn("pythonPaths", message)
        self.assertNotIn("No storage backends", message)

    def test_a_valid_backup_only_declaration_leaves_the_backend_check(self):
        self.config[self.ARTIFACTS] = [self.python(targets=["backup"])]
        message = self.raised(
            self.run_pre_apply,
            storage_effect=exception.LifecycleSemanticCheckException(
                "No storage backends available"))
        # Backend validation is separate and keeps its own result.
        self.assertIn("No storage backends", message)
        self.assertEqual(['artifacts', 'storage'], self.order)

    def test_without_artifacts_the_other_checks_are_unchanged(self):
        self.run_pre_apply()
        self.assertEqual(['artifacts', 'storage'], self.order)
        self.storage.assert_called_once_with()
        self.assertEqual([], self.warnings())


class MasakariOverridesCheckTest(base.TestCase):
    """The pre-apply check on the masakari user overrides."""

    def setUp(self):
        super(MasakariOverridesCheckTest, self).setUp()
        self.lifecycle = lifecycle_openstack.OpenstackAppLifecycleOperator()
        self.app = mock.Mock()
        self.app.name = 'stx-openstack'
        self.dbapi = mock.Mock()
        self.dbapi.ihost_get_list.return_value = [
            mock.Mock(hostname='controller-0'),
            mock.Mock(hostname='compute-0'),
        ]
        self.app.id = 7
        self.overrides = {}
        self.dbapi.helm_override_get.side_effect = self._override_row
        p = mock.patch(_LIFECYCLE_MOD + '.cutils.is_chart_enabled',
                       return_value=True)
        self.chart_enabled = p.start()
        self.addCleanup(p.stop)

    def _override_row(self, app_id, name, namespace):
        self.assertEqual(app_id, self.app.id)
        self.assertEqual(name, app_constants.HELM_CHART_MASAKARI)
        self.assertEqual(namespace, 'openstack')
        return mock.Mock(user_overrides=yaml.safe_dump(self.overrides)
                         if self.overrides else None)

    def _check(self, mode=LifecycleConstants.APP_LIFECYCLE_MODE_MANUAL):
        hook_info = mock.Mock(mode=mode)
        self.lifecycle._semantic_check_masakari_overrides(
            self.dbapi, self.app, hook_info)

    def _segments(self, **segments):
        self.overrides = {'bootstrap': {'structured': {'segments': segments}}}

    def _message(self, *keys):
        return ('Unsupported masakari user overrides: %s. Make failover '
                'segments with the openstack CLI' % ', '.join(keys))

    def _assert_rejected(self, *keys):
        """A manual apply fails with the full message."""
        err = self.assertRaises(exception.LifecycleSemanticCheckException,
                                self._check)
        self.assertIn(self._message(*keys), str(err))

    def _assert_logged(self, *keys):
        """An automatic re-apply only logs the same message."""
        with mock.patch(_LIFECYCLE_MOD + '.LOG') as log:
            self._check(LifecycleConstants.APP_LIFECYCLE_MODE_AUTO)
        log.error.assert_called_once()
        self.assertIn(self._message(*keys), log.error.call_args[0][0])

    def test_no_overrides(self):
        self._check()

    def test_chart_disabled(self):
        self.chart_enabled.return_value = False
        self.overrides = {'bootstrap': {'script': 'echo hi'}}
        self._check()
        self.dbapi.helm_override_get.assert_not_called()

    def test_no_override_row(self):
        self.dbapi.helm_override_get.side_effect = (
            exception.HelmOverrideNotFound(name='masakari',
                                           namespace='openstack'))
        self._check()

    def test_reads_the_app_being_applied(self):
        """The row read is the one of the app passed in, not a lookup."""
        self.overrides = {'bootstrap': {'script': 'echo hi'}}
        with mock.patch(_LIFECYCLE_MOD + '.app_utils') as app_utils:
            self._assert_rejected('bootstrap.script')
        app_utils.find_openstack_app.assert_not_called()
        app_utils._get_value_from_application.assert_not_called()

    def test_overrides_not_a_map(self):
        self.dbapi.helm_override_get.side_effect = None
        self.dbapi.helm_override_get.return_value = mock.Mock(
            user_overrides='- a list')
        self._check()

    def test_opt_out_and_exclude_hosts(self):
        self._segments(stx_compute={'enabled': False,
                                    'exclude_hosts': ['compute-0']})
        with mock.patch(_LIFECYCLE_MOD + '.LOG') as log:
            self._check()
            log.warning.assert_not_called()

    def test_exclude_unknown_host_warns(self):
        self._segments(stx_compute={'exclude_hosts': ['compute-0', 'compute-7']})
        with mock.patch(_LIFECYCLE_MOD + '.LOG') as log:
            self._check()
            log.warning.assert_called_once()
            self.assertIn('compute-7', log.warning.call_args[0][1])

    def test_exclude_hosts_not_a_list(self):
        self._segments(stx_compute={'exclude_hosts': 'compute-0'})
        self.assertRaisesRegex(
            exception.LifecycleSemanticCheckException,
            'exclude_hosts must be a list of host names', self._check)

    def test_other_segment_manual(self):
        self._segments(rack_a={'hosts': ['compute-0']})
        self._assert_rejected('bootstrap.structured.segments.rack_a')

    def test_other_segment_auto(self):
        self._segments(rack_a={'hosts': ['compute-0']})
        self._assert_logged('bootstrap.structured.segments.rack_a')

    def test_stx_compute_hosts_manual(self):
        self._segments(stx_compute={'hosts': ['compute-0'],
                                    'recovery_method': 'reserved_host'})
        self._assert_rejected(
            'bootstrap.structured.segments.stx_compute.hosts',
            'bootstrap.structured.segments.stx_compute.recovery_method')

    def test_stx_compute_hosts_auto(self):
        self._segments(stx_compute={'hosts': ['compute-0'],
                                    'recovery_method': 'reserved_host'})
        self._assert_logged(
            'bootstrap.structured.segments.stx_compute.hosts',
            'bootstrap.structured.segments.stx_compute.recovery_method')

    def test_bootstrap_script_and_enabled_manual(self):
        self.overrides = {'bootstrap': {'script': 'echo hi', 'enabled': False}}
        self._assert_rejected('bootstrap.script', 'bootstrap.enabled')

    def test_bootstrap_script_and_enabled_auto(self):
        self.overrides = {'bootstrap': {'script': 'echo hi', 'enabled': False}}
        self._assert_logged('bootstrap.script', 'bootstrap.enabled')

    def test_job_bootstrap_manual(self):
        self.overrides = {'manifests': {'job_bootstrap': False}}
        self._assert_rejected('manifests.job_bootstrap')

    def test_job_bootstrap_auto(self):
        self.overrides = {'manifests': {'job_bootstrap': False}}
        self._assert_logged('manifests.job_bootstrap')

    def test_bootstrap_not_a_map_manual(self):
        self.overrides = {'bootstrap': 'off'}
        self._assert_rejected('bootstrap')

    def test_structured_not_a_map_manual(self):
        self.overrides = {'bootstrap': {'structured': 'foo'}}
        self._assert_rejected('bootstrap.structured')

    def test_structured_not_a_map_auto(self):
        self.overrides = {'bootstrap': {'structured': 'foo'}}
        self._assert_logged('bootstrap.structured')

    def test_bootstrap_not_a_map_auto(self):
        self.overrides = {'bootstrap': 'off'}
        self._assert_logged('bootstrap')

    def test_job_bootstrap_null(self):
        self.overrides = {'manifests': {'job_bootstrap': None}}
        self._assert_rejected('manifests.job_bootstrap')

    def test_bootstrap_null(self):
        self.overrides = {'bootstrap': None}
        self._assert_rejected('bootstrap')

    def test_structured_null(self):
        self.overrides = {'bootstrap': {'structured': None}}
        self._assert_rejected('bootstrap.structured')

    def test_segments_null(self):
        self.overrides = {'bootstrap': {'structured': {'segments': None}}}
        self._assert_rejected('bootstrap.structured.segments')

    def test_exclude_hosts_null(self):
        """exclude_hosts has no chart default, so null is the same as unset."""
        self._segments(stx_compute={'exclude_hosts': None})
        self._check()

    @mock.patch(_LIFECYCLE_MOD + '.utils.HostHelper.get_active_controller')
    @mock.patch(_LIFECYCLE_MOD + '.utils.is_host_simplex_controller',
                return_value=False)
    def test_called_from_pre_apply_check(self, *_):
        for name in ('_semantic_check_dc_system_type',
                     '_semantic_check_artifacts',
                     '_semantic_check_storage_backends',
                     '_semantic_check_vswitch_config',
                     '_semantic_check_datanetwork_config',
                     '_semantic_check_oidc_config',
                     '_semantic_check_netapp_san_storageclasses'):
            p = mock.patch.object(self.lifecycle, name)
            p.start()
            self.addCleanup(p.stop)
        conductor = mock.Mock(dbapi=self.dbapi)
        hook_info = mock.Mock(mode=LifecycleConstants.APP_LIFECYCLE_MODE_MANUAL)
        with mock.patch.object(self.lifecycle,
                               '_semantic_check_masakari_overrides') as check:
            self.lifecycle._pre_apply_check(conductor, self.app, hook_info)
        check.assert_called_once_with(self.dbapi, self.app, hook_info)

    def _update_hook(self, from_app=True):
        hook_info = LifecycleHookInfo()
        hook_info.init(LifecycleConstants.APP_LIFECYCLE_MODE_MANUAL,
                       LifecycleConstants.APP_LIFECYCLE_TYPE_SEMANTIC_CHECK,
                       LifecycleConstants.APP_LIFECYCLE_TIMING_PRE,
                       constants.APP_UPDATE_OP)
        if from_app:
            hook_info[LifecycleConstants.EXTRA][
                LifecycleConstants.FROM_APP] = True
        return hook_info

    def _update(self, hook_info, conductor=True):
        if conductor:
            conductor = mock.Mock(dbapi=self.dbapi)
        else:
            conductor = None
        with mock.patch.object(lifecycle_openstack.base.AppLifecycleOperator,
                               'app_lifecycle_actions') as base_actions:
            self.lifecycle.app_lifecycle_actions(
                None, conductor, mock.Mock(), self.app, hook_info)
        return base_actions

    def test_update_rejects_the_old_app_overrides(self):
        """application-update checks what it would carry over."""
        self.overrides = {'bootstrap': {'script': 'echo hi'}}
        err = self.assertRaises(exception.LifecycleSemanticCheckException,
                                self._update, self._update_hook())
        self.assertIn(self._message('bootstrap.script'), str(err))

    def test_update_checks_a_disabled_chart_too(self):
        """The new version can turn the chart on, so disabled is checked."""
        self.chart_enabled.return_value = False
        self.overrides = {'bootstrap': {'script': 'echo hi'}}
        self.assertRaises(exception.LifecycleSemanticCheckException,
                          self._update, self._update_hook())

    def test_update_with_supported_overrides_goes_on(self):
        self._segments(stx_compute={'exclude_hosts': ['compute-0']})
        base_actions = self._update(self._update_hook())
        self.dbapi.helm_override_get.assert_called_once()
        # The update check is handled here, as for apply and remove.
        base_actions.assert_not_called()

    def test_update_check_of_the_new_app_is_not_this_one(self):
        """The conductor's TO_APP check runs before overrides are copied."""
        self.overrides = {'bootstrap': {'script': 'echo hi'}}
        hook_info = self._update_hook(from_app=False)
        hook_info[LifecycleConstants.EXTRA][LifecycleConstants.TO_APP] = True
        self._update(hook_info, conductor=False)
        self.dbapi.helm_override_get.assert_not_called()

    def test_apply_still_skips_a_disabled_chart(self):
        self.chart_enabled.return_value = False
        self.overrides = {'bootstrap': {'script': 'echo hi'}}
        self._check()
        self.dbapi.helm_override_get.assert_not_called()
