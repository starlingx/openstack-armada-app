#
# Copyright (c) 2022-2026 Wind River Systems, Inc.
#
# SPDX-License-Identifier: Apache-2.0
#

import contextlib
from http import HTTPStatus
import json
import os
import subprocess
import tempfile
import types

from kubernetes.client.rest import ApiException as KubeApiException
import mock
from oslo_serialization import base64
from sysinv.common import constants
from sysinv.common import exception
from sysinv.common import kubernetes
from sysinv.tests.db import base as dbbase
from urllib3.exceptions import MaxRetryError
import yaml

from k8sapp_openstack import utils as app_utils
from k8sapp_openstack.common import constants as app_constants


def _snapshot_json(app_id=None, version='2.0-0'):
    """kubectl get -o json output of a MariaDB pre-update snapshot."""
    metadata = {'name': 'test-snapshot',
                'creationTimestamp': '2026-12-16T02:53:21Z'}
    if app_id is not None:
        metadata['annotations'] = {
            app_constants.MARIADB_SNAPSHOT_UPDATE_APP_ID_ANNOTATION:
                str(app_id),
            app_constants.MARIADB_SNAPSHOT_UPDATE_APP_VERSION_ANNOTATION:
                version,
        }
    return json.dumps({'metadata': metadata})


class UtilsTest(dbbase.ControllerHostTestCase):
    def setUp(self):
        super(UtilsTest, self).setUp()

    @mock.patch('k8sapp_openstack.utils.is_openstack_https_ready', return_value=True)
    def test_is_openstack_https_ready_true(self, *_):
        self.assertTrue(app_utils.is_openstack_https_ready())

    @mock.patch('k8sapp_openstack.utils.is_openstack_https_ready', return_value=False)
    def test_is_openstack_https_ready_false(self, *_):
        self.assertFalse(app_utils.is_openstack_https_ready())

    @staticmethod
    def _get_mock_host_list(hosts: list):
        mock_hosts = []
        for host in hosts:
            mock_host = mock.MagicMock()
            for key, value in host.items():
                setattr(mock_host, key, value)
            mock_hosts.append(mock_host)
        return mock_hosts

    @staticmethod
    def _get_mock_label_list(labels_by_host: dict):
        mock_labels = []
        for host_id, labels in labels_by_host.items():
            for key, value in labels.items():
                mock_label = mock.MagicMock()
                mock_label.host_id = host_id
                mock_label.label_key = key
                mock_label.label_value = value
                mock_labels.append(mock_label)
        return mock_labels

    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value=app_constants.VSWITCH_LABEL_NONE)
    @mock.patch('sysinv.db.api.get_instance')
    def test_is_openvswitch_enabled_true(self, mock_dbapi_get_instance, *_):
        """Test is_openvswitch_enabled returns True when openvswitch
        is enabled.
        """
        mock_hosts = self._get_mock_host_list([
            {
                "id": 1,
                "invprovision": constants.PROVISIONED,
                "ihost_action": constants.UNLOCK_ACTION,
                "subfunctions": constants.WORKER,
            }
        ])

        mock_labels = self._get_mock_label_list({
            1: {
                'openstack-compute-node': 'enabled',
                'openvswitch': 'enabled',
            }
        })

        db_instance = mock_dbapi_get_instance.return_value
        db_instance.ihost_get_list.return_value = mock_hosts
        db_instance.label_get_all.return_value = mock_labels

        result = app_utils.is_openvswitch_enabled()
        self.assertTrue(result)

    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value=app_constants.VSWITCH_LABEL_NONE)
    @mock.patch('sysinv.db.api.get_instance')
    def test_is_openvswitch_enabled_false(self, mock_dbapi_get_instance, *_):
        """Test is_openvswitch_enabled returns False when openvswitch
        is not enabled.
        """
        mock_hosts = self._get_mock_host_list([
            {
                "id": 1,
                "invprovision": constants.PROVISIONED,
                "ihost_action": constants.UNLOCK_ACTION,
                "subfunctions": constants.WORKER,
            }
        ])

        mock_labels = self._get_mock_label_list({
            1: {
                'openstack-compute-node': 'enabled',
                "fake_label": "fake_value",
            }
        })

        db_instance = mock_dbapi_get_instance.return_value
        db_instance.ihost_get_list.return_value = mock_hosts
        db_instance.label_get_all.return_value = mock_labels

        result = app_utils.is_openvswitch_enabled()
        self.assertFalse(result)

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response',
                return_value="89bd29e9-c505-4170-a097-04dc8e43c897")
    def test_get_ceph_fsid(self, mock_send_cmd):
        """Test get_ceph_fsid happy path
        """
        result = app_utils.get_ceph_fsid()
        self.assertEqual(result, '89bd29e9-c505-4170-a097-04dc8e43c897')
        mock_send_cmd.assert_called_with(['ceph', 'fsid'], timeout=30)

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response',
                return_value="89bd29e9")
    def test_get_ceph_fsid_invalid_pattern(self, mock_send_cmd):
        """Test get_ceph_fsid for fsid not following the expected pattern
        """
        result = app_utils.get_ceph_fsid()
        self.assertEqual(result, None)
        mock_send_cmd.assert_called_with(['ceph', 'fsid'], timeout=30)

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response',
                return_value="")
    def test_get_ceph_fsid_unavailable(self, mock_send_cmd):
        """Test get_ceph_fsid for fsid unavailable
        """
        result = app_utils.get_ceph_fsid()
        self.assertEqual(result, None)
        mock_send_cmd.assert_called_with(['ceph', 'fsid'], timeout=30)

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response',
                side_effect=Exception())
    def test_get_ceph_fsid_cmd_failure(self, mock_send_cmd):
        """Test get_ceph_fsid for command failure
        """
        result = app_utils.get_ceph_fsid()
        self.assertEqual(result, None)
        mock_send_cmd.assert_called_with(['ceph', 'fsid'], timeout=30)

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response',
                side_effect=subprocess.TimeoutExpired(cmd=['ceph', 'fsid'],
                                                      timeout=30))
    def test_get_ceph_fsid_timeout(self, mock_send_cmd):
        """Test get_ceph_fsid returns None when the CLI times out.
        This covers the case when the ceph cluster is unreachable
        (e.g. rook-ceph in apply-failed state).
        """
        result = app_utils.get_ceph_fsid()
        self.assertEqual(result, None)
        mock_send_cmd.assert_called_with(['ceph', 'fsid'], timeout=30)

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    def test_get_ceph_fsid_eventlet_timeout(self, mock_send_cmd):
        """Test get_ceph_fsid handles a TimeoutExpired whose class
        identity differs from subprocess.TimeoutExpired, as raised by
        eventlet.green.subprocess.run(). The generic handler must detect
        it by class name and still return None.
        """
        class _EventletTimeoutExpired(Exception):
            pass
        _EventletTimeoutExpired.__name__ = 'TimeoutExpired'
        mock_send_cmd.side_effect = _EventletTimeoutExpired()
        result = app_utils.get_ceph_fsid()
        self.assertEqual(result, None)
        mock_send_cmd.assert_called_with(['ceph', 'fsid'], timeout=30)

    @mock.patch('k8sapp_openstack.utils.subprocess.run')
    def test_send_cmd_read_response_passes_timeout(self, mock_run):
        """Test that send_cmd_read_response passes the timeout parameter
        to subprocess.run correctly.
        """
        mock_process = mock.MagicMock()
        mock_process.stdout = "output"
        mock_process.stderr = ""
        mock_process.returncode = 0
        mock_run.return_value = mock_process

        app_utils.send_cmd_read_response(["echo", "hello"], timeout=30)

        mock_run.assert_called_once_with(
            args=["echo", "hello"],
            capture_output=True,
            text=True,
            shell=False,
            timeout=30
        )

    @mock.patch('k8sapp_openstack.utils.subprocess.run')
    def test_send_cmd_read_response_no_timeout_by_default(self, mock_run):
        """Test that send_cmd_read_response passes None timeout by default,
        preserving existing behavior for all other callers.
        """
        mock_process = mock.MagicMock()
        mock_process.stdout = "output"
        mock_process.stderr = ""
        mock_process.returncode = 0
        mock_run.return_value = mock_process

        app_utils.send_cmd_read_response(["echo", "hello"])

        mock_run.assert_called_once_with(
            args=["echo", "hello"],
            capture_output=True,
            text=True,
            shell=False,
            timeout=None
        )

    @mock.patch('sysinv.db.api.get_instance')
    def test_is_rook_backend_available(self, mock_dbapi_get_instance):
        """Test is_rook_backend_available for rook ceph configured and applied
        """
        mock_backend_list = [mock.MagicMock()]
        mock_backend_list[0].state = constants.SB_STATE_CONFIGURED
        mock_backend_list[0].task = constants.APP_APPLY_SUCCESS
        db_instance = mock_dbapi_get_instance.return_value
        db_instance.storage_backend_get_list_by_type.return_value = mock_backend_list

        result, message = app_utils.is_ceph_backend_available(
            ceph_type=constants.SB_TYPE_CEPH_ROOK
        )
        self.assertEqual(result, True)
        self.assertEqual(message, "")
        db_instance.storage_backend_get_list_by_type.assert_called_once_with(
            backend_type=constants.SB_TYPE_CEPH_ROOK
        )

    @mock.patch('sysinv.db.api.get_instance')
    def test_is_rook_backend_available_not_applied(self,
                                                   mock_dbapi_get_instance):
        """Test is_rook_backend_available for rook ceph not successfully applied
        """
        mock_backend_list = [mock.MagicMock()]
        mock_backend_list[0].state = constants.SB_STATE_CONFIGURED
        mock_backend_list[0].task = constants.APP_APPLY_FAILURE
        db_instance = mock_dbapi_get_instance.return_value
        db_instance.storage_backend_get_list_by_type.return_value = mock_backend_list

        result, message = app_utils.is_ceph_backend_available(
            ceph_type=constants.SB_TYPE_CEPH_ROOK
        )
        self.assertEqual(result, False)
        self.assertEqual(message, app_constants.CEPH_BACKEND_NOT_CONFIGURED)
        db_instance.storage_backend_get_list_by_type.assert_called_once_with(
            backend_type=constants.SB_TYPE_CEPH_ROOK
        )

    @mock.patch('sysinv.db.api.get_instance')
    def test_is_rook_backend_available_not_configured(self,
                                                      mock_dbapi_get_instance):
        """Test is_rook_backend_available for rook ceph not configured
        """
        mock_backend_list = [mock.MagicMock()]
        mock_backend_list[0].state = constants.SB_STATE_CONFIGURING
        mock_backend_list[0].task = constants.APP_APPLY_SUCCESS
        db_instance = mock_dbapi_get_instance.return_value
        db_instance.storage_backend_get_list_by_type.return_value = mock_backend_list

        result, message = app_utils.is_ceph_backend_available(
            ceph_type=constants.SB_TYPE_CEPH_ROOK
        )
        self.assertEqual(result, False)
        self.assertEqual(message, app_constants.CEPH_BACKEND_NOT_CONFIGURED)
        db_instance.storage_backend_get_list_by_type.assert_called_once_with(
            backend_type=constants.SB_TYPE_CEPH_ROOK
        )

    @mock.patch('sysinv.db.api.get_instance', return_value=None)
    def test_is_rook_backend_available_none_db(self, mock_dbapi_get_instance):
        """Test is_rook_backend_available for dbapi failure
        """
        result, message = app_utils.is_ceph_backend_available(
            ceph_type=constants.SB_TYPE_CEPH_ROOK
        )
        self.assertEqual(result, False)
        self.assertEqual(message, app_constants.DB_API_NOT_AVAILABLE)
        mock_dbapi_get_instance.assert_called_once_with()

    @mock.patch('sysinv.db.api.get_instance')
    def test_is_rook_backend_available_empty(self, mock_dbapi_get_instance):
        """Test is_rook_backend_available for empty list of rook ceph backends
        """
        mock_backend_list = []
        db_instance = mock_dbapi_get_instance.return_value
        db_instance.storage_backend_get_list_by_type.return_value = mock_backend_list

        result, message = app_utils.is_ceph_backend_available(
            ceph_type=constants.SB_TYPE_CEPH_ROOK
        )
        self.assertEqual(result, False)
        self.assertEqual(message, f"No {constants.SB_TYPE_CEPH_ROOK} backend available")
        db_instance.storage_backend_get_list_by_type.assert_called_once_with(
            backend_type=constants.SB_TYPE_CEPH_ROOK
        )

    @mock.patch('cephclient.wrapper.CephWrapper')
    @mock.patch('sysinv.common.kubernetes.KubeOperator')
    def test_is_rook_ceph_api_available(
        self,
        mock_kube_operator,
        mock_ceph_wrapper
    ):
        """Test is_rook_backend_available for rook api pod in Running state
        """
        # Mocks for Rook Ceph pods checking
        mock_pod_list = [mock.MagicMock()]
        mock_pod_list[0].metadata.name = \
            f'{app_constants.CEPH_ROOK_MANAGER_APP}-a-74cf47c859-8cgsx'
        kube_operator_instance = mock_kube_operator.return_value
        kube_operator_instance.kube_get_pods_by_selector.return_value = mock_pod_list

        # Mocks for Rook Ceph API request
        mock_fsid = '89bd29e9-c505-4170-a097-04dc8e43c897'
        mock_response = mock.MagicMock()
        mock_response.ok = True
        ceph_instance = mock_ceph_wrapper.return_value
        ceph_instance.fsid.return_value = mock_response, mock_fsid

        result = app_utils.is_rook_ceph_api_available()

        # Ensures that the final result is as expected
        self.assertEqual(result, True)
        # Ensures that rook ceph pods were checked
        kube_operator_instance.kube_get_pods_by_selector.assert_called_once_with(
            app_constants.HELM_NS_ROOK_CEPH,
            f"app={app_constants.CEPH_ROOK_MANAGER_APP}",
            app_constants.POD_SELECTOR_RUNNING
        )
        # Ensures that API responsiveness was checked
        ceph_instance.fsid.assert_called()

    @mock.patch('cephclient.wrapper.CephWrapper')
    @mock.patch('sysinv.common.kubernetes.KubeOperator')
    def test_is_rook_ceph_api_available_not_responding(
        self,
        mock_kube_operator,
        mock_ceph_wrapper
    ):
        """Test is_rook_backend_available for rook api pod running but not
        responding
        """
        # Mocks for Rook Ceph pods checking
        mock_pod_list = [mock.MagicMock()]
        mock_pod_list[0].metadata.name = \
            f'{app_constants.CEPH_ROOK_MANAGER_APP}-a-74cf47c859-8cgsx'
        kube_operator_instance = mock_kube_operator.return_value
        kube_operator_instance.kube_get_pods_by_selector.return_value = mock_pod_list

        # Mocks for Rook Ceph API request
        mock_response = mock.MagicMock()
        mock_response.ok = False
        ceph_instance = mock_ceph_wrapper.return_value
        ceph_instance.fsid.side_effect = Exception()

        result = app_utils.is_rook_ceph_api_available()

        # Ensures that the final result is as expected
        self.assertEqual(result, False)
        # Ensures that rook ceph pods were checked
        kube_operator_instance.kube_get_pods_by_selector.assert_called_once_with(
            app_constants.HELM_NS_ROOK_CEPH,
            f"app={app_constants.CEPH_ROOK_MANAGER_APP}",
            app_constants.POD_SELECTOR_RUNNING
        )
        # Ensures that API responsiveness was checked
        ceph_instance.fsid.assert_called()

    @mock.patch('sysinv.common.kubernetes.KubeOperator')
    def test_is_rook_ceph_api_available_not_running(self, mock_kube_operator):
        """Test is_rook_backend_available for rook api pod not in Running state
        """
        mock_pod_list = []
        kube_operator_instance = mock_kube_operator.return_value
        kube_operator_instance.kube_get_pods_by_selector.return_value = mock_pod_list
        result = app_utils.is_rook_ceph_api_available()
        self.assertEqual(result, False)
        kube_operator_instance.kube_get_pods_by_selector.assert_called_once_with(
            app_constants.HELM_NS_ROOK_CEPH,
            f"app={app_constants.CEPH_ROOK_MANAGER_APP}",
            app_constants.POD_SELECTOR_RUNNING
        )

    @mock.patch('os.listdir', return_value=['1.0.0', '2.0.0', '3.0.0'])
    def test_get_app_version_list(self, mock_listdir):
        """Test get_app_version_list returns the correct list of versions."""
        base_dir = '/fake/base/dir'
        app_name = 'fake_app'
        expected_versions = ['1.0.0', '2.0.0', '3.0.0']
        result = app_utils.get_app_version_list(base_dir, app_name)
        self.assertEqual(result, expected_versions)
        mock_listdir.assert_called_once_with(os.path.join(base_dir, app_name))

    @mock.patch('builtins.open', new_callable=mock.mock_open, read_data='{"download_images": ["image1", "image2"]}')
    @mock.patch('yaml.safe_load', return_value={"download_images": ["image1", "image2"]})
    def test_get_image_list(self, mock_yaml_load, mock_open):
        """Test get_image_list returns the correct list of images."""
        image_dir = '/fake/image/dir'
        expected_images = ["image1", "image2"]
        result = app_utils.get_image_list(image_dir)
        self.assertEqual(result, expected_images)
        mock_open.assert_called_once_with(image_dir, 'r', encoding='utf-8')
        mock_yaml_load.assert_called_once()

    @mock.patch('k8sapp_openstack.utils.get_image_list', side_effect=[
        ["image1", "image2"],
        ["image1", "image2", "image3"],
        ["image1", "image4"]
    ])
    def test_get_residual_images(self, mock_get_image_list):
        """Test get_residual_images returns the correct list of residual images."""
        image_file_dir = '/fake/image/dir'
        app_version = '2.0.0'
        app_version_list = ['1.0.0', '2.0.0', '3.0.0']
        expected_residual_images = ["image3", "image4"]
        result = app_utils.get_residual_images(image_file_dir, app_version, app_version_list)
        self.assertEqual(set(result), set(expected_residual_images))

    @mock.patch('k8sapp_openstack.utils.list_crictl_images', return_value={
        "images": [
            {"repoTags": ["image1"], "id": "id1"},
            {"repoTags": ["image2"], "id": "id2"}
        ]
    })
    @mock.patch('k8sapp_openstack.utils.subprocess.run')
    def test_delete_residual_images(self, mock_subprocess_run, mock_list_crictl_images):
        """Test delete_residual_images removes the correct images."""
        image_list = ["image1", "image3"]
        mock_subprocess_run.return_value = mock.Mock()
        app_utils.delete_residual_images(image_list)
        mock_list_crictl_images.assert_called_once()
        mock_subprocess_run.assert_called_once_with(
            args=["bash", "-c", "source /etc/platform/openrc && crictl rmi id1"],
            capture_output=True,
            text=True,
            shell=False
        )

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response', return_value="controller-0\ncontroller-1")
    def test_get_number_of_controllers(self, mock_send_cmd):
        """Test get_number_of_controllers returns the correct count."""
        result = app_utils.get_number_of_controllers()
        self.assertEqual(result, 2)
        mock_send_cmd.assert_called_once()

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    @mock.patch('builtins.open', new_callable=mock.mock_open)
    @mock.patch('json.dump')
    def test_check_and_create_rook_ceph_snapshot_class(self, mock_json_dump, mock_open, mock_send_cmd):
        """Test check_and_create_rook_ceph_snapshot_class creates the snapshot class if not present."""
        mock_send_cmd.side_effect = [Exception("Not found"), None]
        snapshot_class = "test-snapshot-class"
        path = "/tmp"
        app_utils.check_and_create_rook_ceph_snapshot_class(snapshot_class, path)
        mock_send_cmd.assert_any_call([
            "kubectl", "--kubeconfig", mock.ANY,
            "-n", mock.ANY,
            "get", "volumesnapshotclasses.snapshot.storage.k8s.io", snapshot_class
        ])
        mock_open.assert_called_once_with(f"{path}/{snapshot_class}-class.json", "w")
        mock_json_dump.assert_called_once()

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    @mock.patch('builtins.open', new_callable=mock.mock_open)
    @mock.patch('json.dump')
    def test_create_pvc_snapshot(self, mock_json_dump, mock_open, mock_send_cmd):
        """Test create_pvc_snapshot creates the snapshot correctly."""
        snapshot_name = "test-snapshot"
        pvc_name = "test-pvc"
        snapshot_class = "test-snapshot-class"
        path = "/tmp"
        app_utils.create_pvc_snapshot(snapshot_name, pvc_name, snapshot_class, path)
        mock_send_cmd.assert_any_call([
            "kubectl", "--kubeconfig", mock.ANY,
            "create", "-f", f"{path}/{pvc_name}-snapshot.json"
        ])
        mock_open.assert_called_once_with(f"{path}/{pvc_name}-snapshot.json", "w")
        mock_json_dump.assert_called_once()

    @mock.patch('os.remove')
    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    @mock.patch('builtins.open', new_callable=mock.mock_open)
    @mock.patch('json.dump')
    def test_restore_pvc_snapshot(self, mock_json_dump, mock_open, mock_send_cmd,
                                  mock_os_remove):
        """Test restore_pvc_snapshot restores the snapshot correctly.

        Scale-up is no longer performed here (the caller scales once after all
        PVCs are restored), so restore issues: snapshot-exists check, scale-0,
        get-pvc, delete-pvc, create-pvc (5 commands, no trailing scale-up)."""
        snapshot_name = "test-snapshot"
        pvc_name = "test-pvc"
        statefulset_name = "test-sts"
        path = "/tmp"
        mock_send_cmd.side_effect = [
            _snapshot_json(7), None, "10Gi test-storage-class", None, None
        ]
        result = app_utils.restore_pvc_snapshot(
            snapshot_name, pvc_name, statefulset_name, path,
            update_app_id=7)
        # A successful restore returns RESTORED so the caller knows to scale up.
        self.assertEqual(result, app_constants.RestoreResult.RESTORED)
        mock_send_cmd.assert_any_call([
            "kubectl", "--kubeconfig", mock.ANY,
            "create", "-f", f"{path}/{pvc_name}-snapshot-to-apply.json"
        ])
        # restore_pvc_snapshot still scales the StatefulSet down to 0 before
        # swapping the PVC, but must not scale it back up: the caller scales
        # once, after all PVCs are restored. So the only scale command issued
        # here is "--replicas=0"; there is no scale-up.
        scale_cmds = [
            c.args[0] for c in mock_send_cmd.call_args_list
            if c.args and isinstance(c.args[0], list) and "scale" in c.args[0]
        ]
        self.assertEqual(scale_cmds, [[
            "kubectl", "--kubeconfig", mock.ANY,
            "-n", mock.ANY,
            "scale", "sts", statefulset_name, "--replicas=0"
        ]])
        mock_open.assert_called_once_with(f"{path}/{pvc_name}-snapshot-to-apply.json", "w")
        mock_json_dump.assert_called_once()

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    def test_restore_pvc_snapshot_not_found(self, mock_send_cmd):
        """If the snapshot does not exist, the existence check raises before
        the StatefulSet is scaled down, so it returns NOT_FOUND and issues no
        scale command."""
        # The snapshot-exists check fails.
        mock_send_cmd.side_effect = Exception("snapshot not found")
        result = app_utils.restore_pvc_snapshot(
            "missing-snap", "test-pvc", "test-sts", "/tmp", update_app_id=7)
        self.assertEqual(result, app_constants.RestoreResult.NOT_FOUND)
        # No scale-to-0 (or any other command) beyond the existence check.
        scale_cmds = [
            c.args[0] for c in mock_send_cmd.call_args_list
            if c.args and isinstance(c.args[0], list) and "scale" in c.args[0]
        ]
        self.assertEqual(scale_cmds, [])

    @mock.patch('os.remove')
    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    def test_restore_pvc_snapshot_failed_after_scaledown(
            self, mock_send_cmd, mock_os_remove):
        """If the snapshot exists (scale-to-0 done) but a later step fails,
        it returns FAILED_AFTER_SCALEDOWN so the caller still scales back up."""
        # 1) existence check OK, 2) scale-to-0 OK, 3) get-pvc raises.
        mock_send_cmd.side_effect = [
            _snapshot_json(7), None, Exception("get pvc failed")]
        result = app_utils.restore_pvc_snapshot(
            "test-snap", "test-pvc", "test-sts", "/tmp", update_app_id=7)
        self.assertEqual(
            result, app_constants.RestoreResult.FAILED_AFTER_SCALEDOWN)
        # The StatefulSet was scaled to 0 before the failure.
        scale_cmds = [
            c.args[0] for c in mock_send_cmd.call_args_list
            if c.args and isinstance(c.args[0], list) and "scale" in c.args[0]
        ]
        self.assertEqual(scale_cmds, [[
            "kubectl", "--kubeconfig", mock.ANY,
            "-n", mock.ANY,
            "scale", "sts", "test-sts", "--replicas=0"
        ]])

    @mock.patch('k8sapp_openstack.utils.dbapi')
    def test_get_num_provisioned_controllers(self, mock_dbapi):
        """Returns the raw provisioned-controller count (0 possible); the
        floor is applied by callers, not here."""
        db = mock_dbapi.get_instance.return_value
        db.count_hosts_matching_criteria.return_value = 2
        self.assertEqual(app_utils.get_num_provisioned_controllers(), 2)

        db.count_hosts_matching_criteria.return_value = 1
        self.assertEqual(app_utils.get_num_provisioned_controllers(), 1)

        # No floor here - returns 0 when no controllers match.
        db.count_hosts_matching_criteria.return_value = 0
        self.assertEqual(app_utils.get_num_provisioned_controllers(), 0)

        # On DB error, returns 0 rather than crashing.
        db.count_hosts_matching_criteria.side_effect = Exception("db down")
        self.assertEqual(app_utils.get_num_provisioned_controllers(), 0)

        # If dbapi.get_instance() returns None, returns 0 rather than raising.
        mock_dbapi.get_instance.return_value = None
        self.assertEqual(app_utils.get_num_provisioned_controllers(), 0)

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    def test_scale_statefulset(self, mock_send_cmd):
        """Test scale_statefulset issues a single scale command."""
        app_utils.scale_statefulset("mariadb-server", 2)
        mock_send_cmd.assert_called_once_with([
            "kubectl", "--kubeconfig", mock.ANY,
            "-n", mock.ANY,
            "scale", "sts", "mariadb-server", "--replicas=2"
        ])

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    def test_restore_pvc_snapshot_other_update_not_restored(
            self, mock_send_cmd):
        """A snapshot taken by another update (another app id) or by code
        that did not annotate it is not restored: NOT_FOUND, and nothing but
        the lookup is run, so MariaDB is left untouched."""
        for snapshot in (_snapshot_json(6), _snapshot_json(None)):
            mock_send_cmd.reset_mock()
            mock_send_cmd.side_effect = [snapshot]
            result = app_utils.restore_pvc_snapshot(
                "test-snap", "test-pvc", "test-sts", "/tmp",
                update_app_id=7)
            self.assertEqual(result, app_constants.RestoreResult.NOT_FOUND)
            mock_send_cmd.assert_called_once_with([
                "kubectl", "--kubeconfig", mock.ANY,
                "-n", mock.ANY,
                "get", "volumesnapshots.snapshot.storage.k8s.io",
                "test-snap", "-o", "json"
            ], log=False)

    @mock.patch('os.remove')
    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    @mock.patch('builtins.open', new_callable=mock.mock_open)
    @mock.patch('json.dump')
    def test_create_pvc_snapshot_annotations(self, mock_json_dump, mock_open,
                                             mock_send_cmd, mock_os_remove):
        """The annotations are written to the VolumeSnapshot metadata and a
        successful create returns True."""
        annotations = {
            app_constants.MARIADB_SNAPSHOT_UPDATE_APP_ID_ANNOTATION: '7'}
        self.assertTrue(app_utils.create_pvc_snapshot(
            "test-snapshot", "test-pvc", "test-class", "/tmp",
            annotations=annotations))
        snapshot_dict = mock_json_dump.call_args_list[-1][0][0]
        self.assertEqual(snapshot_dict['metadata']['annotations'],
                         annotations)

    @mock.patch('k8sapp_openstack.utils.check_and_create_rook_ceph_snapshot_class')
    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response',
                side_effect=subprocess.CalledProcessError(1, 'kubectl'))
    @mock.patch('builtins.open', new_callable=mock.mock_open)
    @mock.patch('json.dump')
    def test_create_pvc_snapshot_failure_returns_false(self, *_):
        """A failed create (e.g. AlreadyExists) returns False instead of only
        logging, so the caller can fail the update."""
        self.assertFalse(app_utils.create_pvc_snapshot(
            "test-snapshot", "test-pvc", "test-class", "/tmp"))

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    def test_wait_for_snapshot_ready(self, mock_send_cmd):
        self.assertTrue(app_utils.wait_for_snapshot_ready("test-snap", 120))
        mock_send_cmd.assert_called_once_with([
            "kubectl", "--kubeconfig", mock.ANY,
            "-n", mock.ANY,
            "wait", "--for=jsonpath={.status.readyToUse}=true",
            "volumesnapshots.snapshot.storage.k8s.io/test-snap",
            "--timeout=120s"
        ], timeout=150)

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response',
                side_effect=subprocess.CalledProcessError(1, 'kubectl'))
    def test_wait_for_snapshot_ready_timeout(self, _):
        self.assertFalse(app_utils.wait_for_snapshot_ready("test-snap", 120))

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response',
                side_effect=subprocess.CalledProcessError(1, 'kubectl'))
    def test_delete_snapshot_failure_returns_false(self, _):
        self.assertFalse(app_utils.delete_snapshot("test-snap",
                                                   ignore_not_found=True))

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    def test_delete_snapshot(self, mock_send_cmd):
        """Test delete_snapshot deletes the snapshot correctly, waiting at
        most the default snapshot timeout."""
        snapshot_name = "test-snapshot"
        self.assertTrue(app_utils.delete_snapshot(snapshot_name))
        timeout = app_constants.MARIADB_SNAPSHOT_READY_TIMEOUT
        mock_send_cmd.assert_called_once_with([
            "kubectl", "--kubeconfig", mock.ANY,
            "-n", mock.ANY,
            "delete", f"--timeout={timeout}s",
            "volumesnapshots.snapshot.storage.k8s.io", snapshot_name
        ], timeout=timeout + app_constants.KUBECTL_WAIT_TIMEOUT_MARGIN)

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    def test_delete_snapshot_timeout(self, mock_send_cmd):
        """The given timeout limits kubectl and the subprocess."""
        self.assertTrue(app_utils.delete_snapshot(
            "test-snap", ignore_not_found=True, timeout=600))
        mock_send_cmd.assert_called_once_with([
            "kubectl", "--kubeconfig", mock.ANY,
            "-n", mock.ANY,
            "delete", "--ignore-not-found", "--timeout=600s",
            "volumesnapshots.snapshot.storage.k8s.io", "test-snap"
        ], timeout=630)

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response',
                side_effect=subprocess.TimeoutExpired('kubectl', 330))
    def test_delete_snapshot_hung_kubectl_returns_false(self, _):
        """A kubectl that does not end in time returns False, so the
        update fails instead of hanging."""
        self.assertFalse(app_utils.delete_snapshot("test-snap",
                                                   ignore_not_found=True))

    @mock.patch('k8sapp_openstack.utils.get_pvc_storageclass')
    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    def test_get_pvc_provisioner(self, mock_send_cmd, mock_get_sc):
        """Returns the CSI provisioner backing a PVC."""
        mock_get_sc.return_value = "netapp-nas-backend"
        mock_send_cmd.return_value = "csi.trident.netapp.io"

        result = app_utils.get_pvc_provisioner("mysql-data-mariadb-server-0")

        self.assertEqual(result, "csi.trident.netapp.io")
        mock_get_sc.assert_called_once_with("mysql-data-mariadb-server-0")
        mock_send_cmd.assert_called_once_with([
            "kubectl", "--kubeconfig", mock.ANY,
            "get", "storageclass", "netapp-nas-backend",
            "-o", "jsonpath={.provisioner}",
        ])

    @mock.patch('k8sapp_openstack.utils.get_pvc_storageclass')
    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    def test_get_pvc_provisioner_no_storageclass(self, mock_send_cmd,
                                                 mock_get_sc):
        """Returns '' and skips the driver lookup when the PVC has no
        StorageClass."""
        mock_get_sc.return_value = ""

        result = app_utils.get_pvc_provisioner("missing-pvc")

        self.assertEqual(result, "")
        mock_send_cmd.assert_not_called()

    @mock.patch('k8sapp_openstack.utils.get_pvc_storageclass')
    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    def test_get_pvc_provisioner_empty_provisioner(self, mock_send_cmd,
                                                   mock_get_sc):
        """Returns '' when the StorageClass reports no provisioner."""
        mock_get_sc.return_value = "netapp-nas-backend"
        mock_send_cmd.return_value = ""

        result = app_utils.get_pvc_provisioner("mysql-data-mariadb-server-0")

        self.assertEqual(result, "")

    @mock.patch('k8sapp_openstack.utils.get_pvc_storageclass')
    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    def test_get_pvc_provisioner_cmd_exception(self, mock_send_cmd,
                                               mock_get_sc):
        """Returns '' when the provisioner lookup command fails."""
        mock_get_sc.return_value = "netapp-nas-backend"
        mock_send_cmd.side_effect = Exception("kubectl failed")

        result = app_utils.get_pvc_provisioner("mysql-data-mariadb-server-0")

        self.assertEqual(result, "")

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    def test_get_snapshot_class_for_provisioner(self, mock_send_cmd):
        """Returns the first VolumeSnapshotClass matching the given driver."""
        mock_send_cmd.return_value = "csi-snapclass\n"

        result = app_utils.get_snapshot_class_for_provisioner(
            "csi.trident.netapp.io")

        self.assertEqual(result, "csi-snapclass")
        mock_send_cmd.assert_called_once()

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    def test_get_snapshot_class_for_provisioner_none_found(self, mock_send_cmd):
        """Returns '' when no VolumeSnapshotClass matches the driver."""
        mock_send_cmd.return_value = ""

        result = app_utils.get_snapshot_class_for_provisioner(
            "csi.trident.netapp.io")

        self.assertEqual(result, "")

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    def test_get_snapshot_class_for_provisioner_cmd_exception(
            self, mock_send_cmd):
        """Returns '' when the VolumeSnapshotClass lookup command fails."""
        mock_send_cmd.side_effect = Exception("kubectl failed")

        result = app_utils.get_snapshot_class_for_provisioner(
            "csi.trident.netapp.io")

        self.assertEqual(result, "")

    def test_get_snapshot_class_for_provisioner_empty_provisioner(self):
        """Returns '' (and does not query) for an empty provisioner."""
        result = app_utils.get_snapshot_class_for_provisioner("")

        self.assertEqual(result, "")

    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    def test_delete_kubernetes_resource(self, mock_send_cmd):
        """Test delete_kubernetes_resource deletes the resource correctly."""
        resource_type = "pvc"
        resource_name = "test-pvc"
        app_utils.delete_kubernetes_resource(resource_type, resource_name)
        mock_send_cmd.assert_called_once_with([
            "kubectl", "--kubeconfig", mock.ANY,
            "delete", resource_type, resource_name,
            "-n", mock.ANY
        ])

    @mock.patch('sysinv.common.utils.generate_synced_fluxcd_manifests_fqpn')
    def test_get_mariadb_chart_version(self, mock_manifests_fqpn):
        """Returns the chart version read from the MariaDB helmrelease."""
        manifests_dir = "/opt/platform/fluxcd/manifests"
        mock_manifests_fqpn.return_value = manifests_dir
        expected_path = os.path.join(
            manifests_dir,
            app_constants.FLUXCD_HELMRELEASE_MARIADB,
            "helmrelease.yaml"
        )
        helmrelease_yaml = (
            "spec:\n"
            "  chart:\n"
            "    spec:\n"
            "      chart: mariadb\n"
            "      version: 2025.1.0\n"
        )
        mocked_open = mock.mock_open(read_data=helmrelease_yaml)
        with mock.patch("builtins.open", mocked_open):
            version = app_utils.get_mariadb_chart_version(
                "stx-openstack", "25.09-0")

        self.assertEqual(version, "2025.1.0")
        mock_manifests_fqpn.assert_called_once_with(
            "stx-openstack", "25.09-0")
        mocked_open.assert_called_once_with(
            expected_path, "r", encoding="utf-8")

    @mock.patch('sysinv.common.utils.generate_synced_fluxcd_manifests_fqpn')
    def test_get_mariadb_chart_version_file_not_found(self, mock_manifests_fqpn):
        """Returns None when the manifest file does not exist."""
        mock_manifests_fqpn.return_value = "/opt/platform/fluxcd/manifests"
        with mock.patch("builtins.open", side_effect=FileNotFoundError):
            version = app_utils.get_mariadb_chart_version(
                "stx-openstack", "25.09-0")
        self.assertIsNone(version)

    @mock.patch('sysinv.common.utils.generate_synced_fluxcd_manifests_fqpn')
    def test_get_mariadb_chart_version_malformed(self, mock_manifests_fqpn):
        """Returns None when the manifest is missing the version key."""
        mock_manifests_fqpn.return_value = "/opt/platform/fluxcd/manifests"
        helmrelease_yaml = (
            "spec:\n"
            "  chart:\n"
            "    spec:\n"
            "      chart: mariadb\n"
        )
        with mock.patch("builtins.open",
                        mock.mock_open(read_data=helmrelease_yaml)):
            version = app_utils.get_mariadb_chart_version(
                "stx-openstack", "25.09-0")
        self.assertIsNone(version)

    @mock.patch('sysinv.db.api.get_instance')
    def test_get_system_vswitch_labels_openvswitch(self, mock_dbapi_get_instance):
        """Test if get_system_vswitch_labels returns the Openvswitch label.
        """
        mock_hosts = self._get_mock_host_list([
            {
                "id": 1,
                "invprovision": constants.PROVISIONED,
                "ihost_action": constants.UNLOCK_ACTION,
                "subfunctions": constants.WORKER,
            }
        ])

        mock_labels = self._get_mock_label_list({
            1: {
                'openstack-compute-node': 'enabled',
                'openvswitch': 'enabled',
            }
        })

        db_instance = mock_dbapi_get_instance.return_value
        db_instance.ihost_get_list.return_value = mock_hosts
        db_instance.label_get_all.return_value = mock_labels

        labels, conflicts = app_utils.get_system_vswitch_labels(db_instance)

        pass_condition = (labels == {app_constants.OPENVSWITCH_LABEL}
                          and len(conflicts) == 0)
        self.assertTrue(pass_condition)

    @mock.patch('sysinv.db.api.get_instance')
    def test_get_system_vswitch_labels_openvswitch_dpdk(self, mock_dbapi_get_instance):
        """Test if get_system_vswitch_labels returns the Openvswitch-DPDK label.
        """
        mock_hosts = self._get_mock_host_list([
            {
                "id": 1,
                "invprovision": constants.PROVISIONED,
                "ihost_action": constants.UNLOCK_ACTION,
                "subfunctions": constants.WORKER,
            }
        ])

        mock_labels = self._get_mock_label_list({
            1: {
                'openstack-compute-node': 'enabled',
                'openvswitch': 'enabled',
                'dpdk': 'enabled',
            }
        })

        db_instance = mock_dbapi_get_instance.return_value
        db_instance.ihost_get_list.return_value = mock_hosts
        db_instance.label_get_all.return_value = mock_labels

        labels, conflicts = app_utils.get_system_vswitch_labels(db_instance)

        pass_condition = (labels == {app_constants.OPENVSWITCH_LABEL, app_constants.DPDK_LABEL}
                          and len(conflicts) == 0)
        self.assertTrue(pass_condition)

    @mock.patch('sysinv.db.api.get_instance')
    def test_get_system_vswitch_labels_empty(self, mock_dbapi_get_instance):
        """Test if get_system_vswitch_labels returns 'none' when no labels are found.
        """
        mock_hosts = self._get_mock_host_list([
            {
                "id": 1,
                "invprovision": constants.PROVISIONED,
                "ihost_action": constants.UNLOCK_ACTION,
                "subfunctions": constants.WORKER,
            }
        ])

        mock_labels = self._get_mock_label_list({
            1: {
                'openstack-compute-node': 'enabled',
            }
        })

        db_instance = mock_dbapi_get_instance.return_value
        db_instance.ihost_get_list.return_value = mock_hosts
        db_instance.label_get_all.return_value = mock_labels

        labels, conflicts = app_utils.get_system_vswitch_labels(db_instance)

        pass_condition = (conflicts == {app_constants.VSWITCH_LABEL_NONE}
                          and len(labels) == 0)
        self.assertTrue(pass_condition)

    @mock.patch('sysinv.db.api.get_instance')
    def test_get_system_vswitch_labels_multiple_labels(self, mock_dbapi_get_instance):
        """Test if get_system_vswitch_labels returns a set with size > 1
         when multiple labels are found.
        """

        OTHER_VSWITCH_LABEL = "other-vswitch=enabled"

        mock_hosts = self._get_mock_host_list([
            {
                "id": 1,
                "invprovision": constants.PROVISIONED,
                "ihost_action": constants.UNLOCK_ACTION,
                "subfunctions": constants.WORKER,
            }
        ])

        mock_labels = self._get_mock_label_list({
            1: {
                'openstack-compute-node': 'enabled',
                'openvswitch': 'enabled',
                'dpdk': 'enabled',
                'other-vswitch': 'enabled',
            }
        })

        mock_label_combinations = (app_constants.VSWITCH_ALLOWED_COMBINATIONS +
                                   [{OTHER_VSWITCH_LABEL}])

        db_instance = mock_dbapi_get_instance.return_value
        db_instance.ihost_get_list.return_value = mock_hosts
        db_instance.label_get_all.return_value = mock_labels

        labels, conflicts = app_utils.get_system_vswitch_labels(db_instance,
                                                                mock_label_combinations)

        pass_condition = (conflicts == {app_constants.OPENVSWITCH_LABEL,
                                        app_constants.DPDK_LABEL, OTHER_VSWITCH_LABEL}
                          and len(labels) == 0)
        self.assertTrue(pass_condition)

    @mock.patch('sysinv.db.api.get_instance')
    def test_get_system_vswitch_labels_multiple_hosts_same_label(self, mock_dbapi_get_instance):
        """Test if get_system_vswitch_labels returns one label
         when multiple hosts with the same label are found.
        """
        mock_hosts = self._get_mock_host_list([
            {
                "id": 1,
                "invprovision": constants.PROVISIONED,
                "ihost_action": constants.UNLOCK_ACTION,
                "subfunctions": constants.WORKER,
            },
            {
                "id": 2,
                "invprovision": constants.PROVISIONED,
                "ihost_action": constants.UNLOCK_ACTION,
                "subfunctions": constants.WORKER,
            },
        ])

        mock_labels = self._get_mock_label_list({
            1: {
                'openstack-compute-node': 'enabled',
                'openvswitch': 'enabled',
            },
            2: {
                'openstack-compute-node': 'enabled',
                'openvswitch': 'enabled',
            }
        })

        db_instance = mock_dbapi_get_instance.return_value
        db_instance.ihost_get_list.return_value = mock_hosts
        db_instance.label_get_all.return_value = mock_labels

        labels, conflicts = app_utils.get_system_vswitch_labels(db_instance)

        pass_condition = (labels == {app_constants.OPENVSWITCH_LABEL}
                          and len(conflicts) == 0)
        self.assertTrue(pass_condition)

    @mock.patch('sysinv.db.api.get_instance')
    def test_get_system_vswitch_labels_multiple_hosts_two_labels(self, mock_dbapi_get_instance):
        """Test if get_system_vswitch_labels returns multiple labels
         when multiple hosts with different labels are found.
        """
        mock_hosts = self._get_mock_host_list([
            {
                "id": 1,
                "invprovision": constants.PROVISIONED,
                "ihost_action": constants.UNLOCK_ACTION,
                "subfunctions": constants.WORKER,
            },
            {
                "id": 2,
                "invprovision": constants.PROVISIONED,
                "ihost_action": constants.UNLOCK_ACTION,
                "subfunctions": constants.WORKER,
            },
        ])

        mock_labels = self._get_mock_label_list({
            1: {
                'openstack-compute-node': 'enabled',
                'openvswitch': 'enabled',
            },
            2: {
                'openstack-compute-node': 'enabled',
                'openvswitch': 'enabled',
                'dpdk': 'enabled',
            }
        })

        db_instance = mock_dbapi_get_instance.return_value
        db_instance.ihost_get_list.return_value = mock_hosts
        db_instance.label_get_all.return_value = mock_labels

        labels, conflicts = app_utils.get_system_vswitch_labels(db_instance)

        pass_condition = (conflicts == {app_constants.OPENVSWITCH_LABEL, app_constants.DPDK_LABEL}
                          and len(labels) == 0)
        self.assertTrue(pass_condition)

    @mock.patch('sysinv.db.api.get_instance')
    def test_get_system_vswitch_labels_multiple_hosts_one_label(self, mock_dbapi_get_instance):
        """Test if get_system_vswitch_labels returns multiple labels with one as 'none' when
         when one of the hosts is unlabeled.
        """
        mock_hosts = self._get_mock_host_list([
            {
                "id": 1,
                "invprovision": constants.PROVISIONED,
                "ihost_action": constants.UNLOCK_ACTION,
                "subfunctions": constants.WORKER,
            },
            {
                "id": 2,
                "invprovision": constants.PROVISIONED,
                "ihost_action": constants.UNLOCK_ACTION,
                "subfunctions": constants.WORKER,
            },
        ])

        mock_labels = self._get_mock_label_list({
            1: {
                'openstack-compute-node': 'enabled',
                'openvswitch': 'enabled',
            },
            2: {
                'openstack-compute-node': 'enabled',
            }
        })

        db_instance = mock_dbapi_get_instance.return_value
        db_instance.ihost_get_list.return_value = mock_hosts
        db_instance.label_get_all.return_value = mock_labels

        labels, conflicts = app_utils.get_system_vswitch_labels(db_instance)

        pass_condition = (conflicts == {app_constants.VSWITCH_LABEL_NONE}
                          and labels == {app_constants.OPENVSWITCH_LABEL})
        self.assertTrue(pass_condition)

    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
            return_value=[app_constants.OPENVSWITCH_LABEL])
    def test_get_current_vswitch_label_openvswitch_from_file(self, *_):
        """Test if get_current_vswitch_label returns the Openvswitch label when
         it is on the override file
        """
        result = app_utils.get_current_vswitch_label()
        self.assertEqual(result, {app_constants.OPENVSWITCH_LABEL})

    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
            return_value=[app_constants.OPENVSWITCH_LABEL, app_constants.DPDK_LABEL])
    def test_get_current_vswitch_label_openvswitch_dpdk_from_file(self, *_):
        """Test if get_current_vswitch_label returns the Openvswitch-DPDK label when
         it is on the override file
        """
        result = app_utils.get_current_vswitch_label()
        self.assertEqual(result, {app_constants.OPENVSWITCH_LABEL, app_constants.DPDK_LABEL})

    @mock.patch('k8sapp_openstack.utils.get_system_vswitch_labels',
                return_value=({app_constants.OPENVSWITCH_LABEL}, set()))
    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value=['none'])
    @mock.patch('sysinv.db.api.get_instance')
    def test_get_current_vswitch_label_openvswitch(self, *_):
        """
        Test if get_current_vswitch_label returns the Openvswitch label
        """
        result = app_utils.get_current_vswitch_label()
        self.assertEqual(result, {app_constants.OPENVSWITCH_LABEL})

    @mock.patch('k8sapp_openstack.utils.get_system_vswitch_labels',
                return_value=({app_constants.OPENVSWITCH_LABEL, app_constants.DPDK_LABEL},
                              set()))
    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value=['none'])
    @mock.patch('sysinv.db.api.get_instance')
    def test_get_current_vswitch_label_openvswitch_dpdk(self, *_):
        """
        Test if get_current_vswitch_label returns the Openvswitch-DPDK label
        """
        result = app_utils.get_current_vswitch_label()
        self.assertEqual(result, {app_constants.OPENVSWITCH_LABEL, app_constants.DPDK_LABEL})

    @mock.patch('k8sapp_openstack.utils.get_system_vswitch_labels',
                return_value=(set(), set()))
    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value=['none'])
    @mock.patch('sysinv.db.api.get_instance')
    def test_get_current_vswitch_label_empty(self, *_):
        """
        Test if get_current_vswitch_label returns empty set when both labels and
        conflicts are empty
        """
        result = app_utils.get_current_vswitch_label()
        self.assertEqual(len(result), 0)

    @mock.patch('k8sapp_openstack.utils.get_system_vswitch_labels',
                return_value=({app_constants.OPENVSWITCH_LABEL},
                              {app_constants.VSWITCH_LABEL_NONE}))
    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value=['none'])
    @mock.patch('sysinv.db.api.get_instance')
    def test_get_current_vswitch_label_conflict_none(self, *_):
        """
        Test if get_current_vswitch_label returns empty set when there are hosts
        without vswitch labels
        """
        result = app_utils.get_current_vswitch_label()
        self.assertEqual(len(result), 0)

    @mock.patch('k8sapp_openstack.utils.get_system_vswitch_labels',
                return_value=(set(), {
                    app_constants.VSWITCH_LABEL_NONE,
                    app_constants.OPENVSWITCH_LABEL, app_constants.DPDK_LABEL}))
    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value=['none'])
    @mock.patch('sysinv.db.api.get_instance')
    def test_get_current_vswitch_label_conflict_none_and_mismatch(self, *_):
        """
        Test if get_current_vswitch_label returns empty set when there are hosts
        without vswitch labels and hosts with mismatched labels
        """
        result = app_utils.get_current_vswitch_label()
        self.assertEqual(len(result), 0)

    @mock.patch('k8sapp_openstack.utils.get_system_vswitch_labels',
                return_value=(set(), {app_constants.OPENVSWITCH_LABEL, app_constants.DPDK_LABEL}))
    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value=['none'])
    @mock.patch('sysinv.db.api.get_instance')
    def test_get_current_vswitch_label_conflict_mismatch(self, *_):
        """
        Test if get_current_vswitch_label returns empty set when there are hosts
        with mismatched labels
        """
        result = app_utils.get_current_vswitch_label()
        self.assertEqual(len(result), 0)

    @mock.patch('sysinv.helm.utils.call_fluxcd_reconciliation')
    def test_force_app_reconciliation(self, mock_fluxcd_reconciliation):
        """Test force_app_reconciliation to force fluxcd reconciliation for all
        the app helm releases
        """
        helm_releases = [
            "cinder",
            "clients",
            "fm-rest-api",
            "glance",
            "heat",
            "horizon",
            "ingress-nginx-openstack",
            "keystone",
            "libvirt",
            "mariadb",
            "memchaced",
            "neutron",
            "nginx-ports-control",
            "nova",
            "nova-api-proxy",
            "openvswitch",
            "pci-irq-affinity-agent",
            "placement",
            "rabbitmq"
        ]
        mock_chart_list = []
        for chart in helm_releases:
            mock_chart = mock.MagicMock()
            mock_chart.metadata_name = chart
            mock_chart.chart_label = chart
            mock_chart.namespace = "openstack"
            mock_chart.helm_repo_name = "starlingx"
            mock_chart_list.append(mock_chart)
        mock_app_op = mock.MagicMock()
        mock_app_op._get_list_of_charts.return_value = mock_chart_list
        mock_app = mock.MagicMock()
        mock_app.name = 'stx-openstack'
        mock_app.version = '25.09-0'

        app_utils.force_app_reconciliation(mock_app_op, mock_app)

        # Asserts that reconciliation is called for all the helm releases
        for release in helm_releases:
            mock_fluxcd_reconciliation.assert_any_call(release, "openstack")

    @mock.patch('sysinv.helm.utils.call_fluxcd_reconciliation')
    def test_force_app_reconciliation_excludes_charts(
            self, mock_fluxcd_reconciliation):
        """Helm releases in exclude_charts are skipped."""
        helm_releases = ["keystone", "mariadb", "nova"]
        mock_chart_list = []
        for chart in helm_releases:
            mock_chart = mock.MagicMock()
            mock_chart.metadata_name = chart
            mock_chart.chart_label = chart
            mock_chart.namespace = "openstack"
            mock_chart.helm_repo_name = "starlingx"
            mock_chart_list.append(mock_chart)
        mock_app_op = mock.MagicMock()
        mock_app_op._get_list_of_charts.return_value = mock_chart_list
        mock_app = mock.MagicMock()
        mock_app.name = 'stx-openstack'
        mock_app.version = '25.09-0'

        app_utils.force_app_reconciliation(
            mock_app_op, mock_app, exclude_charts=["mariadb"])

        reconciled = [
            call.args[0] for call in mock_fluxcd_reconciliation.call_args_list
        ]
        self.assertNotIn("mariadb", reconciled)
        self.assertIn("keystone", reconciled)
        self.assertIn("nova", reconciled)
        self.assertEqual(mock_fluxcd_reconciliation.call_count, 2)

    @mock.patch('sysinv.db.api.get_instance')
    def test_get_hosts_uuids(self, mock_dbapi_get_instance):
        """
        Test if get_hosts_uuids returns the given enabled compute nodes.
        Must return data from all nodes.
        """

        MOCK_UUID_1 = "01234567-abcd-0123-abcd-0123456789ef"
        MOCK_UUID_2 = "76543210-dcba-3210-dcba-fe9876543210"

        mock_hosts = self._get_mock_host_list([
            {
                "id": 1,
                "invprovision": constants.PROVISIONED,
                "ihost_action": constants.UNLOCK_ACTION,
                "subfunctions": constants.WORKER,
                "hostname": "host1",
                "uuid": MOCK_UUID_1
            },
            {
                "id": 2,
                "invprovision": constants.PROVISIONED,
                "ihost_action": constants.UNLOCK_ACTION,
                "subfunctions": constants.WORKER,
                "hostname": "host2",
                "uuid": MOCK_UUID_2
            },
        ])

        mock_labels = self._get_mock_label_list({
            1: {
                'openstack-compute-node': 'enabled',
            },
            2: {
                'openstack-compute-node': 'enabled',
            }
        })

        db_instance = mock_dbapi_get_instance.return_value
        db_instance.ihost_get_list.return_value = mock_hosts
        db_instance.label_get_all.return_value = mock_labels

        hosts_uuids = app_utils.get_hosts_uuids()

        print(hosts_uuids)

        self.assertTrue(all([
            {'name': "host1", 'uuid': MOCK_UUID_1} in hosts_uuids,
            {'name': "host2", 'uuid': MOCK_UUID_2} in hosts_uuids,
        ]))

    @mock.patch('sysinv.db.api.get_instance')
    def test_get_hosts_uuids_unprovisioned_locked(self, mock_dbapi_get_instance):
        """
        Test if get_hosts_uuids returns only the enabled compute nodes.
        Must return data only for provisioned or unlocked nodes.
        """

        MOCK_UUID_1 = "01234567-abcd-0123-abcd-0123456789ef"
        MOCK_UUID_2 = "76543210-dcba-3210-dcba-fe9876543210"

        mock_hosts = self._get_mock_host_list([
            {
                "id": 1,
                "invprovision": constants.UNPROVISIONED,
                "ihost_action": constants.LOCK_ACTION,
                "subfunctions": constants.WORKER,
                "hostname": "host1",
                "uuid": MOCK_UUID_1
            },
            {
                "id": 2,
                "invprovision": constants.PROVISIONED,
                "ihost_action": constants.UNLOCK_ACTION,
                "subfunctions": constants.WORKER,
                "hostname": "host2",
                "uuid": MOCK_UUID_2
            },
        ])

        mock_labels = self._get_mock_label_list({
            1: {
                'openstack-compute-node': 'enabled',
            },
            2: {
                'openstack-compute-node': 'enabled',
            }
        })

        db_instance = mock_dbapi_get_instance.return_value
        db_instance.ihost_get_list.return_value = mock_hosts
        db_instance.label_get_all.return_value = mock_labels

        hosts_uuids = app_utils.get_hosts_uuids()

        self.assertTrue(all([
            {"name": "host1", "uuid": MOCK_UUID_1} not in hosts_uuids,
            {"name": "host2", "uuid": MOCK_UUID_2} in hosts_uuids,
        ]))

    @mock.patch('sysinv.db.api.get_instance')
    def test_get_hosts_uuids_controller(self, mock_dbapi_get_instance):
        """
        Test if get_hosts_uuids returns only the enabled compute nodes.
        Must return data only for worker nodes.
        """

        MOCK_UUID_1 = "01234567-abcd-0123-abcd-0123456789ef"
        MOCK_UUID_2 = "76543210-dcba-3210-dcba-fe9876543210"

        mock_hosts = self._get_mock_host_list([
            {
                "id": 1,
                "invprovision": constants.PROVISIONED,
                "ihost_action": constants.UNLOCK_ACTION,
                "subfunctions": constants.CONTROLLER,
                "hostname": "host1",
                "uuid": MOCK_UUID_1
            },
            {
                "id": 2,
                "invprovision": constants.PROVISIONED,
                "ihost_action": constants.UNLOCK_ACTION,
                "subfunctions": constants.WORKER,
                "hostname": "host2",
                "uuid": MOCK_UUID_2
            },
        ])

        mock_labels = self._get_mock_label_list({
            1: {
                'openstack-compute-node': 'enabled',
            },
            2: {
                'openstack-compute-node': 'enabled',
            }
        })

        db_instance = mock_dbapi_get_instance.return_value
        db_instance.ihost_get_list.return_value = mock_hosts
        db_instance.label_get_all.return_value = mock_labels

        hosts_uuids = app_utils.get_hosts_uuids()

        self.assertTrue(all([
            {"name": "host1", "uuid": MOCK_UUID_1} not in hosts_uuids,
            {"name": "host2", "uuid": MOCK_UUID_2} in hosts_uuids,
        ]))

    @mock.patch('sysinv.db.api.get_instance')
    def test_is_central_cloud_true(self, mock_dbapi_get_instance):
        """Test is_central_cloud returns True when system role is
           Central Cloud.
        """
        system_mock = mock.MagicMock()
        system_mock.distributed_cloud_role = \
            constants.DISTRIBUTED_CLOUD_ROLE_SYSTEMCONTROLLER
        db_instance = mock_dbapi_get_instance.return_value
        db_instance.isystem_get_one.return_value = system_mock

        result = app_utils.is_central_cloud()
        self.assertTrue(result)

    @mock.patch('sysinv.db.api.get_instance')
    def test_is_central_cloud_false(self, mock_dbapi_get_instance):
        """Test is_central_cloud returns False when system role is not
          Central Cloud.
        """
        system_mock = mock.MagicMock()
        system_mock.distributed_cloud_role = "subcloud"
        db_instance = mock_dbapi_get_instance.return_value
        db_instance.isystem_get_one.return_value = system_mock

        result = app_utils.is_central_cloud()
        self.assertFalse(result)

    @mock.patch('sysinv.db.api.get_instance')
    def test_is_central_cloud_attribute_error(self, mock_dbapi_get_instance):
        """Test is_central_cloud returns False if system object is missing
           attribute.
        """
        system_mock = mock.MagicMock()
        del system_mock.distributed_cloud_role  # forces AttributeError
        db_instance = mock_dbapi_get_instance.return_value
        db_instance.isystem_get_one.return_value = system_mock

        result = app_utils.is_central_cloud()
        self.assertFalse(result)

    @mock.patch('sysinv.db.api.get_instance', return_value=None)
    def test_is_central_cloud_no_db(self, mock_dbapi_get_instance):
        """Test is_central_cloud returns False when dbapi is unavailable"""
        result = app_utils.is_central_cloud()
        self.assertFalse(result)

    def mock_address_pool_get(self, address_pool_uuid):
        """
        Get address-pool mock object

        Args:
            address_pool_uuid (str): address pool unique identifier
        Returns:
            mock.MagicMock(): address pool mock object matching the given uuid
        """
        mock_pools = [mock.MagicMock(), mock.MagicMock()]
        mock_pools[0].uuid = "434e61be-3603-4082-a139-fb6a0514189a"
        mock_pools[0].family = constants.IPV4_FAMILY
        mock_pools[1].uuid = "b40b1db7-19cd-49a0-ae41-f586bee69a8c"
        mock_pools[1].family = constants.IPV6_FAMILY
        for pool in mock_pools:
            if pool.uuid == address_pool_uuid:
                return pool
        return None

    @mock.patch('sysinv.db.api.get_instance')
    def test_get_ip_families_single_stack(self, mock_dbapi_get_instance):
        """ Test get_ip_families for single stack deployments
        """
        mock_network = mock.MagicMock()
        mock_network.id = 7
        mock_net_addr_pools = [mock.MagicMock()]
        mock_net_addr_pools[0].address_pool_uuid = \
            "434e61be-3603-4082-a139-fb6a0514189a"

        db_instance = mock_dbapi_get_instance.return_value
        db_instance.network_get_by_type.return_value = mock_network
        db_instance.network_addrpool_get_by_network_id.return_value = \
            mock_net_addr_pools
        db_instance.address_pool_get.side_effect = \
            self.mock_address_pool_get

        result = app_utils.get_ip_families()
        self.assertEqual(result, {constants.IPV4_FAMILY})

    @mock.patch('sysinv.db.api.get_instance')
    def test_get_ip_families_dual_stack(self, mock_dbapi_get_instance):
        """ Test get_ip_families for Dual-Stack deployments
        """
        mock_network = mock.MagicMock()
        mock_network.id = 7
        mock_net_addr_pools = [mock.MagicMock(), mock.MagicMock()]
        mock_net_addr_pools[0].address_pool_uuid = \
            "434e61be-3603-4082-a139-fb6a0514189a"
        mock_net_addr_pools[1].address_pool_uuid = \
            "b40b1db7-19cd-49a0-ae41-f586bee69a8c"

        db_instance = mock_dbapi_get_instance.return_value
        db_instance.network_get_by_type.return_value = mock_network
        db_instance.network_addrpool_get_by_network_id.return_value = \
            mock_net_addr_pools
        db_instance.address_pool_get.side_effect = \
            self.mock_address_pool_get

        result = app_utils.get_ip_families()
        self.assertEqual(result, {constants.IPV4_FAMILY, constants.IPV6_FAMILY})

    @mock.patch('sysinv.db.api.get_instance')
    def test_get_ip_families_invalid_network(self, mock_dbapi_get_instance):
        """ Test get_ip_families for invalid network type
        """
        db_instance = mock_dbapi_get_instance.return_value
        network_type_exception = exception.NetworkTypeNotFound(
            type=constants.NETWORK_TYPE_CLUSTER_SERVICE
        )
        db_instance.network_get_by_type.side_effect = network_type_exception

        result = app_utils.get_ip_families()
        self.assertEqual(result, set())

    @mock.patch('k8sapp_openstack.utils.get_ip_families',
                return_value={constants.IPV4_FAMILY})
    def test_is_ipv4_on_ipv4(self, mock_get_ip_families):
        """ Test is_ipv4 for IPv4 systems
        """
        result = app_utils.is_ipv4()
        self.assertEqual(result, True)
        mock_get_ip_families.assert_called_once()

    @mock.patch('k8sapp_openstack.utils.get_ip_families',
                return_value={constants.IPV6_FAMILY})
    def test_is_ipv4_on_ipv6(self, mock_get_ip_families):
        """ Test is_ipv4 for IPv6 systems
        """
        result = app_utils.is_ipv4()
        self.assertEqual(result, False)
        mock_get_ip_families.assert_called_once()

    @mock.patch('k8sapp_openstack.utils.get_ip_families',
                return_value={constants.IPV4_FAMILY, constants.IPV6_FAMILY})
    def test_is_ipv4_on_dual_stack(self, mock_get_ip_families):
        """ Test is_ipv4 for Dual-Stack systems
        """
        result = app_utils.is_ipv4()
        self.assertEqual(result, False)
        mock_get_ip_families.assert_called_once()

    @mock.patch("k8sapp_openstack.utils.subprocess.run")
    def test_get_server_list_success(self, mock_run):
        """ Test get_server_list for a successful call with servers available
        """
        mock_process = mock.MagicMock()
        mock_process.stdout = "server1\nserver2\n"
        mock_process.stderr = ""
        mock_process.check_returncode.return_value = None
        mock_run.return_value = mock_process

        result = app_utils.get_server_list()

        assert result == "server1\nserver2"
        mock_run.assert_called_once_with(
            args=["bash", "-c", "source /var/opt/openstack/admin-openrc && openstack server list --all-projects"],
            capture_output=True,
            text=True,
            shell=False,
        )

    @mock.patch("k8sapp_openstack.utils.subprocess.run")
    def test_get_server_list_nonzero_exit(self, mock_run):
        """ Test get_server_list for a non zero exit code
        """
        mock_process = mock.MagicMock()
        mock_process.stdout = ""
        mock_process.stderr = "Error: something went wrong"
        mock_process.check_returncode.side_effect = subprocess.CalledProcessError(
            returncode=1, cmd="openstack server list"
        )
        mock_run.return_value = mock_process

        result = app_utils.get_server_list()

        assert result == ""

    @mock.patch("k8sapp_openstack.utils.subprocess.run")
    def test_get_server_list_no_servers(self, mock_run):
        """ Test get_server_list for a successful call with no servers available
        """
        mock_process = mock.MagicMock()
        mock_process.stdout = "\n"
        mock_process.stderr = ""
        mock_process.check_returncode.return_value = None
        mock_run.return_value = mock_process

        result = app_utils.get_server_list()

        assert result == ""

    @mock.patch("k8sapp_openstack.utils._get_value_from_application")
    def test_is_dex_enabled_returns_true(self, mock_get_value):
        mock_get_value.return_value = True

        result = app_utils.is_dex_enabled()
        self.assertTrue(result)
        mock_get_value.assert_called_once_with(
            default_value=False,
            chart_name=app_constants.HELM_CHART_KEYSTONE,
            override_name="conf.federation.dex_idp.enabled",
        )

    @mock.patch("k8sapp_openstack.utils._get_value_from_application")
    def test_is_dex_enabled_returns_false(self, mock_get_value):
        """ test is_dex_enabled for when dex_ipd.enabled equals false
        """
        mock_get_value.return_value = False

        result = app_utils.is_dex_enabled()
        self.assertFalse(result)

    def test_get_dex_issuer_url_enabled_success(self):
        """ Test get_dex_issuer_url with successfully retrieving parameter
        """
        db_mock = mock.Mock()
        db_mock.service_parameter_get_one.return_value.value = "https://dex.example.com"

        result = app_utils.get_dex_issuer_url(db_mock, dex_enabled=True)
        assert result == "https://dex.example.com"

    def test_get_dex_issuer_url_enabled_not_found(self):
        """ Test get_dex_issuer_url with dex enabled but not configured
        """
        db_mock = mock.Mock()
        db_mock.service_parameter_get_one.side_effect = Exception("DB error")

        self.assertRaises(
            exception.NotFound,
            app_utils.get_dex_issuer_url,
            db_mock,
            dex_enabled=True)

    def test_get_dex_issuer_url_disabled_not_found(self):
        """ Test get_dex_issuer_url with dex disabled
        """
        db_mock = mock.Mock()
        db_mock.service_parameter_get_one.side_effect = Exception("DB error")

        result = app_utils.get_dex_issuer_url(db_mock, dex_enabled=False)
        assert result == ""

    @staticmethod
    def _return_default(default_value, *_, **__):
        return default_value

    @staticmethod
    def _override_timeout_only(default_value, *_, **kwargs):
        if kwargs.get('override_name') == "conf.federation.dex_conf.timeout":
            return 20
        return default_value

    @staticmethod
    def _override_all_health_checks(default_value, *_, **kwargs):
        overrides = {
            "conf.federation.dex_conf.timeout": 30,
            "conf.federation.dex_conf.retries": 5,
            "conf.federation.dex_conf.verify": True,
            "conf.federation.dex_conf.probe_endpoint": "/probe",
        }
        return overrides.get(kwargs.get('override_name'), default_value)

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_get_dex_health_check_config_defaults(self, mock_get_value):
        """Ensure defaults are returned when no overrides exist."""
        mock_get_value.side_effect = self._return_default

        expected_config = {
            "timeout": app_constants.DEX_HEALTH_CHECK_DEFAULT_TIMEOUT,
            "retries": app_constants.DEX_HEALTH_CHECK_DEFAULT_RETRIES,
            "verify": app_constants.DEX_HEALTH_CHECK_DEFAULT_VERIFY,
            "endpoint": app_constants.DEX_HEALTH_CHECK_DEFAULT_ENDPOINT,
        }
        config = app_utils.get_dex_health_check_config()

        self.assertEqual(config, expected_config)
        self.assertEqual(mock_get_value.call_count, 4)

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_get_dex_health_check_config_partial_override(self, mock_get_value):
        """Ensure single override updates only its specific field."""
        mock_get_value.side_effect = self._override_timeout_only

        expected_config = {
            "timeout": 20,
            "retries": app_constants.DEX_HEALTH_CHECK_DEFAULT_RETRIES,
            "verify": app_constants.DEX_HEALTH_CHECK_DEFAULT_VERIFY,
            "endpoint": app_constants.DEX_HEALTH_CHECK_DEFAULT_ENDPOINT,
        }
        config = app_utils.get_dex_health_check_config()

        self.assertEqual(config, expected_config)

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_get_dex_health_check_config_full_override(self, mock_get_value):
        """Ensure overrides can customize every health-check option."""
        mock_get_value.side_effect = self._override_all_health_checks

        expected_config = {"timeout": 30, "retries": 5, "verify": True, "endpoint": "/probe"}
        config = app_utils.get_dex_health_check_config()

        self.assertEqual(config, expected_config)

    def test_oidc_parameters_exist_all_present(self):
        """Ensure True is returned when every OIDC parameter exists."""
        db = mock.MagicMock()

        result = app_utils.oidc_parameters_exist(db)

        self.assertTrue(result)
        self.assertEqual(db.service_parameter_get_one.call_count, 4)

    def test_oidc_parameters_exist_missing_value(self):
        """Ensure False is returned when any OIDC parameter lookup fails."""
        db = mock.MagicMock()
        db.service_parameter_get_one.side_effect = [
            mock.MagicMock(),
            Exception("missing parameter"),
        ]

        result = app_utils.oidc_parameters_exist(db)

        self.assertFalse(result)
        self.assertEqual(db.service_parameter_get_one.call_count, 2)

    @mock.patch('k8sapp_openstack.utils.get_dex_health_check_config',
                return_value={"timeout": app_constants.DEX_HEALTH_CHECK_DEFAULT_TIMEOUT,
                              "retries": app_constants.DEX_HEALTH_CHECK_DEFAULT_RETRIES,
                              "verify": app_constants.DEX_HEALTH_CHECK_DEFAULT_VERIFY,
                              "endpoint": app_constants.DEX_HEALTH_CHECK_DEFAULT_ENDPOINT})
    @mock.patch('k8sapp_openstack.utils.get_dex_issuer_url', return_value="")
    @mock.patch('k8sapp_openstack.utils.requests.get')
    def test_check_dex_healthy_missing_issuer(
        self, mock_requests_get, mock_get_dex_issuer_url, _
    ):
        """Ensure the check fails fast when the issuer URL is missing."""
        result = app_utils.check_dex_healthy(mock.MagicMock(), dex_enabled=True)

        self.assertFalse(result)
        mock_get_dex_issuer_url.assert_called_once()
        mock_requests_get.assert_not_called()

    @mock.patch('k8sapp_openstack.utils.get_dex_health_check_config',
                return_value={"timeout": 2, "retries": 2, "verify": True, "endpoint": "/healthz"})
    @mock.patch('k8sapp_openstack.utils.get_dex_issuer_url',
                return_value="https://dex.example")
    @mock.patch('k8sapp_openstack.utils.requests.get')
    def test_check_dex_healthy_success(
        self, mock_requests_get, mock_get_dex_issuer_url, _
    ):
        """Ensure Dex health check succeeds on HTTP 200 responses."""
        response = mock.MagicMock()
        response.status_code = app_constants.DEX_HEALTHY_STATUS_CODE
        response.ok = True
        response.text = "ok"
        mock_requests_get.return_value = response

        result = app_utils.check_dex_healthy(mock.MagicMock(), dex_enabled=True)

        self.assertTrue(result)
        mock_get_dex_issuer_url.assert_called_once()
        mock_requests_get.assert_called_once_with(
            "https://dex.example/healthz", timeout=2, verify=True
        )

    @mock.patch('k8sapp_openstack.utils.get_dex_health_check_config',
                return_value={"timeout": 1, "retries": 2, "verify": False, "endpoint": "/healthz"})
    @mock.patch('k8sapp_openstack.utils.get_dex_issuer_url',
                return_value="https://dex.example")
    @mock.patch('k8sapp_openstack.utils.requests.get')
    def test_check_dex_healthy_non_success_status(
        self, mock_requests_get, mock_get_dex_issuer_url, _
    ):
        """Ensure Dex health check retries and ultimately fails on non-200."""
        response = mock.MagicMock()
        response.status_code = 500
        response.ok = False
        response.text = "must fail"
        mock_requests_get.return_value = response

        result = app_utils.check_dex_healthy(mock.MagicMock(), dex_enabled=True)

        self.assertFalse(result)
        self.assertEqual(mock_requests_get.call_count, 2)
        mock_get_dex_issuer_url.assert_called_once()
        mock_requests_get.assert_called_with(
            "https://dex.example/healthz", timeout=1, verify=False
        )

    @mock.patch('k8sapp_openstack.utils.get_dex_health_check_config',
                return_value={"timeout": 3, "retries": 1, "verify": False, "endpoint": "/probe"})
    @mock.patch('k8sapp_openstack.utils.get_dex_issuer_url',
                return_value="https://dex.example")
    @mock.patch('k8sapp_openstack.utils.requests.get')
    def test_check_dex_healthy_uses_probe_endpoint_override(
        self, mock_requests_get, mock_get_dex_issuer_url, _
    ):
        """Ensure custom probe endpoint is appended to issuer URL."""
        response = mock.MagicMock()
        response.status_code = app_constants.DEX_HEALTHY_STATUS_CODE
        response.ok = True
        response.text = "ok"
        mock_requests_get.return_value = response

        result = app_utils.check_dex_healthy(mock.MagicMock(), dex_enabled=True)

        self.assertTrue(result)
        mock_requests_get.assert_called_once_with(
            "https://dex.example/probe", timeout=3, verify=False
        )

    @mock.patch('k8sapp_openstack.utils.get_dex_health_check_config',
                return_value={"timeout": 10, "retries": 3, "verify": False, "endpoint": "/healthz"})
    @mock.patch('k8sapp_openstack.utils.get_dex_issuer_url',
                return_value="https://dex.example")
    @mock.patch('k8sapp_openstack.utils.requests.get')
    def test_check_dex_healthy_recovers_after_transient_timeout(
        self, mock_requests_get, mock_get_dex_issuer_url, _
    ):
        """Ensure health check succeeds when initial attempts time out.

        This validates the fix for the intermittent failure where DEX is
        healthy but the probe times out under system load during initial
        apply.  With retries=3, a transient timeout on attempts 1 and 2
        is tolerated as long as attempt 3 succeeds.
        """
        import requests as real_requests

        success_response = mock.MagicMock()
        success_response.status_code = app_constants.DEX_HEALTHY_STATUS_CODE
        success_response.ok = True

        # First two attempts time out, third succeeds
        mock_requests_get.side_effect = [
            real_requests.exceptions.ReadTimeout("Read timed out. (read timeout=10)"),
            real_requests.exceptions.ReadTimeout("Read timed out. (read timeout=10)"),
            success_response,
        ]

        result = app_utils.check_dex_healthy(mock.MagicMock(), dex_enabled=True)

        self.assertTrue(result)
        self.assertEqual(mock_requests_get.call_count, 3)

    @mock.patch('k8sapp_openstack.utils.get_dex_health_check_config',
                return_value={"timeout": 10, "retries": 3, "verify": False, "endpoint": "/healthz"})
    @mock.patch('k8sapp_openstack.utils.get_dex_issuer_url',
                return_value="https://dex.example")
    @mock.patch('k8sapp_openstack.utils.requests.get')
    def test_check_dex_healthy_fails_after_all_retries_exhausted(
        self, mock_requests_get, mock_get_dex_issuer_url, _
    ):
        """Ensure health check fails when ALL retry attempts time out.

        With the increased retry count (3), all attempts must fail before
        the function returns False.
        """
        import requests as real_requests

        mock_requests_get.side_effect = real_requests.exceptions.ReadTimeout(
            "Read timed out. (read timeout=10)")

        result = app_utils.check_dex_healthy(mock.MagicMock(), dex_enabled=True)

        self.assertFalse(result)
        self.assertEqual(mock_requests_get.call_count, 3)

    @mock.patch('k8sapp_openstack.utils.get_services_fqdn_pattern')
    @mock.patch('k8sapp_openstack.utils.get_endpoint_domain')
    def test_get_external_service_url_keystone_https(self, mock_get_endpoint_domain,
                                                     mock_fqdn_pattern):
        """Test get_external_service_url with Keystone, FQDN configured and HTTPS"""
        mock_get_endpoint_domain.return_value = "example.com"
        mock_fqdn_pattern.return_value = "{service_name}.{endpoint_domain}"
        db_mock = mock.Mock()

        result = app_utils.get_external_service_url(
            dbapi=db_mock,
            service_name='keystone',
            https_ready=True
        )

        assert result == "https://keystone.example.com"

    @mock.patch('k8sapp_openstack.utils.get_services_fqdn_pattern')
    @mock.patch('k8sapp_openstack.utils.get_endpoint_domain')
    def test_get_external_service_url_horizon_http(self, mock_get_endpoint_domain,
                                                   mock_fqdn_pattern):
        """Test get_external_service_url with Horizon, FQDN configured and HTTP"""
        mock_get_endpoint_domain.return_value = "example.com"
        mock_fqdn_pattern.return_value = "{service_name}.{endpoint_domain}"
        db_mock = mock.Mock()

        result = app_utils.get_external_service_url(
            dbapi=db_mock,
            service_name='horizon',
            https_ready=False
        )

        assert result == "http://horizon.example.com"

    @mock.patch('k8sapp_openstack.utils.get_endpoint_domain')
    def test_get_external_service_url_without_fqdn(self, mock_get_endpoint_domain):
        """Test get_external_service_url returns empty string when FQDN not configured"""
        mock_get_endpoint_domain.return_value = ""
        db_mock = mock.Mock()

        result = app_utils.get_external_service_url(
            dbapi=db_mock,
            service_name='keystone',
            https_ready=True
        )

        assert result == ""

    @mock.patch("k8sapp_openstack.utils.is_user_overrides_available",
                return_value=False)
    @mock.patch("k8sapp_openstack.utils.netapp_backends_auto_discovery",
                return_value={
                    app_constants.NETAPP_NFS_BACKEND_NAME: True,
                    app_constants.NETAPP_ISCSI_BACKEND_NAME: True,
                    app_constants.NETAPP_FC_BACKEND_NAME: False,
                })
    def test_check_netapp_backends_no_overrides(self, *_):
        """Test when user overrides are not available
           (return discovery results as-is).
        """
        result = app_utils.check_netapp_backends()
        self.assertEqual(
            result,
            {
                app_constants.NETAPP_NFS_BACKEND_NAME: True,
                app_constants.NETAPP_ISCSI_BACKEND_NAME: True,
                app_constants.NETAPP_FC_BACKEND_NAME: False,
            }
        )

    @mock.patch("k8sapp_openstack.utils.is_user_overrides_available",
                return_value=False)
    @mock.patch("k8sapp_openstack.utils.is_ceph_backend_available")
    def test_check_ceph_backends_no_overrides(self, mock_is_available, *_):
        """Tests when a Ceph (Rook) backend is available
        and there are no user defined overrides.

        Host-based Ceph support has been removed; only the Rook
        backend is reported.
        """
        for rook_available in (True, False):
            mock_is_available.side_effect = \
                lambda ceph_type, ra=rook_available: (ra, "")
            result = app_utils.check_ceph_backends()
            self.assertEqual(
                result,
                {app_constants.CEPH_ROOK_BACKEND_NAME: rook_available}
            )

    @mock.patch("k8sapp_openstack.utils.is_user_overrides_available",
                return_value=True)
    @mock.patch("k8sapp_openstack.utils.is_ceph_backend_available")
    @mock.patch("k8sapp_openstack.utils.get_enabled_storage_backends_from_override")
    def test_check_ceph_backends_with_user_overrides(self,
                                                     mock_from_override,
                                                     mock_is_available, *_):
        """Tests when a Ceph (Rook) backend is available
        with possible user overrides combinations.
        """
        overrides_states = [
            [],
            [app_constants.CEPH_BACKEND_NAME],
            [app_constants.NETAPP_NFS_BACKEND_NAME],
        ]
        for rook_available in (True, False):
            mock_is_available.side_effect = \
                lambda ceph_type, ra=rook_available: (ra, "")
            for ost in overrides_states:
                mock_from_override.return_value = ost
                result = app_utils.check_ceph_backends()
                self.assertEqual(
                    result,
                    {
                        app_constants.CEPH_ROOK_BACKEND_NAME:
                        rook_available &
                            (app_constants.CEPH_BACKEND_NAME in ost),
                    }
                )

    @mock.patch("k8sapp_openstack.utils.get_enabled_storage_backends_from_override",
                return_value=[
                    app_constants.NETAPP_NFS_BACKEND_NAME,
                    app_constants.NETAPP_FC_BACKEND_NAME,
                ])
    @mock.patch("k8sapp_openstack.utils.is_user_overrides_available",
                return_value=True)
    @mock.patch("k8sapp_openstack.utils.netapp_backends_auto_discovery",
                return_value={
                    app_constants.NETAPP_NFS_BACKEND_NAME: True,
                    app_constants.NETAPP_ISCSI_BACKEND_NAME: True,
                    app_constants.NETAPP_FC_BACKEND_NAME: True,
                })
    def test_check_netapp_backends_enabled_subset(self, *_):
        """Test overrides restrict to a subset of discovered backends."""
        result = app_utils.check_netapp_backends()
        self.assertEqual(
            result,
            {
                app_constants.NETAPP_NFS_BACKEND_NAME: True,
                app_constants.NETAPP_ISCSI_BACKEND_NAME: False,
                app_constants.NETAPP_FC_BACKEND_NAME: True,
            }
        )

    @mock.patch("k8sapp_openstack.utils.get_enabled_storage_backends_from_override",
                return_value=[
                    app_constants.NETAPP_NFS_BACKEND_NAME,
                    app_constants.NETAPP_ISCSI_BACKEND_NAME,
                    app_constants.NETAPP_FC_BACKEND_NAME,
                ])
    @mock.patch("k8sapp_openstack.utils.is_user_overrides_available",
                return_value=True)
    @mock.patch("k8sapp_openstack.utils.netapp_backends_auto_discovery",
                return_value={
                    app_constants.NETAPP_NFS_BACKEND_NAME: True,
                    app_constants.NETAPP_ISCSI_BACKEND_NAME: True,
                    app_constants.NETAPP_FC_BACKEND_NAME: False,
                })
    def test_check_netapp_backends_discovery_limits(self, *_):
        """Test discovery availability still limits enabled backends."""
        result = app_utils.check_netapp_backends()
        self.assertEqual(
            result,
            {
                app_constants.NETAPP_NFS_BACKEND_NAME: True,
                app_constants.NETAPP_ISCSI_BACKEND_NAME: True,
                app_constants.NETAPP_FC_BACKEND_NAME: False,
            }
        )

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_get_enabled_storage_backends_from_override_netapp_nfs(self, mock_get_values):
        """ Test if get_enabled_storage_backends_from_override selects netapp-nfs
            when it's the only backend enabled
        """
        mock_get_values.return_value = [
            {"name": "ceph", "enabled": False},
            {"name": "netapp-nfs", "enabled": True},
            {"name": "netapp-iscsi", "enabled": False},
            {"name": "netapp-fc", "enabled": False},
        ]

        enabled_backends = app_utils.get_enabled_storage_backends_from_override()
        assert enabled_backends == ["netapp-nfs"]

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_get_enabled_storage_backends_from_override_multiple(self, mock_get_values):
        """ Test if get_enabled_storage_backends_from_override selects all the
            enabled backends found
        """
        mock_get_values.return_value = [
            {"name": "ceph", "enabled": True},
            {"name": "netapp-nfs", "enabled": False},
            {"name": "netapp-iscsi", "enabled": True},
            {"name": "netapp-fc", "enabled": False},
        ]

        enabled_backends = app_utils.get_enabled_storage_backends_from_override()
        assert enabled_backends == ["ceph", "netapp-iscsi"]

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_get_enabled_storage_backends_from_override_none(self, mock_get_values):
        """ Test if get_enabled_storage_backends_from_override returns an empty
            list if no backend is enabled
        """
        mock_get_values.return_value = [
            {"name": "ceph", "enabled": False},
            {"name": "netapp-nfs", "enabled": False},
            {"name": "netapp-iscsi", "enabled": False},
            {"name": "netapp-fc", "enabled": False},
        ]

        enabled_backends = app_utils.get_enabled_storage_backends_from_override()
        assert len(enabled_backends) == 0

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_get_enabled_storage_backends_from_override_custom_default(self, mock_get_values):
        chart = app_constants.HELM_CHART_NOVA
        custom_default = app_constants.DEFAULT_NOVA_STORAGE_BACKEND_SELECT
        mock_get_values.return_value = custom_default

        enabled_backends = app_utils.get_enabled_storage_backends_from_override(
            chart_name=chart,
            override_name=app_constants.OVERRIDE_STORAGE_BACKENDS,
            default_storage_backends=custom_default
        )

        assert enabled_backends == ["host-path", "nfs", "pvc", "ceph"]
        mock_get_values.assert_called_once_with(
            default_value=custom_default,
            chart_name=chart,
            override_name=app_constants.OVERRIDE_STORAGE_BACKENDS
        )

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_get_storage_backends_priority_list(self, mock_get_values):
        """ Test if get_storage_backends_priority_list works properly
        """
        chart = app_constants.HELM_CHART_CINDER
        mock_get_values.return_value = [
            "netapp-nfs", "ceph", "netapp-iscsi", "netapp-fc"
        ]

        priority_list = app_utils.get_storage_backends_priority_list(chart)
        assert priority_list == ["netapp-nfs", "ceph", "netapp-iscsi", "netapp-fc"]
        mock_get_values.assert_called_once_with(
            default_value=app_constants.DEFAULT_VOLUME_PRIORITY_LIST,
            chart_name=chart,
            override_name=app_constants.OVERRIDE_STORAGE_PRIORITY
        )

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_get_storage_backends_priority_list_custom(self, mock_get_values):
        chart = app_constants.HELM_CHART_NOVA
        custom_priority = [app_constants.NETAPP_NFS_BACKEND_NAME]
        mock_get_values.return_value = custom_priority

        priority_list = app_utils.get_storage_backends_priority_list(
            chart=chart,
            override_name=app_constants.OVERRIDE_NOVA_PVC_STORAGE_PRIORITY,
            default_priority_list=app_constants.DEFAULT_NOVA_PVC_PRIORITY_LIST
        )

        assert priority_list == custom_priority
        mock_get_values.assert_called_once_with(
            default_value=app_constants.DEFAULT_NOVA_PVC_PRIORITY_LIST,
            chart_name=chart,
            override_name=app_constants.OVERRIDE_NOVA_PVC_STORAGE_PRIORITY
        )

    @mock.patch("k8sapp_openstack.utils.send_cmd_read_response",
                return_value="netapp-nas-backend\t\nother-nas\t")
    def test_get_netapp_storage_class_name_nfs(self, *_):
        """Test NetApp NFS backend returns the first storageclass name."""
        result = app_utils.get_netapp_storage_class_name(
            app_constants.NETAPP_NFS_BACKEND_NAME
        )
        self.assertEqual(result, "netapp-nas-backend")

    @mock.patch("k8sapp_openstack.utils.send_cmd_read_response",
                return_value="netapp-iscsi\tiscsi")
    def test_get_netapp_storage_class_name_with_san_type(self, mock_send, *_):
        """Test SAN backend resolves via sanType precise match."""
        result = app_utils.get_netapp_storage_class_name(
            app_constants.NETAPP_ISCSI_BACKEND_NAME
        )
        self.assertEqual(result, "netapp-iscsi")
        mock_send.assert_called_once()

    @mock.patch("k8sapp_openstack.utils.send_cmd_read_response",
                return_value="netapp-san-backend\t")
    def test_get_netapp_storage_class_name_san_backend_type_fallback(self,
                                                                mock_send,
                                                                *_):
        """Test SAN falls back to backendType-only when no sanType in StorageClass."""
        result = app_utils.get_netapp_storage_class_name(
            app_constants.NETAPP_ISCSI_BACKEND_NAME
        )
        self.assertEqual(result, "netapp-san-backend")
        mock_send.assert_called_once()

    @mock.patch("k8sapp_openstack.utils.send_cmd_read_response",
                return_value="")
    def test_get_netapp_storage_class_name_empty(self, *_):
        """Test when no storageclass is found (empty output)."""
        result = app_utils.get_netapp_storage_class_name(
            app_constants.NETAPP_NFS_BACKEND_NAME
        )
        self.assertEqual(result, "")

    @mock.patch("k8sapp_openstack.utils.send_cmd_read_response",
                side_effect=Exception("kubectl failed"))
    def test_get_netapp_storage_class_name_cmd_exception(self, *_):
        """Test when command execution raises an exception."""
        result = app_utils.get_netapp_storage_class_name(
            app_constants.NETAPP_NFS_BACKEND_NAME
        )
        self.assertEqual(result, "")

    @mock.patch("k8sapp_openstack.utils.send_cmd_read_response")
    def test_get_netapp_storage_class_name_invalid(self, mock_send, *_):
        """Test invalid backend type returns empty string and no command call."""
        result = app_utils.get_netapp_storage_class_name("invalid-backend")
        self.assertEqual(result, "")
        mock_send.assert_not_called()

    def test_get_endpoint_domain_without_parameter(self):
        """ Test whether get_endpoint_domain returns an empty value when
            service_parameter_get_one returns a false value.
        """
        db_mock = mock.Mock()
        db_mock.service_parameter_get_one.return_value = None

        result = app_utils.get_endpoint_domain(dbapi=db_mock)

        assert result == ""

    def test_get_endpoint_domain_with_parameter(self):
        """ Test whether get_endpoint_domain returns the expected value when
            service_parameter_get_one returns a true value.
        """
        endpoint_param = mock.Mock()
        endpoint_param.value = "example.com"
        db_mock = mock.Mock()
        db_mock.service_parameter_get_one.return_value = endpoint_param

        result = app_utils.get_endpoint_domain(dbapi=db_mock)

        assert result == "example.com"

    @mock.patch("k8sapp_openstack.utils.check_ceph_backends",
                return_value={app_constants.CEPH_ROOK_BACKEND_NAME: True,
                              app_constants.CEPH_BACKEND_NAME: False})
    @mock.patch("k8sapp_openstack.utils.check_netapp_backends",
                return_value={app_constants.NETAPP_NFS_BACKEND_NAME: True,
                              app_constants.NETAPP_ISCSI_BACKEND_NAME: True,
                              app_constants.NETAPP_FC_BACKEND_NAME: False})
    @mock.patch("k8sapp_openstack.utils.get_rook_ceph_rbd_storage_class_name",
                return_value="rook-ceph-rbd")
    @mock.patch("k8sapp_openstack.utils.get_netapp_storage_class_name")
    @mock.patch("k8sapp_openstack.utils.is_ceph_backend_available")
    @mock.patch("k8sapp_openstack.utils._get_value_from_application",
                return_value=[])
    @mock.patch("k8sapp_openstack.utils.get_enabled_storage_backends_from_override",
                return_value=[])
    def test_get_available_volume_backends_all(self,
                                                     mock_enabled_backends,
                                                     mock_get_value,
                                                     mock_is_ceph,
                                                     mock_get_netapp_sc,
                                                     *_):
        """Test when Rook Ceph is available and all NetApp backends exist."""
        ceph_avail_map = {
            constants.SB_TYPE_CEPH_ROOK: (True, ""),
            constants.SB_TYPE_CEPH: (False, ""),
        }
        netapp_sc_map = {
            app_constants.NETAPP_NFS_BACKEND_NAME: "netapp-nas-backend",
            app_constants.NETAPP_ISCSI_BACKEND_NAME: "netapp-iscsi-backend",
            app_constants.NETAPP_FC_BACKEND_NAME: "netapp-iscsi-backend",
        }

        def ceph_side_effect(*, ceph_type):
            return ceph_avail_map.get(ceph_type, (False, ""))

        def netapp_sc_side_effect(backend_type):
            return netapp_sc_map.get(backend_type, "")

        mock_is_ceph.side_effect = ceph_side_effect
        mock_get_netapp_sc.side_effect = netapp_sc_side_effect

        result = app_utils.get_available_volume_backends()

        self.assertEqual(
            result,
            {
                "ceph": "rook-ceph-rbd",
                "netapp-nfs": "netapp-nas-backend",
                "netapp-iscsi": "netapp-iscsi-backend",
                "netapp-fc": "",
            }
        )

    @mock.patch("k8sapp_openstack.utils.check_ceph_backends",
                return_value={app_constants.CEPH_ROOK_BACKEND_NAME: False,
                              app_constants.CEPH_BACKEND_NAME: False})
    @mock.patch("k8sapp_openstack.utils.check_netapp_backends",
                return_value={app_constants.NETAPP_NFS_BACKEND_NAME: True,
                              app_constants.NETAPP_ISCSI_BACKEND_NAME: False,
                              app_constants.NETAPP_FC_BACKEND_NAME: True})
    @mock.patch("k8sapp_openstack.utils.get_rook_ceph_rbd_storage_class_name",
                return_value="ignored")
    @mock.patch("k8sapp_openstack.utils.get_netapp_storage_class_name")
    @mock.patch("k8sapp_openstack.utils.is_ceph_backend_available")
    @mock.patch("k8sapp_openstack.utils._get_value_from_application",
                return_value=[])
    @mock.patch("k8sapp_openstack.utils.get_enabled_storage_backends_from_override",
                return_value=[])
    def test_get_available_volume_backends_no_ceph(self,
                                                   mock_enabled_backends,
                                                   mock_get_value,
                                                   mock_is_ceph,
                                                   mock_get_netapp_sc,
                                                   *_):
        """Test when no Ceph is available and some NetApp backends exist."""
        ceph_avail_map = {
            constants.SB_TYPE_CEPH_ROOK: (False, ""),
            constants.SB_TYPE_CEPH: (False, ""),
        }
        netapp_sc_map = {
            app_constants.NETAPP_NFS_BACKEND_NAME: "netapp-nas-backend",
            app_constants.NETAPP_ISCSI_BACKEND_NAME: "",
            app_constants.NETAPP_FC_BACKEND_NAME: "netapp-fc-backend",
        }

        def ceph_side_effect(*, ceph_type):
            return ceph_avail_map.get(ceph_type, (False, ""))

        def netapp_sc_side_effect(backend_type):
            return netapp_sc_map.get(backend_type, "")

        mock_is_ceph.side_effect = ceph_side_effect
        mock_get_netapp_sc.side_effect = netapp_sc_side_effect

        result = app_utils.get_available_volume_backends()

        self.assertEqual(
            result,
            {
                "ceph": "",
                "netapp-nfs": "netapp-nas-backend",
                "netapp-iscsi": "",
                "netapp-fc": "netapp-fc-backend",
            }
        )

    @mock.patch("k8sapp_openstack.utils.check_ceph_backends",
                return_value={app_constants.CEPH_ROOK_BACKEND_NAME: True,
                              app_constants.CEPH_BACKEND_NAME: False})
    @mock.patch("k8sapp_openstack.utils.check_netapp_backends",
                return_value={app_constants.NETAPP_NFS_BACKEND_NAME: False,
                              app_constants.NETAPP_ISCSI_BACKEND_NAME: False,
                              app_constants.NETAPP_FC_BACKEND_NAME: False})
    @mock.patch("k8sapp_openstack.utils.get_rook_ceph_rbd_storage_class_name",
                return_value="ceph-rbd")
    @mock.patch("k8sapp_openstack.utils.get_netapp_storage_class_name")
    @mock.patch("k8sapp_openstack.utils.is_ceph_backend_available")
    @mock.patch("k8sapp_openstack.utils._get_value_from_application",
                return_value=[])
    @mock.patch("k8sapp_openstack.utils.get_enabled_storage_backends_from_override",
                return_value=[])
    def test_get_available_volume_backends_only_ceph(self,
                                                     mock_enabled_backends,
                                                     mock_get_value,
                                                     mock_is_ceph,
                                                     mock_get_netapp_sc,
                                                     *_):
        """Test when only Ceph is available and no NetApp backends exist."""
        ceph_avail_map = {
            constants.SB_TYPE_CEPH_ROOK: (True, ""),
            constants.SB_TYPE_CEPH: (False, ""),
        }
        netapp_sc_map = {
            app_constants.NETAPP_NFS_BACKEND_NAME: "",
            app_constants.NETAPP_ISCSI_BACKEND_NAME: "",
            app_constants.NETAPP_FC_BACKEND_NAME: "",
        }

        def ceph_side_effect(*, ceph_type):
            return ceph_avail_map.get(ceph_type, (False, ""))

        def netapp_sc_side_effect(backend_type):
            return netapp_sc_map.get(backend_type, "")

        mock_is_ceph.side_effect = ceph_side_effect
        mock_get_netapp_sc.side_effect = netapp_sc_side_effect

        result = app_utils.get_available_volume_backends()
        self.assertEqual(
            result,
            {
                "ceph": "ceph-rbd",
                "netapp-nfs": "",
                "netapp-iscsi": "",
                "netapp-fc": "",
            }
        )

    @mock.patch("k8sapp_openstack.utils.get_storage_class_names",
                return_value=['netapp-san-backend'])
    def test_is_netapp_storageclass_available_true(self, *_):
        """Test if is_netapp_storageclass_available returns True
           when there is at least one NetApp storageclass available.
        """
        result = app_utils.is_netapp_storageclass_available()
        self.assertTrue(result)

    @mock.patch("k8sapp_openstack.utils.get_storage_class_names",
                return_value=[])
    def test_is_netapp_storageclass_available_false(self, *_):
        """Test if is_netapp_storageclass_available returns False
           when there is no NetApp storageclass available.
        """
        result = app_utils.is_netapp_storageclass_available()
        self.assertFalse(result)

    @mock.patch("k8sapp_openstack.utils.send_cmd_read_response",
                return_value="cephfs general netapp-nas-backend netapp-san")
    def test_get_storage_class_names_all(self, *_):
        """Test when there is no filtering by provisioner
           (return all storageclasses).
        """
        result = app_utils.get_storage_class_names()
        self.assertEqual(
            result,
            ['cephfs', 'general', 'netapp-nas-backend', 'netapp-san']
        )

    @mock.patch("k8sapp_openstack.utils.send_cmd_read_response",
                return_value="netapp-nas-backend netapp-san")
    def test_get_storage_class_names_netapp(self, *_):
        """Test filtering by NetApp provisioner.
        """
        result = app_utils.get_storage_class_names(
            provisioner=app_constants.NETAPP_STORAGECLASS_PROVISIONER
        )
        self.assertEqual(
            result,
            ['netapp-nas-backend', 'netapp-san']
        )

    @mock.patch("k8sapp_openstack.utils.send_cmd_read_response",
                return_value="")
    def test_get_storage_class_names_empty(self, *_):
        """Test when there are no storageclasses available
           (empty output must return an empty list).
        """
        result = app_utils.get_storage_class_names()
        self.assertEqual(result, [])

    @mock.patch("k8sapp_openstack.utils.send_cmd_read_response",
                side_effect=Exception("kubectl failed"))
    def test_get_storage_class_names_cmd_exception(self, *_):
        """Test when command execution raises an exception
           (should return empty list).
        """
        result = app_utils.get_storage_class_names()
        self.assertEqual(result, [])

    @mock.patch("k8sapp_openstack.utils.get_storage_class_names",
                return_value=['rook-ceph-rbd', 'general'])
    def test_get_rook_ceph_rbd_storage_class_name_rook(self, mock_get_sc, *_):
        """Test the StorageClass is resolved from the Rook RBD provisioner."""
        result = app_utils.get_rook_ceph_rbd_storage_class_name()
        self.assertEqual(result, 'rook-ceph-rbd')
        mock_get_sc.assert_called_once_with(app_constants.CEPH_ROOK_RBD_DRIVER)

    @mock.patch("k8sapp_openstack.utils.get_storage_class_names",
                return_value=[])
    def test_get_rook_ceph_rbd_storage_class_name_empty(self, mock_get_sc, *_):
        """Test when no RBD backends are available."""
        result = app_utils.get_rook_ceph_rbd_storage_class_name()
        self.assertEqual(result, "")
        mock_get_sc.assert_called_once_with(app_constants.CEPH_ROOK_RBD_DRIVER)

    @mock.patch("k8sapp_openstack.utils.send_cmd_read_response")
    def test_discover_netapp_credentials_nfs(self, mock_send, *_):
        """Test discovery for netapp-nfs using ontap-nas driver."""
        # First call → TBC Secret name; second → "username::password" (b64)
        mock_send.side_effect = [
            "tbc-nas-secret",
            "dXNlcg==::cHdk"  # base64(user)::base64(pwd)
        ]
        result = app_utils.discover_netapp_credentials(
            app_constants.NETAPP_NFS_BACKEND_NAME
        )
        self.assertEqual(
            result,
            {"netapp_login": "user", "netapp_password": "pwd"}
        )

    @mock.patch("k8sapp_openstack.utils.send_cmd_read_response",
                return_value="")
    def test_discover_netapp_credentials_empty(self, *_):
        """Test when TBC exposes no Secret or it cannot be found."""
        result = app_utils.discover_netapp_credentials(
            app_constants.NETAPP_NFS_BACKEND_NAME
        )
        self.assertEqual(
            result,
            {}
        )

    @mock.patch("k8sapp_openstack.utils.send_cmd_read_response",
                return_value="iscsi\t10.0.0.10:::svm_iscsi\nfcp\t10.0.0.11:::svm_fc")
    def test_discover_netapp_configs_iscsi_and_fc(self, *_):
        """Test iSCSI discovery when both iSCSI and FC TBCs are present."""
        result = app_utils.discover_netapp_configs(
            app_constants.NETAPP_ISCSI_BACKEND_NAME
        )
        self.assertEqual(
            result,
            {
                "volume_driver": app_constants.NETAPP_CINDER_VOLUME_DRIVER,
                "netapp_storage_family": app_constants.NETAPP_STORAGE_FAMILY,
                "netapp_storage_protocol": app_constants.NETAPP_BACKEND_TO_OPENSTACK_PROTOCOL[
                    app_constants.NETAPP_ISCSI_BACKEND_NAME
                ],
                "netapp_vserver": "svm_iscsi",
                "netapp_server_hostname": "10.0.0.10",
                "netapp_server_port": app_constants.NETAPP_DEFAULT_SERVER_PORT,
                "netapp_transport_type": (
                    app_constants.NETAPP_DEFAULT_SERVER_TRANSPORT_TYPE
                ),
            }
        )

    @mock.patch("k8sapp_openstack.utils.send_cmd_read_response",
                return_value="iscsi\t10.0.0.10:::svm_iscsi\nfcp\t10.0.0.11:::svm_fc")
    def test_discover_netapp_configs_fc_and_iscsi(self, *_):
        """Test FC discovery when both iSCSI and FC TBCs are present."""
        result = app_utils.discover_netapp_configs(
            app_constants.NETAPP_FC_BACKEND_NAME
        )
        self.assertEqual(
            result,
            {
                "volume_driver": app_constants.NETAPP_CINDER_VOLUME_DRIVER,
                "netapp_storage_family": app_constants.NETAPP_STORAGE_FAMILY,
                "netapp_storage_protocol": app_constants.NETAPP_BACKEND_TO_OPENSTACK_PROTOCOL[
                    app_constants.NETAPP_FC_BACKEND_NAME
                ],
                "netapp_vserver": "svm_fc",
                "netapp_server_hostname": "10.0.0.11",
                "netapp_server_port": app_constants.NETAPP_DEFAULT_SERVER_PORT,
                "netapp_transport_type": (
                    app_constants.NETAPP_DEFAULT_SERVER_TRANSPORT_TYPE
                ),
            }
        )

    @mock.patch("k8sapp_openstack.utils.send_cmd_read_response",
                return_value="iscsi\t10.0.0.10:::svm_iscsi")
    def test_discover_netapp_configs_iscsi(self, *_):
        """Test discovery for netapp-iscsi (ontap-san)."""
        result = app_utils.discover_netapp_configs(
            app_constants.NETAPP_ISCSI_BACKEND_NAME
        )
        self.assertEqual(
            result,
            {
                "volume_driver": app_constants.NETAPP_CINDER_VOLUME_DRIVER,
                "netapp_storage_family": app_constants.NETAPP_STORAGE_FAMILY,
                "netapp_storage_protocol": app_constants.NETAPP_BACKEND_TO_OPENSTACK_PROTOCOL[
                    app_constants.NETAPP_ISCSI_BACKEND_NAME
                ],
                "netapp_vserver": "svm_iscsi",
                "netapp_server_hostname": "10.0.0.10",
                "netapp_server_port": app_constants.NETAPP_DEFAULT_SERVER_PORT,
                "netapp_transport_type": (
                    app_constants.NETAPP_DEFAULT_SERVER_TRANSPORT_TYPE
                ),
            }
        )

    @mock.patch("k8sapp_openstack.utils.send_cmd_read_response",
                return_value="\t10.0.0.20:::svm_nfs")
    def test_discover_netapp_configs_nfs(self, *_):
        """Test discovery for netapp-nfs (ontap-nas)."""
        result = app_utils.discover_netapp_configs(
            app_constants.NETAPP_NFS_BACKEND_NAME
        )
        self.assertEqual(
            result,
            {
                "volume_driver": app_constants.NETAPP_CINDER_VOLUME_DRIVER,
                "netapp_storage_family": app_constants.NETAPP_STORAGE_FAMILY,
                "netapp_storage_protocol": app_constants.NETAPP_BACKEND_TO_OPENSTACK_PROTOCOL[
                    app_constants.NETAPP_NFS_BACKEND_NAME
                ],
                "netapp_vserver": "svm_nfs",
                "netapp_server_hostname": "10.0.0.20",
                "netapp_server_port": app_constants.NETAPP_DEFAULT_SERVER_PORT,
                "netapp_transport_type": (
                    app_constants.NETAPP_DEFAULT_SERVER_TRANSPORT_TYPE
                ),
            }
        )

    @mock.patch("k8sapp_openstack.utils.send_cmd_read_response",
                return_value="")
    def test_discover_netapp_configs_empty(self, *_):
        """Test when managementLIF:::svm cannot be retrieved."""
        result = app_utils.discover_netapp_configs(
            app_constants.NETAPP_NFS_BACKEND_NAME
        )
        self.assertEqual(result, {})

    @mock.patch("k8sapp_openstack.utils.send_cmd_read_response",
                side_effect=RuntimeError("kubectl failed"))
    def test_discover_netapp_configs_cmd_exception(self, *_):
        """Test when command execution raises an exception."""
        result = app_utils.discover_netapp_configs(
            app_constants.NETAPP_ISCSI_BACKEND_NAME
        )
        self.assertEqual(result, {})

    def test_override_configs_scalar(self):
        """Test overriding scalar values and adding new keys."""
        original = {
            'db': {'host': 'localhost', 'port': 3306},
            'debug': False
        }
        overrides = {
            'db': {'port': 5432},
            'debug': True,
            'new_key': 'value'
        }
        result = app_utils.override_configs(original, overrides)
        self.assertEqual(
            result,
            {
                'db': {'host': 'localhost', 'port': 5432},
                'debug': True,
                'new_key': 'value'
            }
        )

    def test_override_configs_nested_merge(self):
        """Test recursive merge for nested dictionaries."""
        original = {
            'database': {
                'host': 'localhost',
                'port': 3306,
                'credentials': {
                    'username': 'admin', 'password': 'admin123'
                }
            }
        }
        overrides = {
            'database': {
                'port': 5432,
                'credentials': {'password': 'newpassword'}
            }
        }
        result = app_utils.override_configs(original, overrides)
        self.assertEqual(
            result,
            {
                'database': {
                    'host': 'localhost',
                    'port': 5432,
                    'credentials': {
                        'username': 'admin',
                        'password': 'newpassword'
                    }
                }
            }
        )

    def test_override_configs_list_replacement(self):
        """Test lists are replaced, not merged."""
        original = {
            'features': ['feature1', 'feature2'],
            'flags': [1, 2, 3]
        }
        overrides = {
            'features': ['feature3'],
            'flags': []
        }
        result = app_utils.override_configs(original, overrides)
        self.assertEqual(
            result,
            {
                'features': ['feature3'],
                'flags': []
            }
        )

    def test_override_configs_original_immutability(self):
        """Test original dict is not modified (deep copy behavior)."""
        original = {
            'section': {
                'sub': {'a': 1, 'b': 2}
            },
            'list': [1, 2]
        }
        overrides = {
            'section': {'sub': {'b': 20, 'c': 3}},
            'list': [99]
        }
        # Keep a snapshot of original before calling
        original_snapshot = {
            'section': {'sub': {'a': 1, 'b': 2}},
            'list': [1, 2]
        }
        result = app_utils.override_configs(original, overrides)

        # Result reflects overrides
        self.assertEqual(
            result,
            {
                'section': {'sub': {'a': 1, 'b': 20, 'c': 3}},
                'list': [99]
            }
        )
        # Original remains unchanged
        self.assertEqual(original, original_snapshot)

    @mock.patch('sysinv.common.kubernetes.KubeOperator')
    @mock.patch('sysinv.helm.utils.decompress_helm_release_data')
    def test_get_helm_release_values_success(self, mock_decompress, mock_kube_operator):
        """Test _get_helm_release_values returns values from helm release secret."""
        mock_secret_v1 = mock.MagicMock()
        mock_secret_v1.metadata.name = "sh.helm.release.v1.oidc-dex.v1"
        mock_secret_v1.data = {'release': 'encoded_data'}

        mock_secret_v2 = mock.MagicMock()
        mock_secret_v2.metadata.name = "sh.helm.release.v1.oidc-dex.v2"
        mock_secret_v2.data = {'release': 'encoded_data_v2'}

        kube_instance = mock_kube_operator.return_value
        kube_instance.kube_list_secret.return_value = [mock_secret_v1, mock_secret_v2]

        mock_decompress.return_value = '{"config": {"key": "value"}}'

        result = app_utils._get_helm_release_values('oidc-dex', 'kube-system')

        self.assertEqual(result, {'key': 'value'})
        kube_instance.kube_list_secret.assert_called_once_with('kube-system')
        mock_decompress.assert_called_once_with('encoded_data_v2')

    @mock.patch('sysinv.common.kubernetes.KubeOperator')
    def test_get_helm_release_values_no_secrets(self, mock_kube_operator):
        """Test _get_helm_release_values returns None when no secrets exist.

        An absent release is reported on the first attempt: retrying a
        condition that cannot change within the apply would spend the
        whole budget before failing.
        """
        kube_instance = mock_kube_operator.return_value
        kube_instance.kube_list_secret.return_value = []

        result = app_utils._get_helm_release_values('oidc-dex', 'kube-system')

        self.assertIsNone(result)
        self.assertEqual(kube_instance.kube_list_secret.call_count, 1)

    @mock.patch('sysinv.common.kubernetes.KubeOperator')
    def test_get_helm_release_values_no_matching_release(self, mock_kube_operator):
        """Test _get_helm_release_values returns None when no matching release."""
        mock_secret = mock.MagicMock()
        mock_secret.metadata.name = "other-secret"

        kube_instance = mock_kube_operator.return_value
        kube_instance.kube_list_secret.return_value = [mock_secret]

        result = app_utils._get_helm_release_values('oidc-dex', 'kube-system')

        self.assertIsNone(result)
        self.assertEqual(kube_instance.kube_list_secret.call_count, 1)

    @mock.patch('sysinv.common.retrying.time.sleep')
    @mock.patch('sysinv.common.kubernetes.KubeOperator')
    def test_get_helm_release_values_read_failure_propagates(
            self, mock_kube_operator, mock_sleep):
        """A persistent read failure raises rather than reporting absence.

        Returning None here is what let a Kubernetes API error reach the
        operator as a missing oidc-auth-apps. A transport failure is
        retried a bounded number of times first.
        """
        kube_instance = mock_kube_operator.return_value
        kube_instance.kube_list_secret.side_effect = MaxRetryError(
            None, 'url', None)

        self.assertRaises(
            MaxRetryError,
            app_utils._get_helm_release_values, 'oidc-dex', 'kube-system')

        # Matches the platform kube retry budget the reader borrows.
        self.assertEqual(
            kube_instance.kube_list_secret.call_count,
            kubernetes.API_RETRY_ATTEMPT_NUMBER)

    @mock.patch('sysinv.helm.utils.decompress_helm_release_data')
    @mock.patch('sysinv.common.retrying.time.sleep')
    @mock.patch('sysinv.common.kubernetes.KubeOperator')
    def test_get_helm_release_values_transient_failure_is_retried(
            self, mock_kube_operator, mock_sleep, mock_decompress):
        """A one-off read failure resolves on a retry rather than failing.

        This is the case that must not fail a stx-openstack apply: the
        first list-secret call blips, the second succeeds, and the caller
        sees the release values.
        """
        mock_secret = mock.MagicMock()
        mock_secret.metadata.name = "sh.helm.release.v1.oidc-dex.v1"
        mock_secret.data = {'release': 'encoded_data'}

        kube_instance = mock_kube_operator.return_value
        kube_instance.kube_list_secret.side_effect = [
            MaxRetryError(None, 'url', None),
            [mock_secret],
        ]
        mock_decompress.return_value = '{"config": {"key": "value"}}'

        result = app_utils._get_helm_release_values('oidc-dex', 'kube-system')

        self.assertEqual(result, {'key': 'value'})
        self.assertEqual(kube_instance.kube_list_secret.call_count, 2)

    @mock.patch('sysinv.common.retrying.time.sleep')
    @mock.patch('sysinv.common.kubernetes.KubeOperator')
    def test_get_helm_release_values_api_error_is_not_retried(
            self, mock_kube_operator, mock_sleep):
        """A non-transient API status fails on the first attempt.

        Retrying every exception would hold a pre-apply hook for the whole
        budget - 20 attempts at 10 s - before failing an apply that was
        never going to succeed. The predicate is the platform's own, so
        this reader waits only for what the rest of sysinv waits for.
        """
        kube_instance = mock_kube_operator.return_value
        kube_instance.kube_list_secret.side_effect = KubeApiException(
            status=500)

        self.assertRaises(
            KubeApiException,
            app_utils._get_helm_release_values, 'oidc-dex', 'kube-system')

        self.assertEqual(kube_instance.kube_list_secret.call_count, 1)
        mock_sleep.assert_not_called()

    @mock.patch('sysinv.helm.utils.decompress_helm_release_data')
    @mock.patch('sysinv.common.retrying.time.sleep')
    @mock.patch('sysinv.common.kubernetes.KubeOperator')
    def test_get_helm_release_values_corrupt_payload_is_not_retried(
            self, mock_kube_operator, mock_sleep, mock_decompress):
        """A corrupt release payload fails on the first attempt.

        Everything after the list-secret call is computation on data
        already in hand, so re-reading cannot change the outcome.
        """
        mock_secret = mock.MagicMock()
        mock_secret.metadata.name = "sh.helm.release.v1.oidc-dex.v1"
        mock_secret.data = {'release': 'encoded_data'}

        kube_instance = mock_kube_operator.return_value
        kube_instance.kube_list_secret.return_value = [mock_secret]
        mock_decompress.side_effect = ValueError('corrupt payload')

        self.assertRaises(
            ValueError,
            app_utils._get_helm_release_values, 'oidc-dex', 'kube-system')

        self.assertEqual(kube_instance.kube_list_secret.call_count, 1)
        mock_sleep.assert_not_called()

    @mock.patch('k8sapp_openstack.utils._get_helm_release_values')
    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_get_dex_client_secret_found(self, mock_get_value, mock_get_helm_values):
        """Test get_dex_client_secret returns secret when found in helm release."""
        mock_get_value.return_value = 'stx-oidc-client-app'
        mock_get_helm_values.return_value = {
            'config': {
                'staticClients': [
                    {'id': 'other-client', 'secret': 'other-secret'},
                    {'id': 'stx-oidc-client-app', 'secret': 'my-secret-value'}
                ]
            }
        }

        result = app_utils.get_dex_client_secret()

        self.assertEqual(result, 'my-secret-value')

    @mock.patch('k8sapp_openstack.utils._get_helm_release_values')
    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_get_dex_client_secret_not_found(self, mock_get_value, mock_get_helm_values):
        """Test get_dex_client_secret returns default when not found."""
        mock_get_value.return_value = 'stx-oidc-client-app'
        mock_get_helm_values.return_value = None

        result = app_utils.get_dex_client_secret()

        self.assertEqual(result, app_constants.DEX_CLIENT_SECRET_DEFAULT)

    @mock.patch('k8sapp_openstack.utils._get_helm_release_values')
    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value='stx-oidc-client-app')
    def test_get_dex_client_secret_default_when_secret_empty(
            self, _, mock_get_helm_values):
        """An empty staticClient secret falls back to the default.

        This differs from the merged behaviour, which returned '' here.
        An empty secret is not a usable credential, so it is treated the
        same as an absent one rather than being passed on to callers.
        """
        mock_get_helm_values.return_value = {
            'config': {
                'staticClients': [
                    {'id': 'stx-oidc-client-app', 'secret': ''}
                ]
            }
        }

        result = app_utils.get_dex_client_secret()

        self.assertEqual(result, app_constants.DEX_CLIENT_SECRET_DEFAULT)

    @mock.patch('k8sapp_openstack.utils._get_helm_release_values')
    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value='stx-oidc-client-app')
    def test_get_dex_client_secret_default_when_secret_key_absent(
            self, _, mock_get_helm_values):
        """A staticClient with no secret key falls back to the default."""
        mock_get_helm_values.return_value = {
            'config': {
                'staticClients': [
                    {'id': 'stx-oidc-client-app', 'redirectURIs': []}
                ]
            }
        }

        result = app_utils.get_dex_client_secret()

        self.assertEqual(result, app_constants.DEX_CLIENT_SECRET_DEFAULT)

    @mock.patch('k8sapp_openstack.utils._get_helm_release_values')
    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value='stx-oidc-client-app')
    def test_update_dex_redirect_uri_preserves_user_overrides(self, _, mock_get_helm_values):
        """Test update_dex_redirect_uri preserves existing user_overrides and adds new URI."""
        mock_get_helm_values.return_value = {
            'config': {
                'staticClients': [{
                    'id': 'stx-oidc-client-app',
                    'secret': 'existing-secret',
                    'redirectURIs': ['https://existing.com/callback']
                }]
            }
        }

        db_mock = mock.Mock()
        db_mock.kube_app_get.return_value.id = 1
        # Existing user_overrides with connectors config
        db_mock.helm_override_get.return_value.user_overrides = \
            "config:\n  connectors:\n    - id: ldap-1\nvolumeMounts:\n  - name: certdir"

        result = app_utils.update_dex_redirect_uri(db_mock, "https://new.com/redirect")

        self.assertTrue(result)
        update_call = db_mock.helm_override_update.call_args
        updated_yaml = update_call[1]['values']['user_overrides']

        # Verify existing config preserved and new URI added
        self.assertIn('connectors', updated_yaml)
        self.assertIn('ldap-1', updated_yaml)
        self.assertIn('volumeMounts', updated_yaml)
        self.assertIn('https://new.com/redirect', updated_yaml)

    @mock.patch('k8sapp_openstack.utils._get_helm_release_values',
                side_effect=KubeApiException(status=503))
    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value='stx-oidc-client-app')
    def test_update_dex_redirect_uri_skips_when_release_unreadable(
            self, _, mock_get_helm_values):
        """An unreadable release skips the update instead of writing.

        A read failure says nothing about whether a matching staticClient
        exists, and the absent case below creates one from scratch with
        the documented placeholder secret. Writing that on a failed read
        would publish the placeholder as a real credential, so the
        function reports failure and leaves the overrides alone.
        """
        db_mock = mock.Mock()
        db_mock.kube_app_get.return_value.id = 1

        result = app_utils.update_dex_redirect_uri(
            db_mock, "https://new.com/redirect")

        self.assertFalse(result)
        db_mock.helm_override_update.assert_not_called()
        db_mock.helm_override_create.assert_not_called()

    @mock.patch('k8sapp_openstack.utils.trigger_oidc_auth_apps_reapply', return_value=True)
    @mock.patch('k8sapp_openstack.utils.update_dex_redirect_uri', return_value=True)
    @mock.patch('k8sapp_openstack.utils.get_keystone_websso_redirect_uri',
                return_value="https://keystone.example.com/redirect")
    @mock.patch('k8sapp_openstack.utils.is_openstack_https_ready', return_value=True)
    @mock.patch('k8sapp_openstack.utils.get_endpoint_domain', return_value="example.com")
    @mock.patch('k8sapp_openstack.utils.is_dex_enabled', return_value=True)
    def test_post_apply_update_dex_redirect_uri(self, *_):
        """Test post_apply_update_dex_redirect_uri orchestrates the full flow."""
        conductor_obj = mock.Mock()
        conductor_obj.dbapi.kube_app_get.return_value.status = constants.APP_APPLY_SUCCESS

        result = app_utils.post_apply_update_dex_redirect_uri(mock.Mock(), conductor_obj)
        self.assertTrue(result)

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_get_storage_backup_priority_list(self, mock_get_values):
        """ Test if get_storage_backup_priority_list works properly
        """
        chart = app_constants.HELM_CHART_CINDER
        mock_get_values.return_value = [
            "netapp-nfs", "ceph", "netapp-iscsi", "netapp-fc"
        ]

        priority_list = app_utils.get_storage_backup_priority_list(chart)
        assert priority_list == ["netapp-nfs", "ceph", "netapp-iscsi", "netapp-fc"]

    def test_check_storage_class_change(self):
        """Test if a change is detected on the storageclass"""
        priority_list = ["ceph", "netapp-fc", "netapp-iscsi", "netapp-nfs"]
        available_backend = {
            "ceph": "general",
            "netapp-nfs": "netapp-nas-backend",
            "netapp-iscsi": "",
            "netapp-fc": "",
        }
        current_storage_class = "netapp-nas-backend"

        result, storageclass = app_utils.check_storageclass_change(
            priority_list,
            available_backend,
            current_storage_class,
        )

        self.assertTrue(result)

    def test_check_storageclass_change_not_changed(self):
        """Test if there is not a change in the storageclass"""
        priority_list = ["ceph", "netapp-fc", "netapp-iscsi", "netapp-nfs"]
        available_backend = {
            "ceph": "general",
            "netapp-nfs": "netapp-nas-backend",
            "netapp-iscsi": "",
            "netapp-fc": "",
        }
        current_storage_class = "general"

        result, storageclass = app_utils.check_storageclass_change(
            priority_list,
            available_backend,
            current_storage_class,
        )

        self.assertFalse(result)

    def test_check_storageclass_change_empty(self):
        """Test that the cuntion returns False when there is no PVC created
        should return that there is not a change in the storageclass"""
        priority_list = ["ceph", "netapp-fc", "netapp-iscsi", "netapp-nfs"]
        available_backend = {
            "ceph": "general",
            "netapp-nfs": "netapp-nas-backend",
            "netapp-iscsi": "",
            "netapp-fc": "",
        }
        # Empty current storage class to simulate no PVC return
        current_storage_class = ""

        result, storageclass = app_utils.check_storageclass_change(
            priority_list,
            available_backend,
            current_storage_class,
        )

        self.assertFalse(result)

    @mock.patch("k8sapp_openstack.utils.LOG")
    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    def test_check_if_namespace_exists_failed(self, mock_send_cmd_response, mock_log_error):
        """Test if check_if_namespace_exists fails as expected"""
        mock_send_cmd_response.side_effect = [Exception()]
        namespace = ""
        result = app_utils.check_if_namespace_exists(namespace)

        self.assertFalse(result)
        mock_log_error.error.assert_called_once()

    @mock.patch("k8sapp_openstack.utils.LOG")
    @mock.patch('k8sapp_openstack.utils.send_cmd_read_response')
    def test_check_if_pvc_exists_in_a_namespace_failed(self, mock_send_cmd_response, mock_log_error):
        """Test if check_if_pvc_exists_in_a_namespace fails as expected"""
        mock_send_cmd_response.side_effect = [Exception()]
        namespace = ""
        result = app_utils.check_if_pvc_exists_in_a_namespace(namespace)

        self.assertFalse(result)
        mock_log_error.error.assert_called_once()

    @mock.patch('os.path.isfile', return_value=True)
    @mock.patch('builtins.open', mock.mock_open(read_data='test-certificate-content'))
    def test_create_host_ca_cert_secret(self, *_):
        """Test creation and update of host CA certificate secret."""
        mock_kube = mock.Mock()
        host_cert = '/var/opt/openstack/certs/storage.pem'
        secret_name = 'secret-ca-cert'
        secret_key = "ca.crt"

        # Test create new secret
        mock_kube.kube_get_secret.return_value = None
        app_utils.create_host_ca_cert_secret(mock_kube, host_cert, secret_name, secret_key)
        mock_kube.kube_create_secret.assert_called_once()
        secret_body = mock_kube.kube_create_secret.call_args[0][1]
        self.assertEqual(secret_body['metadata']['name'], secret_name)

        # Test update existing secret
        mock_kube.reset_mock()
        mock_kube.kube_get_secret.return_value = mock.Mock()
        app_utils.create_host_ca_cert_secret(mock_kube, host_cert, secret_name, secret_key)
        mock_kube.kube_patch_secret.assert_called_once()
        mock_kube.kube_create_secret.assert_not_called()

    def test_create_host_ca_cert_secret_secret_skipped(self):
        """Test secret not created when cert file is missing, empty, or not configured."""
        mock_kube = mock.Mock()
        host_cert = '/var/opt/openstack/certs/storage.pem'
        secret_name = 'secret-ca-cert'
        secret_key = "ca.crt"

        # Test: no host cert configured
        with mock.patch('os.path.isfile', return_value=True):
            app_utils.create_host_ca_cert_secret(mock_kube, '', secret_name, secret_key)
            mock_kube.kube_create_secret.assert_not_called()

        # Test: file not found
        with mock.patch('os.path.isfile', return_value=False):
            app_utils.create_host_ca_cert_secret(mock_kube, host_cert, secret_name, secret_key)
            mock_kube.kube_create_secret.assert_not_called()

        # Test: empty file
        with mock.patch('os.path.isfile', return_value=True):
            with mock.patch('builtins.open', mock.mock_open(read_data='')):
                app_utils.create_host_ca_cert_secret(mock_kube, host_cert, secret_name, secret_key)
                mock_kube.kube_create_secret.assert_not_called()

    # ------------------------------------------------------------------
    # Certificate file fallback when the platform no longer defines the
    # OPENSTACK_CERT_FILE / OPENSTACK_CERT_KEY_FILE / OPENSTACK_CERT_CA_FILE
    # constants (bug condition exploration).
    # ------------------------------------------------------------------

    _REMOVED_PLATFORM_CERT_CONSTANTS = (
        'OPENSTACK_CERT_FILE',
        'OPENSTACK_CERT_KEY_FILE',
        'OPENSTACK_CERT_CA_FILE',
    )
    _CERT_FILE_STATES = ('missing', 'empty', 'present')
    _CERT_PEM = '-----BEGIN CERTIFICATE-----\nfake\n-----END CERTIFICATE-----\n'
    _CERT_PATH_OVERRIDES = {
        'openstackCertificateFile': '/var/opt/openstack/certs/override-cert.pem',
        'openstackCertificateKeyFile': '/var/opt/openstack/certs/override-key.pem',
        'openstackCertificateCAFile': '/var/opt/openstack/certs/override-ca.pem',
    }

    def _platform_constants_without_cert_files(self):
        """Build a copy of sysinv.common.constants minus the removed names.

        The real module is left untouched; the copy is patched in place of
        the `constants` name used by k8sapp_openstack.utils.
        """
        stub = types.ModuleType(constants.__name__)
        for name, value in vars(constants).items():
            if name not in self._REMOVED_PLATFORM_CERT_CONSTANTS:
                setattr(stub, name, value)
        for name in self._REMOVED_PLATFORM_CERT_CONSTANTS:
            self.assertFalse(hasattr(stub, name))
        return stub

    def _run_cert_fallback(self, func, user_overrides, file_state):
        """Run `func` under the removed-constants condition.

        :param func: callable under test
        :param user_overrides: dict of clients chart user overrides, or None
        :param file_state: one of 'missing', 'empty', 'present'
        :returns: (result, list of paths passed to os.path.isfile)
        """
        result, checked_paths, _ = self._run_cert_resolution(
            func, user_overrides, file_state, stub_constants=True)
        return result, checked_paths

    def _run_cert_resolution(self, func, user_overrides, file_state,
                             secret_data=None, stub_constants=False):
        """Run `func` with controlled overrides, secret, and file state.

        Overrides flow through the real _get_value_from_application: only the
        DB lookup, the app lookup, the tls-public secret, and file access are
        mocked. No real certificate path is touched.

        :param func: callable under test
        :param user_overrides: dict of clients chart user overrides, or None
        :param file_state: one of 'missing', 'empty', 'present'
        :param secret_data: dict used as the tls-public secret `data`, or
                            None for no usable secret
        :param stub_constants: if True, replace the platform constants used
                               by k8sapp_openstack.utils with a copy lacking
                               the removed certificate names; if False, use
                               the real module
        :returns: (result, paths passed to os.path.isfile,
                   paths passed to open)
        """
        mock_db = mock.MagicMock()
        mock_db.helm_override_get.return_value = mock.MagicMock(
            user_overrides=(yaml.dump(user_overrides)
                            if user_overrides is not None else None))

        mock_kube = mock.MagicMock()
        if secret_data is None:
            # Secret absent: object without a `data` attribute.
            mock_kube.kube_get_secret.return_value = mock.Mock(spec=[])
        else:
            mock_kube.kube_get_secret.return_value = mock.Mock(
                data=secret_data)

        checked_paths = []

        def _isfile(path):
            checked_paths.append(path)
            return file_state != 'missing'

        read_data = self._CERT_PEM if file_state == 'present' else ''
        mock_file = mock.mock_open(read_data=read_data)

        patches = [
            mock.patch('k8sapp_openstack.utils.dbapi.get_instance',
                       return_value=mock_db),
            mock.patch('k8sapp_openstack.utils.find_openstack_app',
                       return_value=mock.MagicMock(id=1)),
            mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator',
                       return_value=mock_kube),
            mock.patch('k8sapp_openstack.utils.os.path.isfile',
                       side_effect=_isfile),
            mock.patch('builtins.open', mock_file),
        ]
        if stub_constants:
            patches.append(mock.patch(
                'k8sapp_openstack.utils.constants',
                new=self._platform_constants_without_cert_files()))

        with contextlib.ExitStack() as stack:
            for patcher in patches:
                stack.enter_context(patcher)
            result = func()

        opened_paths = [c[0][0] for c in mock_file.call_args_list]
        return result, checked_paths, opened_paths

    def _assert_cert_fallback_result(self, result, file_state):
        """Assert the expected fallback result for a given file state."""
        self.assertEqual(
            {app_constants.OPENSTACK_CERT,
             app_constants.OPENSTACK_CERT_KEY,
             app_constants.OPENSTACK_CERT_CA},
            set(result.keys()))
        expected = {
            'missing': None,
            'empty': '',
            'present': self._CERT_PEM,
        }[file_state]
        for key in (app_constants.OPENSTACK_CERT,
                    app_constants.OPENSTACK_CERT_KEY,
                    app_constants.OPENSTACK_CERT_CA):
            self.assertEqual(expected, result[key])

    def test_cert_files_fallback_direct_without_platform_constants(self):
        """Bug condition 1: direct call to _get_openstack_certificate_files().

        Enumerates path override present/absent x file missing/empty/present.
        """
        for overrides in (None, dict(self._CERT_PATH_OVERRIDES)):
            for file_state in self._CERT_FILE_STATES:
                with self.subTest(override=overrides is not None,
                                  file_state=file_state):
                    result, _ = self._run_cert_fallback(
                        app_utils._get_openstack_certificate_files,
                        overrides, file_state)
                    self._assert_cert_fallback_result(result, file_state)

    def test_cert_values_except_fallback_without_platform_constants(self):
        """Bug condition 2: no tls-public secret and no override.

        get_openstack_certificate_values() reaches the file fallback from its
        except block. Enumerates file missing/empty/present.
        """
        for file_state in self._CERT_FILE_STATES:
            with self.subTest(file_state=file_state):
                result, _ = self._run_cert_fallback(
                    app_utils.get_openstack_certificate_values,
                    None, file_state)
                self._assert_cert_fallback_result(result, file_state)

    def test_cert_values_force_read_without_platform_constants(self):
        """Bug condition 3: forceReadCertificateFiles is true.

        get_openstack_certificate_values() calls the file fallback directly.
        Enumerates path override present/absent x file missing/empty/present.
        """
        for with_paths in (False, True):
            overrides = {'forceReadCertificateFiles': True}
            if with_paths:
                overrides.update(self._CERT_PATH_OVERRIDES)
            for file_state in self._CERT_FILE_STATES:
                with self.subTest(path_override=with_paths,
                                  file_state=file_state):
                    result, _ = self._run_cert_fallback(
                        app_utils.get_openstack_certificate_values,
                        overrides, file_state)
                    self._assert_cert_fallback_result(result, file_state)

    def test_cert_files_with_cert_override_without_platform_constants(self):
        """Bug condition 4: a valid openstackCertificateFile override exists.

        The override must be the path that is read, which requires the
        default_value arguments to be resolvable. Enumerates file
        missing/empty/present.
        """
        cert_override = self._CERT_PATH_OVERRIDES['openstackCertificateFile']
        overrides = {'openstackCertificateFile': cert_override}
        for file_state in self._CERT_FILE_STATES:
            with self.subTest(file_state=file_state):
                result, checked_paths = self._run_cert_fallback(
                    app_utils._get_openstack_certificate_files,
                    overrides, file_state)
                self._assert_cert_fallback_result(result, file_state)
                self.assertIn(cert_override, checked_paths)

    # ------------------------------------------------------------------
    # Preservation: secret, override, and file-read behavior of the
    # certificate resolution, observed with the real platform constants.
    # ------------------------------------------------------------------

    # Literal default paths, deliberately not read from any constants
    # module so the assertion holds regardless of where they are defined.
    _CERT_DEFAULT_PATHS = (
        '/etc/ssl/private/openstack/cert.pem',
        '/etc/ssl/private/openstack/key.pem',
        '/etc/ssl/private/openstack/ca-cert.pem',
    )
    _SECRET_CRT = 'secret-tls-crt'
    _SECRET_KEY = 'secret-tls-key'
    _SECRET_CA = 'secret-ca-crt'

    def _tls_secret_data(self, with_ca):
        data = {
            'tls.crt': base64.encode_as_text(self._SECRET_CRT),
            'tls.key': base64.encode_as_text(self._SECRET_KEY),
        }
        if with_ca:
            data['ca.crt'] = base64.encode_as_text(self._SECRET_CA)
        return data

    def _expected_cert_resolution(self, secret_with_ca, override,
                                  file_state):
        """Expected (result, isfile paths, open paths) on unfixed code.

        :param secret_with_ca: None for no secret, else bool for ca.crt
        :param override: True if clients chart path overrides are set
        :param file_state: one of 'missing', 'empty', 'present'
        """
        keys = (app_constants.OPENSTACK_CERT,
                app_constants.OPENSTACK_CERT_KEY,
                app_constants.OPENSTACK_CERT_CA)
        if secret_with_ca is not None:
            values = (self._SECRET_CRT, self._SECRET_KEY,
                      self._SECRET_CA if secret_with_ca else None)
            return dict(zip(keys, values)), [], []

        if override:
            paths = [self._CERT_PATH_OVERRIDES['openstackCertificateFile'],
                     self._CERT_PATH_OVERRIDES['openstackCertificateKeyFile'],
                     self._CERT_PATH_OVERRIDES['openstackCertificateCAFile']]
        else:
            paths = list(self._CERT_DEFAULT_PATHS)
        content = {'missing': None, 'empty': '',
                   'present': self._CERT_PEM}[file_state]
        opened = [] if file_state == 'missing' else list(paths)
        return dict.fromkeys(keys, content), paths, opened

    def _cert_resolution_mismatches(self, func, secret_with_ca, override,
                                    file_state):
        """Run one combination with the real constants; return mismatches."""
        user_overrides = (dict(self._CERT_PATH_OVERRIDES) if override
                          else None)
        secret_data = (None if secret_with_ca is None
                       else self._tls_secret_data(secret_with_ca))
        observed = self._run_cert_resolution(
            func, user_overrides, file_state, secret_data=secret_data,
            stub_constants=False)
        expected = self._expected_cert_resolution(
            secret_with_ca, override, file_state)
        combo = 'secret=%s override=%s file=%s' % (
            {None: 'absent', True: 'with-ca', False: 'no-ca'}[secret_with_ca],
            override, file_state)
        mismatches = []
        for label, exp, obs in zip(('result', 'isfile', 'open'),
                                   expected, observed):
            if exp != obs:
                mismatches.append('%s: %s expected %r, observed %r'
                                  % (combo, label, exp, obs))
        return mismatches

    def _assert_real_platform_constants(self):
        """Guard: preservation runs against the real constants module.

        Whether the platform still defines the removed certificate names
        depends on the platform version, so only the module identity is
        checked here.
        """
        self.assertIs(constants, app_utils.constants)

    def test_cert_resolution_preserved_secret_override_file_matrix(self):
        """Preservation over secret x override x file state (12 combos).

        Precedence is secret -> path override -> default path -> file
        contents or None. Every combination is evaluated before asserting,
        so one mismatch does not hide the others.
        """
        self._assert_real_platform_constants()
        mismatches = []
        count = 0
        for secret_with_ca in (None, True):
            for override in (False, True):
                for file_state in self._CERT_FILE_STATES:
                    count += 1
                    mismatches.extend(self._cert_resolution_mismatches(
                        app_utils.get_openstack_certificate_values,
                        secret_with_ca, override, file_state))
        self.assertEqual(12, count)
        self.assertEqual([], mismatches)

    def test_cert_resolution_preserved_secret_without_ca(self):
        """Secret with tls.crt/tls.key but no ca.crt: CA is None.

        The file fallback is not invoked for any override x file state.
        """
        self._assert_real_platform_constants()
        mismatches = []
        for override in (False, True):
            for file_state in self._CERT_FILE_STATES:
                mismatches.extend(self._cert_resolution_mismatches(
                    app_utils.get_openstack_certificate_values,
                    False, override, file_state))
        self.assertEqual([], mismatches)

    def test_cert_files_preserved_paths_and_contents(self):
        """Direct fallback call: override paths when set, else exact defaults.

        Missing file -> None, existing empty file -> "", otherwise contents.
        """
        self._assert_real_platform_constants()
        mismatches = []
        for override in (False, True):
            for file_state in self._CERT_FILE_STATES:
                mismatches.extend(self._cert_resolution_mismatches(
                    app_utils._get_openstack_certificate_files,
                    None, override, file_state))
        self.assertEqual([], mismatches)

    def test_cert_default_paths_match_clients_chart_values(self):
        """The plugin defaults match the clients chart values.yaml defaults.

        The plugin never reads the chart values.yaml, so both copies must be
        kept in sync by hand. The chart tree is not part of the package
        source used for the Debian build, so the test is skipped there.
        """
        repo_root = os.path.abspath(os.path.join(
            os.path.dirname(__file__), '..', '..', '..', '..', '..'))
        chart_tree = os.path.join(repo_root, 'stx-openstack-helm-fluxcd')
        if not os.path.isdir(chart_tree):
            self.skipTest('clients chart is not available in this source tree')

        values_file = os.path.join(
            chart_tree, 'stx-openstack-helm-fluxcd', 'helm-charts',
            'clients', 'values.yaml')
        with open(values_file) as f:
            values = yaml.safe_load(f)

        self.assertEqual(
            {
                'openstackCertificateFile':
                    app_constants.OPENSTACK_CERT_FILE_DEFAULT,
                'openstackCertificateKeyFile':
                    app_constants.OPENSTACK_CERT_KEY_FILE_DEFAULT,
                'openstackCertificateCAFile':
                    app_constants.OPENSTACK_CERT_CA_FILE_DEFAULT,
            },
            {
                'openstackCertificateFile':
                    values.get('openstackCertificateFile'),
                'openstackCertificateKeyFile':
                    values.get('openstackCertificateKeyFile'),
                'openstackCertificateCAFile':
                    values.get('openstackCertificateCAFile'),
            })

    def test_get_value_from_application_preserved_non_cert_key(self):
        """_get_value_from_application for forceReadCertificateFiles.

        Returns the override when set (including a false value) and the
        default when the override, the key, or the database is absent.
        """
        default = 'default-sentinel'
        cases = (
            ('override true', {'forceReadCertificateFiles': True}, True),
            ('override false', {'forceReadCertificateFiles': False}, False),
            ('no user overrides', None, default),
            ('key not overridden', dict(self._CERT_PATH_OVERRIDES), default),
        )
        mismatches = []
        for label, user_overrides, expected in cases:
            mock_db = mock.MagicMock()
            mock_db.helm_override_get.return_value = mock.MagicMock(
                user_overrides=(yaml.dump(user_overrides)
                                if user_overrides is not None else None))
            with mock.patch('k8sapp_openstack.utils.dbapi.get_instance',
                            return_value=mock_db), \
                    mock.patch('k8sapp_openstack.utils.find_openstack_app',
                               return_value=mock.MagicMock(id=1)):
                observed = app_utils._get_value_from_application(
                    default_value=default,
                    chart_name=app_constants.HELM_CHART_CLIENTS,
                    override_name='forceReadCertificateFiles')
            if observed != expected:
                mismatches.append('%s: expected %r, observed %r'
                                  % (label, expected, observed))

        with mock.patch('k8sapp_openstack.utils.dbapi.get_instance',
                        return_value=None):
            observed = app_utils._get_value_from_application(
                default_value=default,
                chart_name=app_constants.HELM_CHART_CLIENTS,
                override_name='forceReadCertificateFiles')
        if observed != default:
            mismatches.append('no database: expected %r, observed %r'
                              % (default, observed))
        self.assertEqual([], mismatches)


class StorageCACertSecretTest(dbbase.ControllerHostTestCase):
    """Tests for storage CA certificate secret management functions."""

    def setUp(self):
        super(StorageCACertSecretTest, self).setUp()

    @mock.patch('k8sapp_openstack.utils.create_host_ca_cert_secret')
    @mock.patch('k8sapp_openstack.utils.get_storage_tls_host_cert')
    def test_create_storage_ca_cert_secret(self, mock_host_cert, mock_create_secret):
        """Tests the driver function for creation of storage CA certificate secret."""
        host_cert = "/fake/path/ca.crt"
        mock_host_cert.return_value = host_cert
        mock_kube = mock.Mock()
        app_utils.create_storage_ca_cert_secret(mock_kube)
        mock_create_secret.assert_called_with(
            mock_kube, host_cert,
            app_constants.STORAGE_CA_CERT_SECRET_NAME,
            app_constants.STORAGE_CA_CERT_SECRET_KEY
        )

    @mock.patch('k8sapp_openstack.utils.create_storage_ca_cert_secret')
    def test_create_netapp_ca_cert_secret_deprecated_wrapper(self, mock_create_storage_secret):
        """Test deprecated NetApp-named create wrapper uses storage CA implementation."""
        mock_kube = mock.Mock()

        app_utils.create_netapp_ca_cert_secret(mock_kube)

        mock_create_storage_secret.assert_called_once_with(mock_kube)

    def test_migrate_legacy_netapp_ca_cert_secret(self):
        """Test migration from legacy netapp-ca-cert to storage-ca-cert."""
        mock_kube = mock.Mock()
        old_secret = mock.Mock()
        old_secret.data = {app_constants.STORAGE_CA_CERT_SECRET_KEY: 'encoded-cert'}
        old_secret.type = constants.K8S_SECRET_TYPE_OPAQUE
        mock_kube.kube_get_secret.side_effect = [old_secret, None]

        app_utils.migrate_legacy_netapp_ca_cert_secret(mock_kube)

        mock_kube.kube_create_secret.assert_called_once()
        secret_body = mock_kube.kube_create_secret.call_args[0][1]
        self.assertEqual(secret_body['metadata']['name'], app_constants.STORAGE_CA_CERT_SECRET_NAME)
        self.assertEqual(secret_body['data'], old_secret.data)

    def test_migrate_legacy_netapp_ca_cert_secret_skipped(self):
        """Test migration is skipped when old secret is absent or new secret exists."""
        mock_kube = mock.Mock()

        mock_kube.kube_get_secret.side_effect = [None, None]
        app_utils.migrate_legacy_netapp_ca_cert_secret(mock_kube)
        mock_kube.kube_create_secret.assert_not_called()

        mock_kube.reset_mock()
        mock_kube.kube_get_secret.side_effect = [mock.Mock(), mock.Mock()]
        app_utils.migrate_legacy_netapp_ca_cert_secret(mock_kube)
        mock_kube.kube_create_secret.assert_not_called()

        mock_kube.reset_mock()
        mock_kube.kube_get_secret.side_effect = [mock.Mock(), None]
        app_utils.migrate_legacy_netapp_ca_cert_secret(mock_kube)
        mock_kube.kube_create_secret.assert_not_called()

    @mock.patch('sysinv.common.kubernetes.KubeOperator')
    def test_delete_storage_ca_cert_secret(self, mock_kube_operator):
        """Test deletion of storage and deprecated NetApp CA certificate secrets."""
        mock_kube = mock_kube_operator.return_value

        # Test: delete existing secrets
        mock_kube.kube_get_secret.side_effect = [mock.Mock(), mock.Mock()]
        app_utils.delete_storage_ca_cert_secret()
        mock_kube.kube_delete_secret.assert_has_calls([
            mock.call(app_constants.STORAGE_CA_CERT_SECRET_NAME, app_constants.HELM_NS_OPENSTACK),
            mock.call(app_constants.NETAPP_CA_CERT_SECRET_NAME, app_constants.HELM_NS_OPENSTACK),
        ])

        # Test: skip deletion when secrets don't exist
        mock_kube.reset_mock()
        mock_kube.kube_get_secret.side_effect = [None, None]
        app_utils.delete_storage_ca_cert_secret()
        mock_kube.kube_delete_secret.assert_not_called()

    @mock.patch('k8sapp_openstack.utils.delete_storage_ca_cert_secret')
    def test_delete_netapp_ca_cert_secret_deprecated_wrapper(self, mock_delete_storage_secret):
        """Test deprecated NetApp-named delete wrapper uses storage CA implementation."""
        app_utils.delete_netapp_ca_cert_secret()

        mock_delete_storage_secret.assert_called_once_with()

    @mock.patch('sysinv.common.kubernetes.KubeOperator')
    def test_is_storage_ca_cert_secret_available(self, mock_kube_operator):
        """Test checking if storage or deprecated NetApp CA certificate secret exists."""
        mock_kube = mock_kube_operator.return_value

        # Test: storage secret exists
        mock_kube.kube_get_secret.side_effect = [mock.Mock()]
        self.assertTrue(app_utils.is_storage_ca_cert_secret_available())

        # Test: deprecated NetApp secret exists
        mock_kube.kube_get_secret.side_effect = [None, mock.Mock()]
        self.assertTrue(app_utils.is_storage_ca_cert_secret_available())

        # Test: secrets don't exist
        mock_kube.kube_get_secret.side_effect = [None, None]
        self.assertFalse(app_utils.is_storage_ca_cert_secret_available())

        # Test: exception handling
        mock_kube.kube_get_secret.side_effect = Exception("Kubernetes error")
        self.assertFalse(app_utils.is_storage_ca_cert_secret_available())

    @mock.patch('k8sapp_openstack.utils.is_storage_ca_cert_secret_available', return_value=True)
    def test_is_netapp_ca_cert_secret_available_deprecated_wrapper(self, mock_secret_available):
        """Test deprecated NetApp-named availability wrapper uses storage CA implementation."""
        self.assertTrue(app_utils.is_netapp_ca_cert_secret_available())

        mock_secret_available.assert_called_once_with()

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_get_storage_tls_host_cert(self, mock_get_value):
        """Test storage TLS host cert uses new override before deprecated fallback."""
        mock_get_value.return_value = '/var/opt/openstack/certs/storage.pem'
        self.assertEqual('/var/opt/openstack/certs/storage.pem', app_utils.get_storage_tls_host_cert())
        mock_get_value.assert_called_once_with(
            default_value=None,
            chart_name=app_constants.HELM_CHART_CINDER,
            override_name=app_constants.OVERRIDE_STORAGE_TLS_HOST_CERT
        )

        mock_get_value.reset_mock()
        mock_get_value.side_effect = [None, '/var/opt/openstack/certs/netapp.pem']
        self.assertEqual('/var/opt/openstack/certs/netapp.pem', app_utils.get_storage_tls_host_cert())
        self.assertEqual(mock_get_value.call_count, 2)

        mock_get_value.reset_mock()
        mock_get_value.side_effect = [None, None]
        self.assertEqual(app_constants.STORAGE_TLS_DEFAULT_HOST_CERT, app_utils.get_storage_tls_host_cert())
        self.assertEqual(mock_get_value.call_count, 2)

    @mock.patch('k8sapp_openstack.utils._get_value_from_application')
    def test_get_storage_tls_container_certs(self, mock_get_value):
        """Test storage TLS container cert paths normalize new list and deprecated string."""
        mock_get_value.return_value = ['/usr/lib/ssl/cert.pem', '/etc/ssl/certs/storage.pem']
        self.assertEqual(
            ['/usr/lib/ssl/cert.pem', '/etc/ssl/certs/storage.pem'],
            app_utils.get_storage_tls_container_certs()
        )
        mock_get_value.assert_called_once_with(
            default_value=None,
            chart_name=app_constants.HELM_CHART_CINDER,
            override_name=app_constants.OVERRIDE_STORAGE_TLS_CONTAINER_CERT
        )

        mock_get_value.reset_mock()
        mock_get_value.side_effect = [None, '/usr/lib/ssl/cert.pem']
        self.assertEqual(['/usr/lib/ssl/cert.pem'], app_utils.get_storage_tls_container_certs())
        self.assertEqual(mock_get_value.call_count, 2)

        mock_get_value.reset_mock()
        mock_get_value.side_effect = [None, None]
        self.assertEqual(
            app_constants.STORAGE_TLS_DEFAULT_CONTAINER_CERT,
            app_utils.get_storage_tls_container_certs()
        )
        self.assertEqual(mock_get_value.call_count, 2)

    @mock.patch('k8sapp_openstack.utils.get_endpoint_domain', return_value="example.com")
    @mock.patch('k8sapp_openstack.utils.check_dex_healthy', return_value=True)
    @mock.patch('k8sapp_openstack.utils.oidc_parameters_exist', return_value=True)
    @mock.patch('k8sapp_openstack.utils.is_user_overrides_available', return_value=False)
    @mock.patch('sysinv.db.api.get_instance')
    def test_auto_config_dex_federation_success(self, *_):
        """Test auto_config_dex_federation returns True when all conditions are met."""
        result = app_utils.auto_config_dex_federation()
        self.assertTrue(result)

    @mock.patch('k8sapp_openstack.utils.get_endpoint_domain', return_value="")
    @mock.patch('k8sapp_openstack.utils.check_dex_healthy', return_value=True)
    @mock.patch('k8sapp_openstack.utils.oidc_parameters_exist', return_value=True)
    @mock.patch('k8sapp_openstack.utils.is_user_overrides_available', return_value=False)
    @mock.patch('sysinv.db.api.get_instance')
    def test_auto_config_dex_federation_no_endpoint(self, *_):
        """Test auto_config_dex_federation returns False when endpoint domain is not configured."""
        result = app_utils.auto_config_dex_federation()
        self.assertFalse(result)

    @mock.patch('k8sapp_openstack.utils.get_endpoint_domain', return_value="example.com")
    @mock.patch('k8sapp_openstack.utils.check_dex_healthy', return_value=False)
    @mock.patch('k8sapp_openstack.utils.oidc_parameters_exist', return_value=True)
    @mock.patch('k8sapp_openstack.utils.is_user_overrides_available', return_value=False)
    @mock.patch('sysinv.db.api.get_instance')
    def test_auto_config_dex_federation_no_healthy_dex(self, *_):
        """Test auto_config_dex_federation returns False when Dex is not healthy."""
        result = app_utils.auto_config_dex_federation()
        self.assertFalse(result)

    @mock.patch('k8sapp_openstack.utils.get_endpoint_domain', return_value="example.com")
    @mock.patch('k8sapp_openstack.utils.check_dex_healthy', return_value=True)
    @mock.patch('k8sapp_openstack.utils.oidc_parameters_exist', return_value=False)
    @mock.patch('k8sapp_openstack.utils.is_user_overrides_available', return_value=False)
    @mock.patch('sysinv.db.api.get_instance')
    def test_auto_config_dex_federation_no_OIDC_parameters(self, *_):
        """Test auto_config_dex_federation returns False when OIDC parameters are missing."""
        result = app_utils.auto_config_dex_federation()
        self.assertFalse(result)

    @mock.patch('k8sapp_openstack.utils._get_value_from_application', return_value=False)
    @mock.patch('k8sapp_openstack.utils.get_endpoint_domain', return_value="example.com")
    @mock.patch('k8sapp_openstack.utils.check_dex_healthy', return_value=True)
    @mock.patch('k8sapp_openstack.utils.oidc_parameters_exist', return_value=True)
    @mock.patch('k8sapp_openstack.utils.is_user_overrides_available', return_value=True)
    @mock.patch('sysinv.db.api.get_instance')
    def test_auto_config_dex_federation_user_override_disable_dex(self, *_):
        """Test auto_config_dex_federation returns False when user override disables dex federation."""
        result = app_utils.auto_config_dex_federation()
        self.assertFalse(result)


class TestRecoverServer(dbbase.ControllerHostTestCase):
    """Tests for _recover_server function."""

    def setUp(self):
        super(TestRecoverServer, self).setUp()
        self.session = mock.MagicMock()
        self.nova_url = "http://nova-api.openstack.svc.cluster.local:8774/v2.1"
        self.server_id = "test-server-uuid"

    def _mock_status_response(self, status):
        resp = mock.MagicMock()
        resp.json.return_value = {'server': {'status': status}}
        return resp

    @mock.patch('k8sapp_openstack.utils.time.sleep')
    def test_recover_server_success(self, mock_sleep):
        """Test successful recovery sequence."""
        self.session.get.side_effect = [
            self._mock_status_response(app_constants.NOVA_SERVER_ACTIVE),
            self._mock_status_response(app_constants.NOVA_SERVER_SHUTOFF),
            self._mock_status_response(app_constants.NOVA_SERVER_SHELVED_OFFLOADED),
            self._mock_status_response(app_constants.NOVA_SERVER_ACTIVE),
        ]

        result = app_utils._recover_server(
            self.session, self.nova_url, self.server_id)

        self.assertTrue(result)
        self.assertEqual(self.session.post.call_count, 4)

    @mock.patch('k8sapp_openstack.utils.time.sleep')
    def test_recover_server_post_fails(self, mock_sleep):
        """Test recovery fails when action POST raises exception."""
        self.session.post.side_effect = Exception("connection refused")

        result = app_utils._recover_server(
            self.session, self.nova_url, self.server_id)

        self.assertFalse(result)
        self.assertEqual(self.session.post.call_count, 1)

    @mock.patch('k8sapp_openstack.utils.time.sleep')
    def test_recover_server_timeout_waiting_status(self, mock_sleep):
        """Test recovery fails when VM never reaches expected status."""
        self.session.get.return_value = \
            self._mock_status_response(app_constants.NOVA_SERVER_ERROR)

        result = app_utils._recover_server(
            self.session, self.nova_url, self.server_id)

        self.assertFalse(result)

    @mock.patch('k8sapp_openstack.utils.time.sleep')
    def test_recover_server_auto_resumed(self, mock_sleep):
        """Test recovery succeeds when compute auto-resumes after reset-state."""
        self.session.get.side_effect = [
            self._mock_status_response(app_constants.NOVA_SERVER_ACTIVE),
            # After os-stop, VM is ACTIVE (compute reconnected storage)
            self._mock_status_response(app_constants.NOVA_SERVER_ACTIVE),
        ]

        result = app_utils._recover_server(
            self.session, self.nova_url, self.server_id)

        self.assertTrue(result)
        # Only 2 POSTs: os-resetState and os-stop (no shelve/unshelve needed)
        self.assertEqual(self.session.post.call_count, 2)


class TestRecoverErrorServers(dbbase.ControllerHostTestCase):
    """Tests for recover_error_servers and _recover_error_servers_worker."""

    def setUp(self):
        super(TestRecoverErrorServers, self).setUp()
        self.conductor_obj = mock.MagicMock()

    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value=4)
    @mock.patch('k8sapp_openstack.utils._recover_server', return_value=True)
    @mock.patch('k8sapp_openstack.utils.time.sleep')
    @mock.patch('keystoneauth1.session.Session')
    @mock.patch('keystoneauth1.identity.v3.Password')
    @mock.patch('oslo_config.cfg.CONF')
    def test_recover_error_servers_with_error_vms(
        self, mock_conf, mock_auth, mock_session_cls,
        mock_sleep, mock_recover, mock_get_value
    ):
        """Test recovery is triggered for VMs in ERROR state."""
        mock_conf.__getitem__ = mock.MagicMock(return_value=mock.MagicMock(
            username='admin', user_domain_name='Default',
            project_name='admin', project_domain_name='Default'))

        mock_session = mock_session_cls.return_value
        error_response = mock.MagicMock()
        error_response.json.return_value = {
            'servers': [{'id': 'vm-1'}, {'id': 'vm-2'}]
        }
        mock_session.get.side_effect = [
            mock.MagicMock(),  # readiness check
            error_response,    # list error servers
        ]

        app_utils._recover_error_servers_worker(self.conductor_obj)

        self.assertEqual(mock_recover.call_count, 2)
        mock_recover.assert_any_call(mock_session, mock.ANY, 'vm-1')
        mock_recover.assert_any_call(mock_session, mock.ANY, 'vm-2')

    @mock.patch('k8sapp_openstack.utils._recover_server')
    @mock.patch('k8sapp_openstack.utils.time.sleep')
    @mock.patch('keystoneauth1.session.Session')
    @mock.patch('keystoneauth1.identity.v3.Password')
    @mock.patch('oslo_config.cfg.CONF')
    def test_recover_error_servers_no_error_vms(
        self, mock_conf, mock_auth, mock_session_cls,
        mock_sleep, mock_recover
    ):
        """Test no recovery when no VMs in ERROR state."""
        mock_conf.__getitem__ = mock.MagicMock(return_value=mock.MagicMock(
            username='admin', user_domain_name='Default',
            project_name='admin', project_domain_name='Default'))

        mock_session = mock_session_cls.return_value
        empty_response = mock.MagicMock()
        empty_response.json.return_value = {'servers': []}
        mock_session.get.side_effect = [
            mock.MagicMock(),  # readiness check
            empty_response,    # list error servers (empty)
        ]

        app_utils._recover_error_servers_worker(self.conductor_obj)

        mock_recover.assert_not_called()

    @mock.patch('k8sapp_openstack.utils.time.sleep')
    @mock.patch('keystoneauth1.session.Session')
    @mock.patch('keystoneauth1.identity.v3.Password')
    @mock.patch('oslo_config.cfg.CONF')
    def test_recover_error_servers_nova_not_available(
        self, mock_conf, mock_auth, mock_session_cls, mock_sleep
    ):
        """Test graceful skip when Nova API is not responsive."""
        mock_conf.__getitem__ = mock.MagicMock(return_value=mock.MagicMock(
            username='admin', user_domain_name='Default',
            project_name='admin', project_domain_name='Default'))

        mock_session = mock_session_cls.return_value
        mock_session.get.side_effect = Exception("connection refused")

        app_utils._recover_error_servers_worker(self.conductor_obj)

    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value=4)
    @mock.patch('k8sapp_openstack.utils._recover_server')
    @mock.patch('k8sapp_openstack.utils.time.sleep')
    @mock.patch('keystoneauth1.session.Session')
    @mock.patch('keystoneauth1.identity.v3.Password')
    @mock.patch('oslo_config.cfg.CONF')
    def test_recover_error_servers_partial_failure(
        self, mock_conf, mock_auth, mock_session_cls,
        mock_sleep, mock_recover, mock_get_value
    ):
        """Test that failure to recover one VM does not block others."""
        mock_conf.__getitem__ = mock.MagicMock(return_value=mock.MagicMock(
            username='admin', user_domain_name='Default',
            project_name='admin', project_domain_name='Default'))

        mock_session = mock_session_cls.return_value
        error_response = mock.MagicMock()
        error_response.json.return_value = {
            'servers': [{'id': 'vm-1'}, {'id': 'vm-2'}]
        }
        mock_session.get.side_effect = [
            mock.MagicMock(),  # readiness check
            error_response,    # list error servers
        ]

        mock_recover.side_effect = [False, True]

        app_utils._recover_error_servers_worker(self.conductor_obj)

        self.assertEqual(mock_recover.call_count, 2)


class TestIsStrictBackend(dbbase.ControllerHostTestCase):
    """Tests for is_strict_backend() classification helper."""

    def test_ceph_is_strict(self):
        """Ceph backend is classified as strict."""
        self.assertTrue(app_utils.is_strict_backend("ceph"))

    def test_netapp_nfs_is_strict(self):
        """NetApp NFS backend is classified as strict."""
        self.assertTrue(app_utils.is_strict_backend("netapp-nfs"))

    def test_netapp_iscsi_is_strict(self):
        """NetApp iSCSI backend is classified as strict."""
        self.assertTrue(app_utils.is_strict_backend("netapp-iscsi"))

    def test_netapp_fc_is_strict(self):
        """NetApp FC backend is classified as strict."""
        self.assertTrue(app_utils.is_strict_backend("netapp-fc"))

    def test_arbitrary_name_is_not_strict(self):
        """An arbitrary ESB name is not classified as strict."""
        self.assertFalse(app_utils.is_strict_backend("my-custom-iscsi"))

    def test_empty_string_is_not_strict(self):
        """Empty string is not classified as strict."""
        self.assertFalse(app_utils.is_strict_backend(""))

    def test_partial_match_is_not_strict(self):
        """A partial match of a strict name is not classified as strict."""
        self.assertFalse(app_utils.is_strict_backend("netapp"))
        self.assertFalse(app_utils.is_strict_backend("ceph-rook"))
        self.assertFalse(app_utils.is_strict_backend("netapp-nfs-extra"))

    def test_case_sensitive(self):
        """Classification is case-sensitive — uppercase variants are ESB."""
        self.assertFalse(app_utils.is_strict_backend("Ceph"))
        self.assertFalse(app_utils.is_strict_backend("NETAPP-NFS"))

    def test_netapp_prefixed_name_is_not_strict(self):
        """A backend name that only shares the netapp prefix is not strict."""
        for base in app_constants.NETAPP_SUPPORTED_BACKENDS:
            name = base + "-backend"
            self.assertFalse(app_utils.is_strict_backend(name))
            self.assertNotIn(name, app_constants.NETAPP_SUPPORTED_BACKENDS)


class TestIsReservedStorageClassName(dbbase.ControllerHostTestCase):
    """Tests for is_reserved_storage_class_name() classifier.

    The reserved set currently is (netapp-nfs, netapp-iscsi, netapp-fc).
    Matching is exact and case-insensitive; ceph is NOT reserved by this
    helper.
    """

    def test_netapp_nfs_is_reserved(self):
        self.assertTrue(app_utils.is_reserved_storage_class_name("netapp-nfs"))

    def test_netapp_iscsi_is_reserved(self):
        self.assertTrue(app_utils.is_reserved_storage_class_name("netapp-iscsi"))

    def test_netapp_fc_is_reserved(self):
        self.assertTrue(app_utils.is_reserved_storage_class_name("netapp-fc"))

    def test_match_is_case_insensitive(self):
        """Operator-provided case variants collide with the canonical name."""
        self.assertTrue(app_utils.is_reserved_storage_class_name("NETAPP-NFS"))
        self.assertTrue(app_utils.is_reserved_storage_class_name("NetApp-Nfs"))
        self.assertTrue(app_utils.is_reserved_storage_class_name("Netapp-ISCSI"))
        self.assertTrue(app_utils.is_reserved_storage_class_name("NETAPP-FC"))

    def test_ceph_is_not_reserved(self):
        """Ceph is a strict backend but is NOT in the reserved set."""
        self.assertFalse(app_utils.is_reserved_storage_class_name("ceph"))
        self.assertFalse(app_utils.is_reserved_storage_class_name("ceph-rook"))

    def test_arbitrary_name_is_not_reserved(self):
        self.assertFalse(
            app_utils.is_reserved_storage_class_name("dell-powerstore-iscsi"))
        self.assertFalse(
            app_utils.is_reserved_storage_class_name("my-custom-nfs"))

    def test_partial_match_is_not_reserved(self):
        """Only exact matches collide — substrings and extensions do not."""
        self.assertFalse(app_utils.is_reserved_storage_class_name("netapp"))
        self.assertFalse(
            app_utils.is_reserved_storage_class_name("netapp-nfs-extra"))
        self.assertFalse(app_utils.is_reserved_storage_class_name("my-netapp-nfs"))

    def test_empty_and_non_string_are_not_reserved(self):
        """Non-string / empty payloads collapse to False (safe caller contract)."""
        self.assertFalse(app_utils.is_reserved_storage_class_name(""))
        self.assertFalse(app_utils.is_reserved_storage_class_name(None))
        self.assertFalse(app_utils.is_reserved_storage_class_name(123))
        self.assertFalse(app_utils.is_reserved_storage_class_name(["netapp-nfs"]))


class TestGetAvailableVolumeBackendsESB(dbbase.ControllerHostTestCase):
    """Tests for ESB (Extended Storage Backend) entries in get_available_volume_backends()."""

    @mock.patch("k8sapp_openstack.utils.check_ceph_backends",
                return_value={app_constants.CEPH_ROOK_BACKEND_NAME: False,
                              app_constants.CEPH_BACKEND_NAME: False})
    @mock.patch("k8sapp_openstack.utils.check_netapp_backends",
                return_value={app_constants.NETAPP_NFS_BACKEND_NAME: False,
                              app_constants.NETAPP_ISCSI_BACKEND_NAME: False,
                              app_constants.NETAPP_FC_BACKEND_NAME: False})
    @mock.patch("k8sapp_openstack.utils.get_rook_ceph_rbd_storage_class_name",
                return_value="")
    @mock.patch("k8sapp_openstack.utils.get_netapp_storage_class_name",
                return_value="")
    @mock.patch("k8sapp_openstack.utils.get_enabled_storage_backends_from_override",
                return_value=["ceph", "my-custom-iscsi", "my-nfs-backend"])
    @mock.patch("k8sapp_openstack.utils._get_value_from_application")
    def test_esb_entries_appear_with_correct_storage_class(
        self, mock_get_value, *_
    ):
        """ESB entries from backends_conf appear in the returned dict."""
        def get_value_side_effect(default_value, chart_name, override_name):
            if override_name == "storage_conf.backends_conf":
                return [
                    {"name": "my-custom-iscsi", "k8s_storage_class": "custom-sc"},
                    {"name": "my-nfs-backend", "k8s_storage_class": "nfs-sc"},
                ]
            return default_value

        mock_get_value.side_effect = get_value_side_effect

        result = app_utils.get_available_volume_backends()

        self.assertEqual(result["my-custom-iscsi"], "custom-sc")
        self.assertEqual(result["my-nfs-backend"], "nfs-sc")

    @mock.patch("k8sapp_openstack.utils.check_ceph_backends",
                return_value={app_constants.CEPH_ROOK_BACKEND_NAME: False,
                              app_constants.CEPH_BACKEND_NAME: False})
    @mock.patch("k8sapp_openstack.utils.check_netapp_backends",
                return_value={app_constants.NETAPP_NFS_BACKEND_NAME: False,
                              app_constants.NETAPP_ISCSI_BACKEND_NAME: False,
                              app_constants.NETAPP_FC_BACKEND_NAME: False})
    @mock.patch("k8sapp_openstack.utils.get_rook_ceph_rbd_storage_class_name",
                return_value="")
    @mock.patch("k8sapp_openstack.utils.get_netapp_storage_class_name",
                return_value="")
    @mock.patch("k8sapp_openstack.utils.get_enabled_storage_backends_from_override",
                return_value=["ceph", "my-iscsi-backend"])
    @mock.patch("k8sapp_openstack.utils._get_value_from_application")
    def test_esb_storage_class_none_variants_are_falsy(self, mock_get_value, *_):
        """All none-like k8s_storage_class values are coerced to empty string.

        Covers:
        - Python None (from YAML null, ~, or empty value)
        - String "none" (from YAML unquoted lowercase none)
        - String "None" (from YAML unquoted capitalized None)
        - Empty string
        - Missing key entirely
        """
        cases = [
            ("Python None (yaml null/~/empty)", None),
            ("string 'none' (yaml unquoted lowercase)", "none"),
            ("string 'None' (yaml unquoted capitalized)", "None"),
            ("empty string", ""),
        ]

        for description, storage_class_value in cases:
            with self.subTest(case=description):
                def get_value_side_effect(
                    default_value, chart_name, override_name,
                    _sc=storage_class_value
                ):
                    if override_name == "storage_conf.backends_conf":
                        return [
                            {"name": "my-iscsi-backend",
                             "k8s_storage_class": _sc},
                        ]
                    return default_value

                mock_get_value.side_effect = get_value_side_effect

                result = app_utils.get_available_volume_backends()

                self.assertIn("my-iscsi-backend", result)
                self.assertEqual(
                    "", result["my-iscsi-backend"],
                    f"Expected empty string for {description}, "
                    f"got: {result['my-iscsi-backend']!r}"
                )
                self.assertFalse(result["my-iscsi-backend"])

    @mock.patch("k8sapp_openstack.utils.check_ceph_backends",
                return_value={app_constants.CEPH_ROOK_BACKEND_NAME: False,
                              app_constants.CEPH_BACKEND_NAME: False})
    @mock.patch("k8sapp_openstack.utils.check_netapp_backends",
                return_value={app_constants.NETAPP_NFS_BACKEND_NAME: False,
                              app_constants.NETAPP_ISCSI_BACKEND_NAME: False,
                              app_constants.NETAPP_FC_BACKEND_NAME: False})
    @mock.patch("k8sapp_openstack.utils.get_rook_ceph_rbd_storage_class_name",
                return_value="")
    @mock.patch("k8sapp_openstack.utils.get_netapp_storage_class_name",
                return_value="")
    @mock.patch("k8sapp_openstack.utils.get_enabled_storage_backends_from_override",
                return_value=["ceph", "my-esb"])
    @mock.patch("k8sapp_openstack.utils._get_value_from_application")
    def test_esb_strict_name_is_silently_ignored(self, mock_get_value, *_):
        """backends_conf entry with a strict backend name is silently ignored."""
        def get_value_side_effect(default_value, chart_name, override_name):
            if override_name == "storage_conf.backends_conf":
                return [
                    {"name": "ceph", "k8s_storage_class": "fake-sc"},
                    {"name": "netapp-nfs", "k8s_storage_class": "fake-sc"},
                    {"name": "my-esb", "k8s_storage_class": "real-sc"},
                ]
            return default_value

        mock_get_value.side_effect = get_value_side_effect

        result = app_utils.get_available_volume_backends()

        # Strict backends should have their normal values (empty — no ceph/netapp available)
        self.assertEqual(result[app_constants.CEPH_BACKEND_NAME], "")
        self.assertEqual(result[app_constants.NETAPP_NFS_BACKEND_NAME], "")
        # ESB entry should be present
        self.assertEqual(result["my-esb"], "real-sc")

    @mock.patch("k8sapp_openstack.utils.check_ceph_backends",
                return_value={app_constants.CEPH_ROOK_BACKEND_NAME: False,
                              app_constants.CEPH_BACKEND_NAME: False})
    @mock.patch("k8sapp_openstack.utils.check_netapp_backends",
                return_value={app_constants.NETAPP_NFS_BACKEND_NAME: False,
                              app_constants.NETAPP_ISCSI_BACKEND_NAME: False,
                              app_constants.NETAPP_FC_BACKEND_NAME: False})
    @mock.patch("k8sapp_openstack.utils.get_rook_ceph_rbd_storage_class_name",
                return_value="")
    @mock.patch("k8sapp_openstack.utils.get_netapp_storage_class_name",
                return_value="")
    @mock.patch("k8sapp_openstack.utils.get_enabled_storage_backends_from_override",
                return_value=["ceph"])
    @mock.patch("k8sapp_openstack.utils._get_value_from_application")
    def test_esb_not_enabled_is_excluded(self, mock_get_value, *_):
        """ESB entry not in storage_backends enabled list is excluded."""
        def get_value_side_effect(default_value, chart_name, override_name):
            if override_name == "storage_conf.backends_conf":
                return [
                    {"name": "my-disabled-backend", "k8s_storage_class": "some-sc"},
                ]
            return default_value

        mock_get_value.side_effect = get_value_side_effect

        result = app_utils.get_available_volume_backends()

        self.assertNotIn("my-disabled-backend", result)

    @mock.patch("k8sapp_openstack.utils.check_ceph_backends",
                return_value={app_constants.CEPH_ROOK_BACKEND_NAME: False,
                              app_constants.CEPH_BACKEND_NAME: False})
    @mock.patch("k8sapp_openstack.utils.check_netapp_backends",
                return_value={app_constants.NETAPP_NFS_BACKEND_NAME: False,
                              app_constants.NETAPP_ISCSI_BACKEND_NAME: False,
                              app_constants.NETAPP_FC_BACKEND_NAME: False})
    @mock.patch("k8sapp_openstack.utils.get_rook_ceph_rbd_storage_class_name",
                return_value="")
    @mock.patch("k8sapp_openstack.utils.get_netapp_storage_class_name",
                return_value="")
    @mock.patch("k8sapp_openstack.utils.get_enabled_storage_backends_from_override",
                return_value=["ceph", "my-esb"])
    @mock.patch("k8sapp_openstack.utils._get_value_from_application")
    def test_esb_missing_storage_class_key_is_empty_string(self, mock_get_value, *_):
        """ESB entry without k8s_storage_class key stores empty string ("").

        When the key is entirely absent, dict.get() returns None,
        which is then coerced to "" by the 'or' fallback.
        """
        def get_value_side_effect(default_value, chart_name, override_name):
            if override_name == "storage_conf.backends_conf":
                return [
                    {"name": "my-esb"},
                ]
            return default_value

        mock_get_value.side_effect = get_value_side_effect

        result = app_utils.get_available_volume_backends()

        self.assertIn("my-esb", result)
        self.assertEqual("", result["my-esb"])


class TestGetBackendProtocol(dbbase.ControllerHostTestCase):
    """Tests for get_backend_protocol() helper."""

    def test_strict_netapp_iscsi(self):
        """Strict netapp-iscsi resolves to 'iscsi'."""
        self.assertEqual(app_utils.get_backend_protocol("netapp-iscsi"), "iscsi")

    def test_strict_netapp_fc(self):
        """Strict netapp-fc resolves to 'fcp'."""
        self.assertEqual(app_utils.get_backend_protocol("netapp-fc"), "fcp")

    def test_strict_netapp_nfs(self):
        """Strict netapp-nfs resolves to 'nfs'."""
        self.assertEqual(app_utils.get_backend_protocol("netapp-nfs"), "nfs")

    def test_strict_ceph(self):
        """Strict ceph resolves to 'rbd'."""
        self.assertEqual(app_utils.get_backend_protocol("ceph"), "rbd")

    @mock.patch("k8sapp_openstack.utils._get_value_from_application")
    def test_esb_backend_resolves_protocol(self, mock_get_value):
        """ESB backend resolves protocol from backends_conf."""
        mock_get_value.return_value = [
            {"name": "dell-powerstore-iscsi", "protocol": "iscsi"},
            {"name": "dell-powerstore-nfs", "protocol": "nfs"},
        ]
        self.assertEqual(
            app_utils.get_backend_protocol("dell-powerstore-iscsi"), "iscsi"
        )
        self.assertEqual(
            app_utils.get_backend_protocol("dell-powerstore-nfs"), "nfs"
        )

    @mock.patch("k8sapp_openstack.utils._get_value_from_application")
    def test_unknown_backend_returns_none(self, mock_get_value):
        """Backend with no match returns None."""
        mock_get_value.return_value = [
            {"name": "some-other-backend", "protocol": "nfs"},
        ]
        self.assertIsNone(app_utils.get_backend_protocol("nonexistent"))

    @mock.patch("k8sapp_openstack.utils._get_value_from_application")
    def test_esb_fcp_protocol(self, mock_get_value):
        """ESB backend with fcp protocol resolves correctly."""
        mock_get_value.return_value = [
            {"name": "netapp-fc-tef", "protocol": "fcp"},
        ]
        self.assertEqual(app_utils.get_backend_protocol("netapp-fc-tef"), "fcp")

    @mock.patch('k8sapp_openstack.utils.get_storage_backends_priority_list')
    @mock.patch('k8sapp_openstack.utils.get_enabled_storage_backends_from_override')
    def test_is_nova_ephemeral_ceph_enabled_returns_false_when_not_priority(
        self, mock_enabled, mock_priority
    ):
        mock_enabled.return_value = [
            app_constants.HOST_PATH_BACKEND_NAME,
            app_constants.NOVA_CEPH_BACKEND_NAME,
        ]
        mock_priority.return_value = [
            app_constants.HOST_PATH_BACKEND_NAME,
            app_constants.NOVA_CEPH_BACKEND_NAME,
        ]

        result = app_utils.is_nova_ephemeral_ceph_enabled()

        self.assertFalse(result)

    @mock.patch('k8sapp_openstack.utils.is_ceph_backend_available',
                return_value=(True, ''))
    @mock.patch('k8sapp_openstack.utils.get_storage_backends_priority_list')
    @mock.patch('k8sapp_openstack.utils.get_enabled_storage_backends_from_override')
    def test_is_nova_ephemeral_ceph_enabled_returns_true_when_highest_priority(
        self, mock_enabled, mock_priority, mock_ceph_available
    ):
        mock_enabled.return_value = [
            app_constants.HOST_PATH_BACKEND_NAME,
            app_constants.NOVA_CEPH_BACKEND_NAME,
        ]
        mock_priority.return_value = [
            app_constants.NOVA_CEPH_BACKEND_NAME,
            app_constants.HOST_PATH_BACKEND_NAME,
        ]

        result = app_utils.is_nova_ephemeral_ceph_enabled()

        self.assertTrue(result)

    @mock.patch('k8sapp_openstack.utils.get_storage_backends_priority_list')
    @mock.patch('k8sapp_openstack.utils.get_enabled_storage_backends_from_override')
    def test_is_nova_ephemeral_ceph_enabled_returns_false_when_not_enabled(
        self, mock_enabled, mock_priority
    ):
        mock_enabled.return_value = [
            app_constants.HOST_PATH_BACKEND_NAME,
        ]
        mock_priority.return_value = [
            app_constants.NOVA_CEPH_BACKEND_NAME,
            app_constants.HOST_PATH_BACKEND_NAME,
        ]

        result = app_utils.is_nova_ephemeral_ceph_enabled()

        self.assertFalse(result)

    @mock.patch('k8sapp_openstack.utils.is_ceph_backend_available',
                return_value=(False, 'No ceph backend available'))
    @mock.patch('k8sapp_openstack.utils.get_storage_backends_priority_list')
    @mock.patch('k8sapp_openstack.utils.get_enabled_storage_backends_from_override')
    def test_is_nova_ephemeral_ceph_enabled_returns_false_when_ceph_not_deployed(
        self, mock_enabled, mock_priority, mock_ceph_available
    ):
        mock_enabled.return_value = [
            app_constants.HOST_PATH_BACKEND_NAME,
            app_constants.NOVA_CEPH_BACKEND_NAME,
        ]
        mock_priority.return_value = [
            app_constants.NOVA_CEPH_BACKEND_NAME,
            app_constants.HOST_PATH_BACKEND_NAME,
        ]

        result = app_utils.is_nova_ephemeral_ceph_enabled()

        self.assertFalse(result)


class ResolveSecretRefTest(dbbase.ControllerHostTestCase):
    """Unit tests for app_utils.resolve_secret_ref()."""

    @staticmethod
    def _mock_secret(data_map):
        """Build a mock K8s Secret whose .data holds base64-encoded values."""
        secret = mock.MagicMock()
        secret.data = {k: base64.encode_as_text(v) for k, v in data_map.items()}
        return secret

    def test_empty_secret_ref_returns_empty(self):
        self.assertEqual(app_utils.resolve_secret_ref({}), {})
        self.assertEqual(app_utils.resolve_secret_ref(None), {})

    def test_missing_name_or_keys_returns_empty(self):
        self.assertEqual(app_utils.resolve_secret_ref({'keys': {'a': 'b'}}), {})
        self.assertEqual(app_utils.resolve_secret_ref({'name': 's'}), {})
        self.assertEqual(
            app_utils.resolve_secret_ref({'name': 's', 'keys': {}}), {})

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_resolves_keys_default_namespace(self, mock_kube_op):
        secret = self._mock_secret({'username': 'admin', 'password': 'pw'})
        mock_kube = mock_kube_op.return_value
        mock_kube.kube_get_secret.return_value = secret

        result = app_utils.resolve_secret_ref({
            'name': 'creds',
            'keys': {'san_login': 'username', 'san_password': 'password'},
        })

        self.assertEqual(result, {'san_login': 'admin', 'san_password': 'pw'})
        # namespace omitted -> defaults to openstack
        mock_kube.kube_get_secret.assert_called_once_with(
            name='creds', namespace=app_constants.HELM_NS_OPENSTACK)

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_uses_explicit_namespace(self, mock_kube_op):
        secret = self._mock_secret({'k': 'v'})
        mock_kube = mock_kube_op.return_value
        mock_kube.kube_get_secret.return_value = secret

        result = app_utils.resolve_secret_ref({
            'name': 'creds',
            'namespace': 'custom-ns',
            'keys': {'field': 'k'},
        })

        self.assertEqual(result, {'field': 'v'})
        mock_kube.kube_get_secret.assert_called_once_with(
            name='creds', namespace='custom-ns')

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_missing_key_in_secret_is_skipped(self, mock_kube_op):
        secret = self._mock_secret({'username': 'admin'})
        mock_kube = mock_kube_op.return_value
        mock_kube.kube_get_secret.return_value = secret

        result = app_utils.resolve_secret_ref({
            'name': 'creds',
            'keys': {'san_login': 'username', 'san_password': 'password'},
        })
        # 'password' key absent in Secret -> skipped; 'username' still resolved
        self.assertEqual(result, {'san_login': 'admin'})

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_secret_not_found_returns_empty(self, mock_kube_op):
        mock_kube = mock_kube_op.return_value
        mock_kube.kube_get_secret.return_value = None

        result = app_utils.resolve_secret_ref({
            'name': 'missing',
            'keys': {'field': 'k'},
        })
        self.assertEqual(result, {})

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_secret_without_data_returns_empty(self, mock_kube_op):
        secret = mock.MagicMock()
        secret.data = None
        mock_kube = mock_kube_op.return_value
        mock_kube.kube_get_secret.return_value = secret

        result = app_utils.resolve_secret_ref({
            'name': 'creds',
            'keys': {'field': 'k'},
        })
        self.assertEqual(result, {})

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_kube_exception_returns_empty(self, mock_kube_op):
        mock_kube = mock_kube_op.return_value
        mock_kube.kube_get_secret.side_effect = Exception("boom")

        result = app_utils.resolve_secret_ref({
            'name': 'creds',
            'keys': {'field': 'k'},
        })
        self.assertEqual(result, {})


class TestAodhRestNotifierCACert(dbbase.ControllerHostTestCase):
    """Tests the management of the Aodh rest notifier certificate secret lifecycle."""

    @mock.patch('os.path.isfile', return_value=True)
    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    @mock.patch("k8sapp_openstack.utils._get_value_from_application")
    def test_is_aodh_rest_notifier_tls_enabled(self,
                                               mock_get_value,
                                               mock_op,
                                               *_):
        """Tests the guard verification of Aodh rest notifier host cert configuration."""
        mock_secret = mock.Mock()
        mock_kube = mock.Mock()
        mock_op.return_value = mock_kube
        test_table = [
            ('/fake/path/ca.crt', mock_secret, True),
            (None, mock_secret, True),
            ('/fake/path/ca.crt', None, True),
            (None, None, False),
        ]
        for entry in test_table:
            mock_get_value.reset_mock()
            mock_get_value.return_value = entry[0]
            mock_kube.reset_mock()
            mock_kube.kube_get_secret.return_value = entry[1]
            self.assertEqual(
                app_utils.is_aodh_rest_notifier_tls_enabled(),
                entry[2],
                f"host_cert={entry[0]} secret={entry[1]}"
            )
            mock_get_value.assert_called_once_with(
                default_value=app_constants.AODH_REST_NOTIFIER_CA_CERT_DEFAULT_PATH,
                chart_name=app_constants.HELM_CHART_AODH,
                override_name=app_constants.AODH_REST_NOTIFIER_CA_CERT_TLS_OVERRIDE
            )
            mock_kube.kube_get_secret.assert_called_once_with(
                app_constants.AODH_REST_NOTIFIER_CA_CERT_SECRET_NAME,
                app_constants.HELM_NS_OPENSTACK,
            )

    @mock.patch("k8sapp_openstack.utils.create_host_ca_cert_secret")
    @mock.patch("k8sapp_openstack.utils._get_value_from_application")
    def test_create_aodh_rest_notifier_ca_cert_secret(self,
                                                      mock_get_value,
                                                      mock_create_secret):
        """Tests the driver function for certificate holder secret creation."""
        mock_get_value.return_value = "/fake/path/ca.crt"
        mock_kube = mock.Mock()
        app_utils.create_aodh_rest_notifier_ca_cert_secret(mock_kube)
        mock_get_value.assert_called_once_with(
            default_value=app_constants.AODH_REST_NOTIFIER_CA_CERT_DEFAULT_PATH,
            chart_name=app_constants.HELM_CHART_AODH,
            override_name=app_constants.AODH_REST_NOTIFIER_CA_CERT_TLS_OVERRIDE
        )
        mock_create_secret.assert_called_once_with(
            mock_kube,
            mock_get_value.return_value,
            app_constants.AODH_REST_NOTIFIER_CA_CERT_SECRET_NAME,
            app_constants.AODH_REST_NOTIFIER_CA_CERT_SECRET_KEY
        )

    @mock.patch('sysinv.common.kubernetes.KubeOperator')
    def test_delete_aodh_rest_notifier_ca_cert_secret_missing(self, mock_op):
        """Tests when the deletion of Aodh rest notifier certificate secret should be skipped."""
        mock_kube = mock.Mock()
        mock_op.return_value = mock_kube

        mock_kube.kube_get_secret.return_value = None
        mock_kube.kube_delete_secret = mock.Mock()
        app_utils.delete_aodh_rest_notifier_ca_cert_secret()
        mock_kube.kube_get_secret.assert_called_with(
            app_constants.AODH_REST_NOTIFIER_CA_CERT_SECRET_NAME,
            app_constants.HELM_NS_OPENSTACK
        )
        mock_kube.kube_delete_secret.assert_not_called()

    @mock.patch('sysinv.common.kubernetes.KubeOperator')
    def test_delete_aodh_rest_notifier_ca_cert_secret(self, mock_op):
        """Test the deletion of Aodh notifier certificate holder secret."""
        mock_kube = mock.Mock()
        mock_secret = mock.Mock()
        mock_op.return_value = mock_kube

        mock_kube.kube_get_secret.return_value = mock_secret
        mock_kube.kube_delete_secret = mock.Mock()
        app_utils.delete_aodh_rest_notifier_ca_cert_secret()
        mock_kube.kube_get_secret.assert_called_with(
            app_constants.AODH_REST_NOTIFIER_CA_CERT_SECRET_NAME,
            app_constants.HELM_NS_OPENSTACK
        )
        mock_kube.kube_delete_secret.assert_called_with(
            app_constants.AODH_REST_NOTIFIER_CA_CERT_SECRET_NAME,
            app_constants.HELM_NS_OPENSTACK
        )


class TestResolveBackendStorageClass(dbbase.ControllerHostTestCase):
    """Tests for resolve_backend_storage_class()."""

    def test_returns_first_available_in_priority_order(self):
        """Resolves to the first priority entry with a non-empty StorageClass."""
        priority_list = ["ceph", "netapp-nfs", "netapp-iscsi"]
        available_backends = {
            "ceph": "",
            "netapp-nfs": "netapp-nas-backend",
            "netapp-iscsi": "netapp-iscsi-backend",
        }
        self.assertEqual(
            app_utils.resolve_backend_storage_class(
                priority_list, available_backends, backends_conf={}),
            "netapp-nas-backend",
        )

    def test_returns_none_when_nothing_resolves(self):
        """No silent 'general' fallback: returns None when nothing resolves."""
        priority_list = ["unknown-1", "unknown-2"]
        available_backends = {"ceph": "general"}
        self.assertIsNone(
            app_utils.resolve_backend_storage_class(
                priority_list, available_backends, backends_conf={})
        )

    def test_returns_none_when_all_available_are_empty(self):
        """Backends present but all with empty StorageClass resolve to None."""
        priority_list = ["netapp-iscsi", "netapp-fc"]
        available_backends = {"netapp-iscsi": "", "netapp-fc": ""}
        self.assertIsNone(
            app_utils.resolve_backend_storage_class(
                priority_list, available_backends, backends_conf={})
        )

    def test_empty_priority_list_returns_none(self):
        """An empty priority list resolves to None."""
        self.assertIsNone(
            app_utils.resolve_backend_storage_class(
                [], {"ceph": "general"}, backends_conf={})
        )

    def test_returns_available_backend_storage_class(self):
        """Strict or already-materialized backends resolve from available_backends."""
        self.assertEqual(
            app_utils.resolve_backend_storage_class(
                ["ceph"],
                {"ceph": "general"},
                backends_conf={},
            ),
            "general",
        )

    @mock.patch("k8sapp_openstack.utils.get_backends_conf")
    def test_available_backend_does_not_load_backends_conf(self, mock_get_backends_conf):
        """A resolved backend does not need the extended backend registry."""
        self.assertEqual(
            app_utils.resolve_backend_storage_class(
                ["ceph"],
                {"ceph": "general"},
            ),
            "general",
        )
        mock_get_backends_conf.assert_not_called()

    def test_returns_extended_backend_storage_class(self):
        """Extended backends resolve from the Cinder backends_conf registry."""
        self.assertEqual(
            app_utils.resolve_backend_storage_class(
                ["dell-nfs"],
                {},
                backends_conf={
                    "dell-nfs": {
                        "k8s_storage_class": "dell-nfs-sc",
                    },
                },
            ),
            "dell-nfs-sc",
        )

    def test_missing_backend_conf_entry_returns_none(self):
        """A missing registry entry is treated as unresolved."""
        self.assertIsNone(
            app_utils.resolve_backend_storage_class(
                ["dell-nfs"],
                {},
                backends_conf={},
            )
        )

    @mock.patch("k8sapp_openstack.utils.get_backends_conf")
    def test_missing_backends_conf_registry_returns_none(self, mock_get_backends_conf):
        """A missing extended backend registry is treated as unresolved."""
        mock_get_backends_conf.side_effect = exception.HelmOverrideNotFound(
            name="cinder",
            namespace="openstack",
        )

        self.assertIsNone(
            app_utils.resolve_backend_storage_class(["dell-nfs"], {})
        )

    @mock.patch("k8sapp_openstack.utils.get_backends_conf")
    def test_missing_openstack_app_returns_none(self, mock_get_backends_conf):
        """A missing OpenStack app registry is treated as unresolved."""
        mock_get_backends_conf.side_effect = exception.KubeAppNotFound(
            name="endswith 'openstack'",
        )

        self.assertIsNone(
            app_utils.resolve_backend_storage_class(["dell-nfs"], {})
        )

    def test_none_backend_conf_entry_returns_none(self):
        """A registry entry explicitly set to None is treated as unresolved."""
        self.assertIsNone(
            app_utils.resolve_backend_storage_class(
                ["dell-nfs"],
                {},
                backends_conf={"dell-nfs": None},
            )
        )

    def test_missing_k8s_storage_class_returns_none(self):
        """A registry entry without k8s_storage_class is treated as unresolved."""
        self.assertIsNone(
            app_utils.resolve_backend_storage_class(
                ["dell-nfs"],
                {},
                backends_conf={"dell-nfs": {"protocol": "nfs"}},
            )
        )

    def test_none_k8s_storage_class_returns_none(self):
        """The string 'none' means the backend has no StorageClass."""
        self.assertIsNone(
            app_utils.resolve_backend_storage_class(
                ["dell-iscsi"],
                {},
                backends_conf={
                    "dell-iscsi": {
                        "k8s_storage_class": "none",
                    },
                },
            )
        )


class TestCheckStorageclassChangeUnresolved(dbbase.ControllerHostTestCase):
    """Regression tests for check_storageclass_change() empty-input hardening."""

    def test_unresolvable_priority_list_does_not_raise(self):
        """Previously raised IndexError; now returns (False, None)."""
        priority_list = ["unknown-1", "unknown-2"]
        available_backends = {"ceph": "general"}
        changed, new_sc = app_utils.check_storageclass_change(
            priority_list, available_backends, "general"
        )
        self.assertFalse(changed)
        self.assertIsNone(new_sc)

    def test_all_empty_available_does_not_raise(self):
        """Backends present but empty StorageClass returns (False, None)."""
        priority_list = ["netapp-iscsi"]
        available_backends = {"netapp-iscsi": ""}
        changed, new_sc = app_utils.check_storageclass_change(
            priority_list, available_backends, "general"
        )
        self.assertFalse(changed)
        self.assertIsNone(new_sc)

    @mock.patch("k8sapp_openstack.utils.get_backends_conf")
    def test_esb_storageclass_change_is_detected(self, mock_backends_conf):
        """ESB entries are resolved from the Cinder backend registry."""
        mock_backends_conf.return_value = {
            'dell-powerstore': {
                'protocol': 'nfs',
                'k8s_storage_class': 'dell-nfs',
            },
        }

        changed, new_sc = app_utils.check_storageclass_change(
            ['dell-powerstore'], {}, 'dell-iscsi'
        )

        self.assertTrue(changed)
        self.assertEqual('dell-nfs', new_sc)


class TestGetPvcStorageclassRequirements(dbbase.ControllerHostTestCase):
    """Tests for get_pvc_storageclass_requirements()."""

    @mock.patch("k8sapp_openstack.utils._resolve_cinder_backup_requirement",
                return_value=None)
    @mock.patch("k8sapp_openstack.utils._resolve_nova_pvc_requirement",
                return_value=None)
    @mock.patch("k8sapp_openstack.utils._resolve_glance_pvc_requirement",
                return_value=None)
    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    def test_mariadb_rabbitmq_always_included_and_resolved(
        self,
        mock_priority,
        mock_available,
        *_,
    ):
        """MariaDB and RabbitMQ are always present and resolved."""
        mock_priority.return_value = ["ceph"]
        mock_available.return_value = {"ceph": "general"}

        requirements = app_utils.get_pvc_storageclass_requirements()

        charts = [r["chart"] for r in requirements]
        self.assertIn(app_constants.HELM_CHART_MARIADB, charts)
        self.assertIn(app_constants.HELM_CHART_RABBITMQ, charts)
        for req in requirements:
            self.assertEqual(req["storage_class"], "general")

    @mock.patch("k8sapp_openstack.utils._resolve_cinder_backup_requirement",
                return_value=None)
    @mock.patch("k8sapp_openstack.utils._resolve_nova_pvc_requirement",
                return_value=None)
    @mock.patch("k8sapp_openstack.utils._resolve_glance_pvc_requirement",
                return_value=None)
    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    def test_unresolvable_mariadb_yields_none_storage_class(
        self,
        mock_priority,
        mock_available,
        *_,
    ):
        """When nothing resolves, storage_class is None (no 'general' fallback)."""
        mock_priority.return_value = ["unknown-backend"]
        mock_available.return_value = {"ceph": "general"}

        requirements = app_utils.get_pvc_storageclass_requirements()

        for req in requirements:
            self.assertIsNone(req["storage_class"])

    @mock.patch("k8sapp_openstack.utils._resolve_cinder_backup_requirement")
    @mock.patch("k8sapp_openstack.utils._resolve_nova_pvc_requirement")
    @mock.patch("k8sapp_openstack.utils._resolve_glance_pvc_requirement")
    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    def test_conditional_requirements_appended_when_present(
        self,
        mock_priority,
        mock_available,
        mock_glance,
        mock_nova,
        mock_backup,
    ):
        """Glance/Nova/Cinder-backup requirements are appended when applicable."""
        mock_priority.return_value = ["ceph"]
        mock_available.return_value = {"ceph": "general"}
        mock_glance.return_value = {
            'chart': 'glance (PVC image store)',
            'priority_list': ['pvc'],
            'storage_class': 'dell-nfs',
        }
        mock_nova.return_value = {
            'chart': 'nova (ephemeral PVC)',
            'priority_list': ['dell-nfs'],
            'storage_class': None,
        }
        mock_backup.return_value = {
            'chart': 'cinder (backup)',
            'priority_list': ['dell-iscsi'],
            'storage_class': None,
        }

        requirements = app_utils.get_pvc_storageclass_requirements()

        charts = [r["chart"] for r in requirements]
        self.assertIn('glance (PVC image store)', charts)
        self.assertIn('nova (ephemeral PVC)', charts)
        self.assertIn('cinder (backup)', charts)


class TestPvcStorageclassImmutabilityRequirements(
    dbbase.ControllerHostTestCase
):
    """Tests for PVCs that leave the desired configuration."""

    @mock.patch("k8sapp_openstack.utils.get_storage_backup_priority_list")
    @mock.patch("k8sapp_openstack.utils.get_pvc_storageclass_requirements")
    def test_includes_inactive_cinder_backup_pvc(
        self, mock_requirements, mock_backup_priority
    ):
        mock_requirements.return_value = [{
            'chart': 'mariadb',
            'pvc_name': app_constants.MARIADB_PVC_NAME,
            'priority_list': ['ceph'],
            'storage_class': 'general',
        }]
        mock_backup_priority.return_value = ['dell-nfs']

        requirements = (
            app_utils.get_pvc_storageclass_immutability_requirements()
        )

        backup = requirements[-1]
        self.assertEqual(
            app_constants.CINDER_BACKUP_PVC_NAME, backup['pvc_name']
        )
        self.assertIsNone(backup['storage_class'])
        self.assertEqual(['dell-nfs'], backup['priority_list'])

    @mock.patch("k8sapp_openstack.utils.get_storage_backup_priority_list")
    @mock.patch("k8sapp_openstack.utils.get_pvc_storageclass_requirements")
    def test_does_not_duplicate_active_cinder_backup_pvc(
        self, mock_requirements, mock_backup_priority
    ):
        requirement = {
            'chart': 'cinder (backup)',
            'pvc_name': app_constants.CINDER_BACKUP_PVC_NAME,
            'priority_list': ['dell-iscsi'],
            'storage_class': 'dell-iscsi',
        }
        mock_requirements.return_value = [requirement]

        requirements = (
            app_utils.get_pvc_storageclass_immutability_requirements()
        )

        self.assertEqual([requirement], requirements)
        mock_backup_priority.assert_not_called()


class TestResolveConditionalPvcRequirements(dbbase.ControllerHostTestCase):
    """Tests for the conditional PVC-requirement resolvers."""

    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    def test_glance_pvc_required_when_first_backend_maps_to_pvc(
        self, mock_priority, mock_available
    ):
        """Glance PVC requirement returned when highest-priority backend is pvc-backed."""
        mock_priority.return_value = [app_constants.NETAPP_NFS_BACKEND_NAME, "cinder"]
        mock_available.return_value = {
            app_constants.NETAPP_NFS_BACKEND_NAME: "netapp-nas-backend",
        }
        requirement = app_utils._resolve_glance_pvc_requirement()
        self.assertIsNotNone(requirement)
        self.assertEqual(requirement["storage_class"], "netapp-nas-backend")

    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    def test_glance_pvc_not_required_when_cinder_selected(
        self, mock_priority, mock_available
    ):
        """Glance resolving to cinder (not pvc) requires no PVC."""
        mock_priority.return_value = ["cinder"]
        mock_available.return_value = {}
        self.assertIsNone(app_utils._resolve_glance_pvc_requirement())

    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    def test_glance_pvc_not_required_when_ceph_selected(
        self, mock_priority, mock_available
    ):
        """Glance resolving to rbd (ceph) requires no PVC."""
        mock_priority.return_value = [app_constants.CEPH_BACKEND_NAME, "cinder"]
        mock_available.return_value = {app_constants.CEPH_BACKEND_NAME: "ceph-rbd"}
        self.assertIsNone(app_utils._resolve_glance_pvc_requirement())

    # ------------------------------------------------------------------
    # Glance 'pvc' meta-entry tests
    # ------------------------------------------------------------------
    @mock.patch("k8sapp_openstack.utils.get_backends_conf")
    @mock.patch("k8sapp_openstack.utils.is_strict_backend")
    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    def test_glance_pvc_required_via_pvc_meta_entry_resolved(
        self, mock_priority, mock_available, mock_strict, mock_backends_conf
    ):
        """Glance PVC required when 'pvc' meta-entry resolves via secondary list."""
        # First call: Glance volume_storage_class_priority
        # Second call: Glance pvc.storage_class_priority (secondary resolution)
        mock_priority.side_effect = [
            [app_constants.GLANCE_BACKEND_PVC],
            ["dell-nfs"],
        ]
        # First call: available_backends for Glance (outer loop)
        # Second call: available_backends for PVC resolution
        mock_available.side_effect = [
            {},
            {"dell-nfs": "dell-nfs-sc"},
        ]
        mock_strict.return_value = False
        mock_backends_conf.return_value = {}

        requirement = app_utils._resolve_glance_pvc_requirement()
        self.assertIsNotNone(requirement)
        self.assertEqual(requirement["storage_class"], "dell-nfs-sc")
        self.assertIn("PVC image store", requirement["chart"])

    @mock.patch("k8sapp_openstack.utils.get_backends_conf")
    @mock.patch("k8sapp_openstack.utils.is_strict_backend")
    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    def test_glance_pvc_meta_entry_fails_sole_entry_returns_none_class(
        self, mock_priority, mock_available, mock_strict, mock_backends_conf
    ):
        """[pvc] alone with failed resolution returns requirement with None class.

        This triggers the pre-apply fail-fast check to block deployment.
        """
        # First call: Glance volume_storage_class_priority
        # Second call: pvc.storage_class_priority (secondary - for resolution)
        # Third call: pvc.storage_class_priority (for the requirement descriptor)
        mock_priority.side_effect = [
            [app_constants.GLANCE_BACKEND_PVC],
            ["unavailable-backend"],
            ["unavailable-backend"],
        ]
        mock_available.side_effect = [
            {},  # outer available_backends
            {},  # PVC resolution available_backends
        ]
        mock_strict.return_value = False
        mock_backends_conf.return_value = {}

        requirement = app_utils._resolve_glance_pvc_requirement()
        self.assertIsNotNone(requirement)
        self.assertIsNone(requirement["storage_class"])
        self.assertIn("PVC image store", requirement["chart"])

    @mock.patch("k8sapp_openstack.utils.get_backends_conf")
    @mock.patch("k8sapp_openstack.utils.is_strict_backend")
    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    def test_glance_pvc_meta_entry_fails_with_cinder_alternative(
        self, mock_priority, mock_available, mock_strict, mock_backends_conf
    ):
        """[pvc, cinder] with failed PVC resolution falls through to cinder.

        Cinder does not map to PVC, so no PVC requirement is returned.
        """
        # First call: Glance volume_storage_class_priority
        # Second call: pvc.storage_class_priority (secondary resolution)
        mock_priority.side_effect = [
            [app_constants.GLANCE_BACKEND_PVC, app_constants.GLANCE_BACKEND_CINDER],
            ["unavailable-backend"],
        ]
        mock_available.side_effect = [
            {},  # outer available_backends (cinder added manually in function)
            {},  # PVC resolution available_backends
        ]
        mock_strict.return_value = False
        mock_backends_conf.return_value = {}

        requirement = app_utils._resolve_glance_pvc_requirement()
        # Cinder is not PVC-backed, so no PVC requirement.
        self.assertIsNone(requirement)

    @mock.patch("k8sapp_openstack.utils.get_backends_conf")
    @mock.patch("k8sapp_openstack.utils.is_strict_backend")
    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    def test_glance_pvc_meta_entry_fails_with_legacy_nfs_alternative(
        self, mock_priority, mock_available, mock_strict, mock_backends_conf
    ):
        """[pvc, netapp-nfs] with failed PVC resolution falls to legacy NFS.

        Legacy netapp-nfs maps to GLANCE_BACKEND_PVC, so a PVC requirement
        is returned with the netapp-nfs StorageClass.
        """
        # First call: Glance volume_storage_class_priority
        # Second call: pvc.storage_class_priority (secondary - fails)
        mock_priority.side_effect = [
            [app_constants.GLANCE_BACKEND_PVC, app_constants.NETAPP_NFS_BACKEND_NAME],
            ["unavailable-backend"],
        ]
        mock_available.side_effect = [
            {app_constants.NETAPP_NFS_BACKEND_NAME: "netapp-nfs-sc"},
            {},  # PVC resolution available_backends (fails)
        ]
        mock_strict.return_value = False
        mock_backends_conf.return_value = {}

        requirement = app_utils._resolve_glance_pvc_requirement()
        # Falls through to netapp-nfs which maps to PVC.
        self.assertIsNotNone(requirement)
        self.assertEqual(requirement["storage_class"], "netapp-nfs-sc")

    # ------------------------------------------------------------------
    # _resolve_glance_pvc_storage_class() standalone tests (utils.py)
    # ------------------------------------------------------------------
    @mock.patch("k8sapp_openstack.utils.get_backends_conf")
    @mock.patch("k8sapp_openstack.utils.is_strict_backend")
    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    def test_resolve_glance_pvc_sc_strict_backend(
        self, mock_priority, mock_available, mock_strict, mock_backends_conf
    ):
        """Strict backend in PVC priority list resolves via available_backends."""
        mock_priority.return_value = [app_constants.NETAPP_NFS_BACKEND_NAME]
        mock_available.return_value = {
            app_constants.NETAPP_NFS_BACKEND_NAME: "netapp-nfs-sc"
        }
        mock_strict.return_value = True
        mock_backends_conf.return_value = {}

        result = app_utils._resolve_glance_pvc_storage_class()
        self.assertEqual(result, "netapp-nfs-sc")

    @mock.patch("k8sapp_openstack.utils.get_backends_conf")
    @mock.patch("k8sapp_openstack.utils.is_strict_backend")
    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    def test_resolve_glance_pvc_sc_esb_backend(
        self, mock_priority, mock_available, mock_strict, mock_backends_conf
    ):
        """ESB backend in PVC priority list resolves via backends_conf."""
        mock_priority.return_value = ["dell-nfs"]
        mock_available.return_value = {}
        mock_strict.return_value = False
        mock_backends_conf.return_value = {
            "dell-nfs": {"k8s_storage_class": "dell-nfs-sc"}
        }

        result = app_utils._resolve_glance_pvc_storage_class()
        self.assertEqual(result, "dell-nfs-sc")

    @mock.patch("k8sapp_openstack.utils.get_backends_conf")
    @mock.patch("k8sapp_openstack.utils.is_strict_backend")
    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    def test_resolve_glance_pvc_sc_nothing_resolves(
        self, mock_priority, mock_available, mock_strict, mock_backends_conf
    ):
        """Returns None when no backend in PVC priority list resolves."""
        mock_priority.return_value = ["unavailable-backend"]
        mock_available.return_value = {}
        mock_strict.return_value = False
        mock_backends_conf.return_value = {}

        result = app_utils._resolve_glance_pvc_storage_class()
        self.assertIsNone(result)

    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    @mock.patch("k8sapp_openstack.utils.get_enabled_storage_backends_from_override")
    def test_nova_pvc_not_required_when_pvc_backend_not_selected(
        self, mock_enabled, mock_priority, mock_available
    ):
        """Nova with host-path selected (not pvc) requires no PVC."""
        mock_enabled.return_value = [app_constants.HOST_PATH_BACKEND_NAME]
        mock_priority.return_value = [
            app_constants.HOST_PATH_BACKEND_NAME,
            app_constants.PVC_BACKEND_NAME,
        ]
        self.assertIsNone(app_utils._resolve_nova_pvc_requirement())

    @mock.patch("k8sapp_openstack.utils.get_nova_pvc_name",
                return_value="nova-custom")
    @mock.patch("k8sapp_openstack.utils.get_backends_conf", return_value={})
    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    @mock.patch("k8sapp_openstack.utils.get_enabled_storage_backends_from_override")
    def test_nova_pvc_required_and_resolved(
        self, mock_enabled, mock_priority, mock_available, *_
    ):
        """Nova PVC requirement returned and resolved when pvc backend is selected."""
        mock_enabled.return_value = [app_constants.PVC_BACKEND_NAME]
        # First call: storage_backends priority; second: pvc priority list.
        mock_priority.side_effect = [
            [app_constants.PVC_BACKEND_NAME],
            ["dell-nfs"],
        ]
        mock_available.return_value = {"dell-nfs": "dell-nfs-sc"}
        requirement = app_utils._resolve_nova_pvc_requirement()
        self.assertIsNotNone(requirement)
        self.assertEqual(requirement["storage_class"], "dell-nfs-sc")
        self.assertEqual(requirement["pvc_name"], "nova-custom")

    @mock.patch("k8sapp_openstack.utils.get_backends_conf", return_value={})
    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backup_priority_list")
    def test_cinder_backup_not_required_for_nfs(
        self, mock_backup_priority, mock_available, _
    ):
        """NFS backup uses a backup_share, not a PVC: no requirement."""
        mock_backup_priority.return_value = [app_constants.NETAPP_NFS_BACKEND_NAME]
        mock_available.return_value = {
            app_constants.NETAPP_NFS_BACKEND_NAME: "netapp-nas-backend",
        }
        self.assertIsNone(app_utils._resolve_cinder_backup_requirement())

    @mock.patch("k8sapp_openstack.utils.get_backends_conf", return_value={})
    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backup_priority_list")
    def test_cinder_backup_required_for_strict_iscsi(
        self, mock_backup_priority, mock_available, _
    ):
        """Strict netapp-iscsi backup uses the Posix driver: PVC required."""
        mock_backup_priority.return_value = [app_constants.NETAPP_ISCSI_BACKEND_NAME]
        mock_available.return_value = {
            app_constants.NETAPP_ISCSI_BACKEND_NAME: "netapp-iscsi-sc",
        }
        requirement = app_utils._resolve_cinder_backup_requirement()
        self.assertIsNotNone(requirement)
        self.assertEqual(requirement["storage_class"], "netapp-iscsi-sc")

    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backup_priority_list")
    def test_cinder_backup_esb_iscsi_none_unresolved(
        self, mock_backup_priority, mock_available
    ):
        """ESB iscsi backup with k8s_storage_class none resolves to None (blocked)."""
        mock_backup_priority.return_value = ["dell-iscsi"]
        mock_available.return_value = {"dell-iscsi": ""}
        with mock.patch(
            "k8sapp_openstack.utils.get_backends_conf",
            return_value={
                "dell-iscsi": {
                    "name": "dell-iscsi",
                    "protocol": "iscsi",
                    "k8s_storage_class": "none",
                }
            },
        ):
            requirement = app_utils._resolve_cinder_backup_requirement()
        self.assertIsNotNone(requirement)
        self.assertIsNone(requirement["storage_class"])


class TestResolveGlancePvcMetaEntry(dbbase.ControllerHostTestCase):
    """Tests for _resolve_glance_pvc_requirement() with the 'pvc' meta-entry.

    Validates the lifecycle pre-apply check integration: the 'pvc' meta-entry
    in Glance's volume_storage_class_priority triggers secondary resolution
    via storage_conf.pvc.storage_class_priority.
    """

    # ------------------------------------------------------------------
    # _resolve_glance_pvc_requirement() — pvc meta-entry scenarios
    # ------------------------------------------------------------------

    @mock.patch("k8sapp_openstack.utils.get_backends_conf", return_value={})
    @mock.patch("k8sapp_openstack.utils.is_strict_backend", return_value=True)
    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    def test_glance_pvc_required_via_pvc_meta_entry_resolved(
        self, mock_priority, mock_available, mock_strict, mock_backends_conf
    ):
        """pvc meta-entry resolves via secondary list — returns requirement."""
        # First call: glance volume_storage_class_priority
        # Second call: glance pvc.storage_class_priority (secondary)
        # Third call: also pvc.storage_class_priority (for available_backends)
        mock_priority.side_effect = [
            [app_constants.GLANCE_BACKEND_PVC],
            [app_constants.NETAPP_NFS_BACKEND_NAME],
        ]
        # First call: glance available_backends (main priority walk)
        # Second call: pvc available_backends (secondary resolution)
        mock_available.side_effect = [
            {},  # 'pvc' not in available_backends (it's a meta-entry)
            {app_constants.NETAPP_NFS_BACKEND_NAME: "netapp-nfs-sc"},
        ]

        requirement = app_utils._resolve_glance_pvc_requirement()

        self.assertIsNotNone(requirement)
        self.assertEqual(requirement["storage_class"], "netapp-nfs-sc")
        self.assertIn("PVC image store", requirement["chart"])

    @mock.patch("k8sapp_openstack.utils.get_backends_conf", return_value={})
    @mock.patch("k8sapp_openstack.utils.is_strict_backend", return_value=True)
    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    def test_glance_pvc_meta_entry_fails_sole_entry_returns_none_class(
        self, mock_priority, mock_available, mock_strict, mock_backends_conf
    ):
        """pvc is sole entry, resolution fails — returns requirement with None.

        This triggers _check_storageclass_resolution() to block deployment.
        """
        # First call: glance volume_storage_class_priority (sole entry)
        # Second call: pvc.storage_class_priority (secondary)
        # Third call: pvc.storage_class_priority for the fail-fast path
        mock_priority.side_effect = [
            [app_constants.GLANCE_BACKEND_PVC],
            ["unavailable-backend"],
            ["unavailable-backend"],
        ]
        mock_available.side_effect = [
            {},  # main walk: 'pvc' not in available_backends
            {},  # secondary resolution: nothing available
        ]
        mock_strict.return_value = False

        requirement = app_utils._resolve_glance_pvc_requirement()

        self.assertIsNotNone(requirement)
        self.assertIsNone(requirement["storage_class"])
        self.assertIn("PVC image store", requirement["chart"])
        self.assertEqual(requirement["priority_list"], ["unavailable-backend"])

    @mock.patch("k8sapp_openstack.utils.get_backends_conf", return_value={})
    @mock.patch("k8sapp_openstack.utils.is_strict_backend", return_value=False)
    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    def test_glance_pvc_meta_entry_fails_with_alternatives_falls_through(
        self, mock_priority, mock_available, mock_strict, mock_backends_conf
    ):
        """pvc resolution fails, cinder follows — returns None (no PVC needed).

        The operator declared [pvc, cinder]. PVC can't resolve, so Glance
        falls through to cinder. Cinder doesn't need a PVC.
        """
        # First call: glance volume_storage_class_priority
        # Second call: pvc.storage_class_priority (secondary resolution)
        mock_priority.side_effect = [
            [app_constants.GLANCE_BACKEND_PVC, app_constants.GLANCE_BACKEND_CINDER],
            ["unavailable-backend"],
        ]
        mock_available.side_effect = [
            {app_constants.GLANCE_BACKEND_CINDER: app_constants.GLANCE_BACKEND_CINDER},
            {},  # secondary: nothing resolves
        ]

        requirement = app_utils._resolve_glance_pvc_requirement()

        # cinder is not PVC-backed, so no PVC requirement
        self.assertIsNone(requirement)

    @mock.patch("k8sapp_openstack.utils.get_backends_conf", return_value={})
    @mock.patch("k8sapp_openstack.utils.is_strict_backend", return_value=True)
    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    def test_glance_pvc_meta_entry_fails_with_legacy_alternative(
        self, mock_priority, mock_available, mock_strict, mock_backends_conf
    ):
        """pvc resolution fails, netapp-nfs follows — returns legacy PVC requirement.

        The operator declared [pvc, netapp-nfs]. PVC can't resolve via
        secondary list, but netapp-nfs is available and maps to GLANCE_BACKEND_PVC.
        """
        # First call: glance volume_storage_class_priority
        # Second call: pvc.storage_class_priority (secondary resolution — fails)
        mock_priority.side_effect = [
            [app_constants.GLANCE_BACKEND_PVC, app_constants.NETAPP_NFS_BACKEND_NAME],
            ["unavailable-backend"],
        ]
        mock_available.side_effect = [
            {app_constants.NETAPP_NFS_BACKEND_NAME: "netapp-nfs-sc"},
            {},  # secondary: nothing resolves
        ]

        requirement = app_utils._resolve_glance_pvc_requirement()

        self.assertIsNotNone(requirement)
        self.assertEqual(requirement["storage_class"], "netapp-nfs-sc")
        self.assertIn("PVC image store", requirement["chart"])

    # ------------------------------------------------------------------
    # _resolve_glance_pvc_storage_class() — module-level helper
    # ------------------------------------------------------------------

    @mock.patch("k8sapp_openstack.utils.get_backends_conf", return_value={})
    @mock.patch("k8sapp_openstack.utils.is_strict_backend", return_value=True)
    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    def test_resolve_glance_pvc_storage_class_strict_backend(
        self, mock_priority, mock_available, mock_strict, mock_backends_conf
    ):
        """Strict backend in pvc priority list resolves to its StorageClass."""
        mock_priority.return_value = [app_constants.NETAPP_NFS_BACKEND_NAME]
        mock_available.return_value = {
            app_constants.NETAPP_NFS_BACKEND_NAME: "netapp-nfs-sc",
        }

        result = app_utils._resolve_glance_pvc_storage_class()

        self.assertEqual(result, "netapp-nfs-sc")

    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends")
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    def test_resolve_glance_pvc_storage_class_esb_backend(
        self, mock_priority, mock_available
    ):
        """ESB backend resolved via backends_conf k8s_storage_class."""
        mock_priority.return_value = ["dell-nfs"]
        mock_available.return_value = {}  # not in strict available backends

        with mock.patch(
            "k8sapp_openstack.utils.is_strict_backend", return_value=False
        ), mock.patch(
            "k8sapp_openstack.utils.get_backends_conf",
            return_value={
                "dell-nfs": {
                    "name": "dell-nfs",
                    "protocol": "nfs",
                    "k8s_storage_class": "dell-nfs-sc",
                }
            },
        ):
            result = app_utils._resolve_glance_pvc_storage_class()

        self.assertEqual(result, "dell-nfs-sc")

    @mock.patch("k8sapp_openstack.utils.get_backends_conf", return_value={})
    @mock.patch("k8sapp_openstack.utils.is_strict_backend", return_value=False)
    @mock.patch("k8sapp_openstack.utils.get_available_volume_backends",
                return_value={})
    @mock.patch("k8sapp_openstack.utils.get_storage_backends_priority_list")
    def test_resolve_glance_pvc_storage_class_none_when_empty(
        self, mock_priority, mock_available, mock_strict, mock_backends_conf
    ):
        """Nothing in pvc priority list resolves — returns None."""
        mock_priority.return_value = ["nonexistent-backend"]

        result = app_utils._resolve_glance_pvc_storage_class()

        self.assertIsNone(result)


class TestPlatformAppStatus(dbbase.ControllerHostTestCase):
    """Encapsulates the testing suite for functions responsible for
    retrieving the status on other platform apps.
    """
    @mock.patch('sysinv.db.api.get_instance')
    def test_get_platform_app_status(self, mock_db_get_instance):
        """Tests that app status is returned accordingly."""
        mock_db = mock.Mock()
        mock_app = mock.Mock()
        mock_db_get_instance.return_value = mock_db
        for status in constants.APP_STATUS_LIST:
            mock_db.reset_mock()
            mock_app.reset_mock()
            mock_db.kube_app_get.return_value = mock_app
            mock_app.status = status
            result = app_utils.get_platform_app_status('fake-app')
            mock_db.kube_app_get.assert_called_once_with('fake-app')
            self.assertEqual(result, status)

    @mock.patch('sysinv.db.api.get_instance')
    def test_get_platform_app_status_not_found(self, mock_db_get_instance):
        """Tests the handling when the app cannot be found."""
        mock_db = mock.Mock()
        mock_db_get_instance.return_value = mock_db
        mock_db.kube_app_get.side_effect = exception.KubeAppNotFound('app not found')
        result = app_utils.get_platform_app_status('fake-app')
        mock_db.kube_app_get.assert_called_once_with('fake-app')
        self.assertEqual(result, constants.APP_NOT_PRESENT)

    @mock.patch('sysinv.db.api.get_instance')
    def test_get_platform_app_status_error(self, mock_db_get_instance):
        """Tests when there is an error retriveing app information."""
        mock_db = mock.Mock()
        mock_db_get_instance.return_value = mock_db
        mock_db.kube_app_get.side_effect = Exception()
        result = app_utils.get_platform_app_status('fake-app')
        mock_db.kube_app_get.assert_called_once_with('fake-app')
        self.assertIsNone(result)

    @mock.patch('k8sapp_openstack.utils.get_platform_app_status')
    def test_is_platform_app_available_default_states(self, mock_get_status):
        """Verifies the assertion that a platform app has reached a certain state."""
        default_states = [
            constants.APP_APPLY_SUCCESS,
            constants.APP_APPLY_IN_PROGRESS,
        ]
        for status in constants.APP_STATUS_LIST:
            mock_get_status.reset_mock()
            mock_get_status.return_value = status
            result = app_utils.is_platform_app_available('fake-app')
            mock_get_status.assert_called_once_with('fake-app')
            self.assertEqual(result, status in default_states)


class PreApplyCreateDexResourcesSecretTest(dbbase.ControllerHostTestCase):
    """Tests for pre_apply_create_dex_resources_secret and its helpers.

    Hook-level tests patch is_dex_federation_enabled and
    _resolve_dex_client_secret as opaque units, except for
    test_malformed_release_values_reported_as_misconfiguration, which
    patches only the release read so that malformed values travel the
    real parsing path. Predicate-level tests patch the enablement
    predicates to verify the truth table and its short-circuit.
    Resolver-level tests cover each input that leaves the client secret
    unresolvable, and pin that each reports a distinguishable reason.
    """

    # ---- Hook-level tests ----

    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value='stx-oidc-client-app')
    @mock.patch('k8sapp_openstack.utils._resolve_dex_client_secret',
                return_value=('test-secret', None, True))
    @mock.patch('k8sapp_openstack.utils.is_dex_federation_enabled',
                return_value=True)
    def test_creates_secret_when_federation_enabled(
            self, mock_enabled, mock_resolve_secret, mock_client_id):
        """Secret created with correct payload when federation enabled."""
        mock_kube = mock.Mock()
        mock_kube.kube_get_secret.return_value = None

        app_utils.pre_apply_create_dex_resources_secret(mock_kube)

        # The hook reads the client id once and hands it to the resolver,
        # rather than each of them reading it independently.
        mock_resolve_secret.assert_called_once_with('stx-oidc-client-app')
        mock_kube.kube_create_secret.assert_called_once()
        ns, body = mock_kube.kube_create_secret.call_args[0]
        self.assertEqual(ns, app_constants.HELM_NS_OPENSTACK)
        self.assertEqual(
            base64.decode_as_text(body['data']['password']), 'test-secret')
        # Decoded rather than assertIn: an empty OIDCCryptoPassphrase is
        # still a present key, and keystone would start with no crypto
        # passphrase at all.
        self.assertTrue(base64.decode_as_text(body['data']['passphrase']))

    @mock.patch('k8sapp_openstack.utils.is_dex_federation_enabled',
                return_value=False)
    def test_skips_secret_when_dex_disabled(self, mock_enabled):
        """Secret creation is skipped when federation is disabled."""
        mock_kube = mock.Mock()

        app_utils.pre_apply_create_dex_resources_secret(mock_kube)

        mock_kube.kube_get_secret.assert_not_called()
        mock_kube.kube_create_secret.assert_not_called()

    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value='stx-oidc-client-app')
    @mock.patch('k8sapp_openstack.utils._resolve_dex_client_secret',
                return_value=('test-secret', None, True))
    @mock.patch('k8sapp_openstack.utils.is_dex_federation_enabled',
                return_value=True)
    def test_updates_secret_preserves_existing_passphrase(
            self, mock_enabled, mock_resolve_secret, mock_client_id):
        """Re-apply preserves existing passphrase (OIDCCryptoPassphrase)."""
        mock_kube = mock.Mock()
        existing_secret = mock.Mock()
        existing_secret.data = {'passphrase': 'existing-pp-base64'}
        mock_kube.kube_get_secret.return_value = existing_secret

        app_utils.pre_apply_create_dex_resources_secret(mock_kube)

        mock_kube.kube_get_secret.assert_called_once_with(
            app_constants.DEX_SECRET_NAME, app_constants.HELM_NS_OPENSTACK)
        mock_kube.kube_patch_secret.assert_called_once()
        name, ns, body = mock_kube.kube_patch_secret.call_args[0]
        self.assertEqual(name, app_constants.DEX_SECRET_NAME)
        self.assertEqual(ns, app_constants.HELM_NS_OPENSTACK)
        self.assertEqual(body['data']['passphrase'], 'existing-pp-base64')
        # password is re-encoded from the resolved secret
        self.assertEqual(
            base64.decode_as_text(body['data']['password']), 'test-secret')

    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value='stx-oidc-client-app')
    @mock.patch('k8sapp_openstack.utils._resolve_dex_client_secret',
                return_value=(None, 'the test reason', True))
    @mock.patch('k8sapp_openstack.utils.is_dex_federation_enabled',
                return_value=True)
    def test_raises_when_client_secret_unresolvable(
            self, mock_enabled, mock_resolve_secret, mock_client_id):
        """Hook raises when a deployed release does not yield the secret.

        The exception text is what lands in the application status the
        operator reads first, so it has to carry the OIDCClientID that
        failed to resolve and which condition caused it, rather than
        listing every condition that could have. The release is deployed
        here, which is what makes this a misconfiguration rather than the
        supported no-local-release topology covered below.
        """
        mock_kube = mock.Mock()

        raised = self.assertRaises(
            exception.SysinvException,
            app_utils.pre_apply_create_dex_resources_secret,
            mock_kube
        )

        self.assertIn('stx-oidc-client-app', str(raised))
        self.assertIn('the test reason', str(raised))
        # The resolver check sits ahead of the get, so nothing touches the
        # cluster before the hook fails. This pins that ordering.
        mock_kube.kube_get_secret.assert_not_called()
        mock_kube.kube_create_secret.assert_not_called()
        mock_kube.kube_patch_secret.assert_not_called()

    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value='stx-oidc-client-app')
    @mock.patch('k8sapp_openstack.utils._resolve_dex_client_secret',
                return_value=(None,
                              "the 'oidc-dex' helm release is not deployed",
                              False))
    @mock.patch('k8sapp_openstack.utils.is_dex_federation_enabled',
                return_value=True)
    def test_absent_release_falls_back_to_default_secret(
            self, mock_enabled, mock_resolve_secret, mock_client_id):
        """No local release writes the default secret instead of failing.

        The default centralized Distributed Cloud setup runs
        oidc-auth-apps on the System Controller alone, so a subcloud
        federates against a DEX it cannot read the release of while every
        auto-detection condition passes. The System Controller's
        staticClient carries the documented default secret, so that
        default is both the only value obtainable here and the value
        keystone needs; raising would fail the apply on a working
        deployment. A deployed release that does not yield the secret
        still raises, above.
        """
        mock_kube = mock.Mock()
        mock_kube.kube_get_secret.return_value = None

        app_utils.pre_apply_create_dex_resources_secret(mock_kube)

        mock_kube.kube_create_secret.assert_called_once()
        _, body = mock_kube.kube_create_secret.call_args[0]
        self.assertEqual(
            base64.decode_as_text(body['data']['password']),
            app_constants.DEX_CLIENT_SECRET_DEFAULT)

    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value='stx-oidc-client-app')
    @mock.patch('k8sapp_openstack.utils._resolve_dex_client_secret',
                side_effect=KubeApiException(status=503))
    @mock.patch('k8sapp_openstack.utils.is_dex_federation_enabled',
                return_value=True)
    def test_raises_distinct_message_when_release_unreadable(
            self, mock_enabled, mock_resolve_secret, mock_client_id):
        """An unreadable release fails with its own message, not absence.

        Both causes fail the apply, but they call for different operator
        action - check the Kubernetes API and retry, versus apply
        oidc-auth-apps - so the message that lands in the application
        status must not describe a read failure as a missing release.
        """
        mock_kube = mock.Mock()

        raised = self.assertRaises(
            exception.SysinvException,
            app_utils.pre_apply_create_dex_resources_secret,
            mock_kube
        )

        self.assertIn('Cannot read', str(raised))
        self.assertIn(app_constants.DEX_HELM_RELEASE_NAME, str(raised))
        self.assertNotIn('declares no staticClient', str(raised))
        mock_kube.kube_get_secret.assert_not_called()
        mock_kube.kube_create_secret.assert_not_called()
        mock_kube.kube_patch_secret.assert_not_called()

    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                side_effect=yaml.YAMLError('malformed override'))
    @mock.patch('k8sapp_openstack.utils.is_dex_federation_enabled',
                return_value=True)
    def test_override_lookup_failure_not_blamed_on_release_read(
            self, mock_enabled, mock_client_id):
        """A failed client-id lookup is not reported as a failed read.

        The client id comes from a keystone helm override, not from the
        oidc-dex release. Reading it inside the try would let a malformed
        override surface as 'Cannot read the oidc-dex helm release ...
        verify the Kubernetes API is reachable', sending the operator to
        the wrong subsystem. It propagates instead of being relabelled.
        """
        mock_kube = mock.Mock()

        self.assertRaises(
            yaml.YAMLError,
            app_utils.pre_apply_create_dex_resources_secret,
            mock_kube
        )

        mock_kube.kube_get_secret.assert_not_called()
        mock_kube.kube_create_secret.assert_not_called()
        mock_kube.kube_patch_secret.assert_not_called()

    @mock.patch('k8sapp_openstack.utils._get_helm_release_values')
    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value='stx-oidc-client-app')
    @mock.patch('k8sapp_openstack.utils.is_dex_federation_enabled',
                return_value=True)
    def test_malformed_release_values_reported_as_misconfiguration(
            self, mock_enabled, mock_client_id, mock_helm):
        """Malformed release values are not reported as a read failure.

        The release was read successfully here; only its contents are
        wrong. Reporting that as an unreachable Kubernetes API sends the
        operator to check the cluster and retry an apply that will fail
        the same way every time. The resolver is left unpatched so the
        malformed values travel the real parsing path.
        """
        mock_helm.return_value = {'config': {'staticClients': ['no-mapping']}}
        mock_kube = mock.Mock()

        raised = self.assertRaises(
            exception.SysinvException,
            app_utils.pre_apply_create_dex_resources_secret,
            mock_kube
        )

        self.assertIn('declares no staticClient', str(raised))
        self.assertIn('stx-oidc-client-app', str(raised))
        self.assertNotIn('Cannot read', str(raised))
        mock_kube.kube_get_secret.assert_not_called()
        mock_kube.kube_create_secret.assert_not_called()
        mock_kube.kube_patch_secret.assert_not_called()

    # ---- Predicate-level tests (is_dex_federation_enabled truth table) ----

    @mock.patch('k8sapp_openstack.utils.auto_config_dex_federation',
                return_value=False)
    @mock.patch('k8sapp_openstack.utils.is_dex_enabled', return_value=True)
    def test_is_dex_federation_enabled_explicit_path(
            self, mock_explicit, mock_auto):
        """Explicit override alone enables federation; auto_config skipped.

        This is the exact scenario fixed by this change. Reverting the fix
        (removing is_dex_enabled() from the union) makes this test fail on
        both assertions: result becomes False and auto_config gets called.
        """
        result = app_utils.is_dex_federation_enabled()

        self.assertTrue(result)
        mock_auto.assert_not_called()

    @mock.patch('k8sapp_openstack.utils.auto_config_dex_federation',
                return_value=True)
    @mock.patch('k8sapp_openstack.utils.is_dex_enabled', return_value=False)
    def test_is_dex_federation_enabled_auto_path(
            self, mock_explicit, mock_auto):
        """Auto-detection alone enables federation (DC subcloud case)."""
        result = app_utils.is_dex_federation_enabled()

        self.assertTrue(result)
        mock_auto.assert_called_once()

    @mock.patch('k8sapp_openstack.utils.auto_config_dex_federation',
                return_value=False)
    @mock.patch('k8sapp_openstack.utils.is_dex_enabled', return_value=False)
    def test_is_dex_federation_enabled_neither(
            self, mock_explicit, mock_auto):
        """Neither path enables federation; result is False."""
        result = app_utils.is_dex_federation_enabled()

        self.assertFalse(result)
        mock_auto.assert_called_once()

    # ---- Resolver tests (_resolve_dex_client_secret) ----
    #
    # One case per input that leaves the client secret unresolvable, so
    # that a change in how the release values are read cannot silently
    # start returning a secret the chart cannot use. Each case also pins
    # that the returned reason names its own condition, since the reason
    # is what the caller puts in front of the operator.

    CLIENT_ID = 'stx-oidc-client-app'

    @mock.patch('k8sapp_openstack.utils._get_helm_release_values')
    def test_resolve_dex_client_secret_returns_secret(self, mock_helm):
        """Resolver returns the secret when the staticClient is present."""
        mock_helm.return_value = {
            'config': {
                'staticClients': [
                    {'id': self.CLIENT_ID, 'secret': 'real-secret'}
                ]
            }
        }

        secret, reason, deployed = app_utils._resolve_dex_client_secret(
            self.CLIENT_ID)

        self.assertEqual(secret, 'real-secret')
        self.assertIsNone(reason)
        self.assertTrue(deployed)

    @mock.patch('k8sapp_openstack.utils._get_helm_release_values',
                return_value=None)
    def test_resolve_dex_client_secret_release_absent(self, mock_helm):
        """An absent release is reported as not deployed.

        None from the reader means the release is not deployed, which the
        hook treats as a supported topology rather than a
        misconfiguration, so the flag is what it keys on; an unreadable
        release raises instead, covered separately.
        """
        secret, reason, deployed = app_utils._resolve_dex_client_secret(
            self.CLIENT_ID)

        self.assertIsNone(secret)
        self.assertIn('not deployed', reason)
        self.assertFalse(deployed)

    @mock.patch('k8sapp_openstack.utils._get_helm_release_values',
                side_effect=KubeApiException(status=503))
    def test_resolve_dex_client_secret_read_failure_propagates(
            self, mock_helm):
        """The resolver does not turn a read failure into a reason.

        Reporting it as a reason would re-merge the two cases the reader
        was changed to keep apart.
        """
        self.assertRaises(
            KubeApiException,
            app_utils._resolve_dex_client_secret,
            self.CLIENT_ID)

    @mock.patch('k8sapp_openstack.utils._get_helm_release_values')
    def test_resolve_dex_client_secret_release_values_not_a_mapping(
            self, mock_helm):
        """Release values that are not a mapping are reported as such."""
        mock_helm.return_value = ['not-a-mapping']

        secret, reason, deployed = app_utils._resolve_dex_client_secret(
            self.CLIENT_ID)

        self.assertIsNone(secret)
        self.assertIn('not a mapping', reason)
        self.assertTrue(deployed)

    @mock.patch('k8sapp_openstack.utils._get_helm_release_values')
    def test_resolve_dex_client_secret_static_clients_not_a_list(
            self, mock_helm):
        """A malformed staticClients value is not walked."""
        mock_helm.return_value = {'config': {'staticClients': 'not-a-list'}}

        secret, reason, deployed = app_utils._resolve_dex_client_secret(
            self.CLIENT_ID)

        self.assertIsNone(secret)
        self.assertIn('no staticClients list', reason)
        self.assertTrue(deployed)

    @mock.patch('k8sapp_openstack.utils._get_helm_release_values')
    def test_resolve_dex_client_secret_config_not_a_mapping(self, mock_helm):
        """A config section that is not a mapping is not walked.

        Walking it would raise AttributeError out of the resolver, which
        the caller cannot tell apart from a failed read.
        """
        mock_helm.return_value = {'config': 'not-a-mapping'}

        secret, reason, deployed = app_utils._resolve_dex_client_secret(
            self.CLIENT_ID)

        self.assertIsNone(secret)
        self.assertIn('no staticClients list', reason)
        self.assertTrue(deployed)

    @mock.patch('k8sapp_openstack.utils._get_helm_release_values')
    def test_resolve_dex_client_secret_skips_malformed_static_client(
            self, mock_helm):
        """A malformed entry is skipped, not raised on or scanned past.

        The entry is placed ahead of the usable one, so aborting the scan
        on it would abandon a secret that is present.
        """
        mock_helm.return_value = {
            'config': {
                'staticClients': [
                    'not-a-mapping',
                    {'id': self.CLIENT_ID, 'secret': 'real-secret'}
                ]
            }
        }

        secret, reason, deployed = app_utils._resolve_dex_client_secret(
            self.CLIENT_ID)

        self.assertEqual(secret, 'real-secret')
        self.assertIsNone(reason)
        self.assertTrue(deployed)

    @mock.patch('k8sapp_openstack.utils._get_helm_release_values')
    def test_resolve_dex_client_secret_client_not_found(self, mock_helm):
        """A client id with no matching staticClient names the id."""
        mock_helm.return_value = {
            'config': {
                'staticClients': [
                    {'id': 'other-client', 'secret': 'other-secret'}
                ]
            }
        }

        secret, reason, deployed = app_utils._resolve_dex_client_secret(
            self.CLIENT_ID)

        self.assertIsNone(secret)
        self.assertIn('no staticClient with id', reason)
        self.assertIn(self.CLIENT_ID, reason)
        self.assertTrue(deployed)

    @mock.patch('k8sapp_openstack.utils._get_helm_release_values')
    def test_resolve_dex_client_secret_key_absent(self, mock_helm):
        """A matching client that declares no secret is unresolvable."""
        mock_helm.return_value = {
            'config': {
                'staticClients': [
                    {'id': self.CLIENT_ID, 'redirectURIs': []}
                ]
            }
        }

        secret, reason, deployed = app_utils._resolve_dex_client_secret(
            self.CLIENT_ID)

        self.assertIsNone(secret)
        self.assertIn('absent or empty secret', reason)
        self.assertTrue(deployed)

    @mock.patch('k8sapp_openstack.utils._get_helm_release_values')
    def test_resolve_dex_client_secret_empty(self, mock_helm):
        """An empty secret is unresolvable, like an absent one."""
        mock_helm.return_value = {
            'config': {
                'staticClients': [
                    {'id': self.CLIENT_ID, 'secret': ''}
                ]
            }
        }

        secret, reason, deployed = app_utils._resolve_dex_client_secret(
            self.CLIENT_ID)

        self.assertIsNone(secret)
        self.assertIn('absent or empty secret', reason)
        self.assertTrue(deployed)

    @mock.patch('k8sapp_openstack.utils._get_helm_release_values')
    def test_resolve_dex_client_secret_reasons_are_distinct(self, mock_helm):
        """Each unresolvable condition reports a different reason.

        The point of returning a reason is that the operator learns which
        condition fired. Reasons that collapsed onto one string would
        satisfy every other test here while restoring the ambiguity this
        replaced, so the distinctness is asserted directly.
        """
        inputs = [
            None,
            ['not-a-mapping'],
            {'config': {'staticClients': 'not-a-list'}},
            {'config': {'staticClients': [{'id': 'other-client',
                                           'secret': 'x'}]}},
            {'config': {'staticClients': [{'id': self.CLIENT_ID,
                                           'secret': ''}]}},
        ]

        reasons = []
        for helm_values in inputs:
            mock_helm.return_value = helm_values
            secret, reason, _ = app_utils._resolve_dex_client_secret(
                self.CLIENT_ID)
            self.assertIsNone(secret)
            reasons.append(reason)

        self.assertEqual(len(set(reasons)), len(inputs))

    # ---- Client id accessor (_get_dex_client_id) ----

    @mock.patch('k8sapp_openstack.utils._get_value_from_application',
                return_value='stx-oidc-client-app')
    def test_get_dex_client_id_reads_keystone_override(self, mock_app):
        """The shared accessor reads the keystone OIDCClientID override.

        Every DEX helper now goes through this one accessor, so the chart,
        override name and default are pinned here once rather than at each
        call site.
        """
        result = app_utils._get_dex_client_id()

        self.assertEqual(result, 'stx-oidc-client-app')
        mock_app.assert_called_once_with(
            default_value=app_constants.DEX_CLIENT_ID_DEFAULT,
            chart_name=app_constants.HELM_CHART_KEYSTONE,
            override_name=app_constants.KEYSTONE_OIDC_CLIENT_ID_OVERRIDE
        )


class RemoveCleanupTest(dbbase.ControllerHostTestCase):
    """Covers the remove-time cleanup helpers that recover a stx-openstack
    application wedged by an aborted apply.
    """

    def setUp(self):
        super(RemoveCleanupTest, self).setUp()

    @staticmethod
    def _hr(name, ready, spec_version=None):
        """Build a HelmRelease custom-resource dict with a Ready condition."""
        cr = {"metadata": {"name": name},
              "spec": {"releaseName": "osh-openstack-" + name},
              "status": {"conditions": []}}
        if ready is not None:
            cr["status"]["conditions"].append(
                {"type": "Ready", "status": ready})
        if spec_version is not None:
            cr["spec"]["chart"] = {"spec": {"version": spec_version}}
        return cr

    @staticmethod
    def _pvc(name, terminating):
        pvc = mock.Mock()
        pvc.metadata.name = name
        pvc.metadata.deletion_timestamp = "2026-01-01T00:00:00Z" \
            if terminating else None
        return pvc

    # ---- list_not_ready_helmreleases ----

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_list_not_ready_helmreleases_filters_ready(self, mock_kube):
        """Only releases whose Ready status is not True are returned.

        Covers Unknown, False, no-condition (None) and the healthy True case.
        Each entry carries the CR name and its spec.releaseName.
        """
        mock_kube.return_value.list_namespaced_custom_resources.return_value = [
            self._hr("mariadb", "Unknown"),
            self._hr("rabbitmq", "False"),
            self._hr("keystone", "True"),
            self._hr("glance", None),
        ]
        result = app_utils.list_not_ready_helmreleases()
        names = sorted(e["name"] for e in result)
        self.assertEqual(names, sorted(["mariadb", "rabbitmq", "glance"]))
        mariadb = next(e for e in result if e["name"] == "mariadb")
        self.assertEqual(mariadb["release"], "osh-openstack-mariadb")

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_list_not_ready_helmreleases_empty(self, mock_kube):
        mock_kube.return_value.list_namespaced_custom_resources.return_value = []
        self.assertEqual(app_utils.list_not_ready_helmreleases(), [])

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_list_not_ready_helmreleases_api_failure(self, mock_kube):
        """An API failure returns an empty list rather than raising."""
        mock_kube.return_value.list_namespaced_custom_resources.side_effect = \
            Exception("boom")
        self.assertEqual(app_utils.list_not_ready_helmreleases(), [])

    # ---- get_helmrelease_info ----

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_get_helmrelease_info_uses_applied_version(self, mock_kube):
        """The version is the one requested in the HelmRelease spec."""
        get_cr = mock_kube.return_value.get_custom_resource
        get_cr.return_value = self._hr(
            "mariadb", "True", spec_version="2026.1.0")

        result = app_utils.get_helmrelease_info("mariadb")

        self.assertEqual(
            result,
            {"name": "mariadb", "version": "2026.1.0", "state": "True"})
        get_cr.assert_called_once_with(
            constants.FLUXCD_CRD_HELM_REL_GROUP,
            constants.FLUXCD_CRD_HELM_REL_VERSION,
            app_constants.HELM_NS_OPENSTACK,
            constants.FLUXCD_CRD_HELM_REL_PLURAL,
            "mariadb")

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_get_helmrelease_info_not_found(self, mock_kube):
        """A missing HelmRelease returns None."""
        mock_kube.return_value.get_custom_resource.return_value = None
        self.assertIsNone(app_utils.get_helmrelease_info("mariadb"))

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_get_helmrelease_info_api_failure(self, mock_kube):
        """An API failure returns None rather than raising."""
        mock_kube.return_value.get_custom_resource.side_effect = \
            Exception("boom")
        self.assertIsNone(app_utils.get_helmrelease_info("mariadb"))

    # ---- uninstall_stuck_helmreleases ----

    @mock.patch('k8sapp_openstack.utils.helm_utils.delete_helm_release')
    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    @mock.patch('k8sapp_openstack.utils.list_not_ready_helmreleases')
    def test_uninstall_stuck_helmreleases_suspends_then_uninstalls(
            self, mock_list, mock_kube, mock_delete):
        """Each not-Ready release is suspended, then helm-uninstalled."""
        mock_list.return_value = [
            {"name": "mariadb", "release": "osh-openstack-mariadb"},
            {"name": "rabbitmq", "release": "osh-openstack-rabbitmq"},
        ]
        # CRs are gone after a clean uninstall.
        mock_kube.return_value.get_custom_resource.return_value = None
        count = app_utils.uninstall_stuck_helmreleases()
        self.assertEqual(count, 2)
        # Suspended via spec.suspend=True.
        mock_kube.return_value.patch_custom_resource.assert_any_call(
            constants.FLUXCD_CRD_HELM_REL_GROUP,
            constants.FLUXCD_CRD_HELM_REL_VERSION,
            app_constants.HELM_NS_OPENSTACK,
            constants.FLUXCD_CRD_HELM_REL_PLURAL,
            "mariadb",
            {"spec": {"suspend": True}})
        # Uninstalled by release name, then the HelmRelease deleted.
        mock_delete.assert_any_call(
            "osh-openstack-mariadb",
            namespace=app_constants.HELM_NS_OPENSTACK)
        mock_kube.return_value.delete_custom_resource.assert_any_call(
            constants.FLUXCD_CRD_HELM_REL_GROUP,
            constants.FLUXCD_CRD_HELM_REL_VERSION,
            app_constants.HELM_NS_OPENSTACK,
            constants.FLUXCD_CRD_HELM_REL_PLURAL,
            "mariadb")

    @mock.patch('k8sapp_openstack.utils.helm_utils.delete_helm_release')
    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    @mock.patch('k8sapp_openstack.utils.list_not_ready_helmreleases',
                return_value=[])
    def test_uninstall_stuck_helmreleases_none(
            self, _mock_list, mock_kube, mock_delete):
        """Healthy application: nothing not-Ready, nothing touched."""
        count = app_utils.uninstall_stuck_helmreleases()
        self.assertEqual(count, 0)
        mock_kube.return_value.patch_custom_resource.assert_not_called()
        mock_delete.assert_not_called()

    @mock.patch('k8sapp_openstack.utils.helm_utils.delete_helm_release')
    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    @mock.patch('k8sapp_openstack.utils.list_not_ready_helmreleases')
    def test_uninstall_stuck_helmreleases_fallback_on_failure(
            self, mock_list, mock_kube, mock_delete):
        """If helm uninstall fails, the fluxcd finalizer is cleared as a last
        resort and that release is not counted as uninstalled."""
        mock_list.return_value = [
            {"name": "mariadb", "release": "osh-openstack-mariadb"},
        ]
        mock_delete.side_effect = Exception("helm timed out")
        count = app_utils.uninstall_stuck_helmreleases()
        self.assertEqual(count, 0)
        # Finalizer cleared as the fallback.
        mock_kube.return_value.patch_custom_resource.assert_any_call(
            constants.FLUXCD_CRD_HELM_REL_GROUP,
            constants.FLUXCD_CRD_HELM_REL_VERSION,
            app_constants.HELM_NS_OPENSTACK,
            constants.FLUXCD_CRD_HELM_REL_PLURAL,
            "mariadb",
            {"metadata": {"finalizers": []}})

    @mock.patch('k8sapp_openstack.utils.helm_utils.delete_helm_release')
    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    @mock.patch('k8sapp_openstack.utils.list_not_ready_helmreleases')
    def test_uninstall_stuck_helmreleases_clears_finalizer_if_not_finalized(
            self, mock_list, mock_kube, mock_delete):
        """A HelmRelease the controller does not finalize within the wait
        (its install was still running at the abort) has its finalizer
        cleared after it was uninstalled and deleted."""
        mock_list.return_value = [
            {"name": "mariadb", "release": "osh-openstack-mariadb"},
        ]
        # Still present after the delete: the controller never finalizes it.
        mock_kube.return_value.get_custom_resource.return_value = {
            "metadata": {"name": "mariadb",
                         "deletionTimestamp": "2026-01-01T00:00:00Z",
                         "finalizers": ["finalizers.fluxcd.io"]}}
        count = app_utils.uninstall_stuck_helmreleases(
            finalize_timeout=0, interval=0)
        self.assertEqual(count, 1)
        mock_delete.assert_called_once()
        mock_kube.return_value.delete_custom_resource.assert_called_once()
        mock_kube.return_value.patch_custom_resource.assert_any_call(
            constants.FLUXCD_CRD_HELM_REL_GROUP,
            constants.FLUXCD_CRD_HELM_REL_VERSION,
            app_constants.HELM_NS_OPENSTACK,
            constants.FLUXCD_CRD_HELM_REL_PLURAL,
            "mariadb",
            {"metadata": {"finalizers": []}})

    @mock.patch('k8sapp_openstack.utils.helm_utils.delete_helm_release')
    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    @mock.patch('k8sapp_openstack.utils.list_not_ready_helmreleases')
    def test_uninstall_stuck_helmreleases_no_forced_clear_when_finalized(
            self, mock_list, mock_kube, mock_delete):
        """Normal case: the controller finalizes the deleted HelmRelease, so
        its finalizer is never touched directly."""
        mock_list.return_value = [
            {"name": "mariadb", "release": "osh-openstack-mariadb"},
        ]
        mock_kube.return_value.get_custom_resource.return_value = None
        count = app_utils.uninstall_stuck_helmreleases()
        self.assertEqual(count, 1)
        mock_kube.return_value.delete_custom_resource.assert_called_once()
        for call in mock_kube.return_value.patch_custom_resource.call_args_list:
            self.assertNotEqual(
                call.args[-1], {"metadata": {"finalizers": []}})

    @mock.patch('k8sapp_openstack.utils.helm_utils.delete_helm_release')
    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    @mock.patch('k8sapp_openstack.utils.list_not_ready_helmreleases')
    def test_uninstall_stuck_helmreleases_continues_after_suspend_error(
            self, mock_list, mock_kube, mock_delete):
        """A suspend failure is non-fatal: uninstall is still attempted."""
        mock_list.return_value = [
            {"name": "mariadb", "release": "osh-openstack-mariadb"},
        ]
        mock_kube.return_value.patch_custom_resource.side_effect = \
            Exception("suspend failed")
        mock_kube.return_value.get_custom_resource.return_value = None
        count = app_utils.uninstall_stuck_helmreleases()
        # Uninstall still ran and succeeded.
        self.assertEqual(count, 1)
        mock_delete.assert_called_once_with(
            "osh-openstack-mariadb",
            namespace=app_constants.HELM_NS_OPENSTACK)

    # ---- list_terminating_pvcs ----

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_list_terminating_pvcs(self, mock_kube):
        core = mock_kube.return_value._get_kubernetesclient_core.return_value
        pvc_list = mock.Mock()
        pvc_list.items = [
            self._pvc("mysql-data-mariadb-server-0", True),
            self._pvc("rabbitmq-data-rabbitmq-0", True),
            self._pvc("not-terminating", False),
        ]
        core.list_namespaced_persistent_volume_claim.return_value = pvc_list
        result = app_utils.list_terminating_pvcs()
        self.assertEqual(
            result,
            ["mysql-data-mariadb-server-0", "rabbitmq-data-rabbitmq-0"])

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_list_terminating_pvcs_api_failure(self, mock_kube):
        core = mock_kube.return_value._get_kubernetesclient_core.return_value
        core.list_namespaced_persistent_volume_claim.side_effect = \
            Exception("boom")
        self.assertEqual(app_utils.list_terminating_pvcs(), [])

    # ---- strip_stuck_pvc_finalizers ----

    @mock.patch('k8sapp_openstack.utils.time.sleep', return_value=None)
    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    @mock.patch('k8sapp_openstack.utils.list_terminating_pvcs')
    def test_strip_stuck_pvc_finalizers_patches_then_clears(
            self, mock_list, mock_kube, _mock_sleep):
        # Initial poll finds a stuck PVC; the post-wait re-list returns it too;
        # the following iteration finds none.
        mock_list.side_effect = [
            ["mysql-data-mariadb-server-0"],
            ["mysql-data-mariadb-server-0"],
            [],
        ]
        core = mock_kube.return_value._get_kubernetesclient_core.return_value
        app_utils.strip_stuck_pvc_finalizers(retries=5, interval=0)
        core.patch_namespaced_persistent_volume_claim.assert_called_with(
            "mysql-data-mariadb-server-0",
            app_constants.HELM_NS_OPENSTACK,
            {"metadata": {"finalizers": []}})

    @mock.patch('k8sapp_openstack.utils.time.sleep', return_value=None)
    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    @mock.patch('k8sapp_openstack.utils.list_terminating_pvcs',
                return_value=[])
    def test_strip_stuck_pvc_finalizers_nothing_stuck(
            self, _mock_list, mock_kube, _mock_sleep):
        app_utils.strip_stuck_pvc_finalizers(retries=5, interval=0)
        core = mock_kube.return_value._get_kubernetesclient_core.return_value
        core.patch_namespaced_persistent_volume_claim.assert_not_called()

    # ---- force_finalize_namespace ----

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_force_finalize_namespace_clears_finalizers(self, mock_kube):
        core = mock_kube.return_value._get_kubernetesclient_core.return_value
        ns = mock.Mock()
        ns.spec.finalizers = ["kubernetes"]
        core.read_namespace.return_value = ns
        # After finalize the namespace is gone.
        mock_kube.return_value.kube_get_namespace.return_value = False
        self.assertTrue(app_utils.force_finalize_namespace())
        core.replace_namespace_finalize.assert_called_once()
        self.assertEqual(ns.spec.finalizers, [])

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_force_finalize_namespace_already_gone(self, mock_kube):
        """A 404 on read means the namespace is already gone -> True."""
        core = mock_kube.return_value._get_kubernetesclient_core.return_value
        core.read_namespace.side_effect = KubeApiException(
            status=HTTPStatus.NOT_FOUND)
        self.assertTrue(app_utils.force_finalize_namespace())

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_force_finalize_namespace_api_error_not_masked(self, mock_kube):
        """A non-404 API error must NOT be reported as success."""
        core = mock_kube.return_value._get_kubernetesclient_core.return_value
        core.read_namespace.side_effect = KubeApiException(
            status=HTTPStatus.INTERNAL_SERVER_ERROR)
        self.assertFalse(app_utils.force_finalize_namespace())

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_force_finalize_namespace_no_finalizers_still_gone(self, mock_kube):
        """No spec.finalizers and the namespace is actually gone -> True."""
        core = mock_kube.return_value._get_kubernetesclient_core.return_value
        ns = mock.Mock()
        ns.spec.finalizers = []
        core.read_namespace.return_value = ns
        mock_kube.return_value.kube_get_namespace.return_value = False
        self.assertTrue(app_utils.force_finalize_namespace())
        core.replace_namespace_finalize.assert_not_called()

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_force_finalize_namespace_stuck_by_other_finalizer(self, mock_kube):
        """A namespace held by something other than its own spec.finalizers
        stays present, so the helper must report False, not success."""
        core = mock_kube.return_value._get_kubernetesclient_core.return_value
        ns = mock.Mock()
        ns.spec.finalizers = []
        core.read_namespace.return_value = ns
        # Namespace is still present after the attempt.
        mock_kube.return_value.kube_get_namespace.return_value = True
        self.assertFalse(app_utils.force_finalize_namespace())

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_force_finalize_namespace_replace_fails(self, mock_kube):
        core = mock_kube.return_value._get_kubernetesclient_core.return_value
        ns = mock.Mock()
        ns.spec.finalizers = ["kubernetes"]
        core.read_namespace.return_value = ns
        core.replace_namespace_finalize.side_effect = Exception("replace failed")
        self.assertFalse(app_utils.force_finalize_namespace())


class DeleteHelmReleaseForChartRenameTest(dbbase.ControllerHostTestCase):
    """Tests for the HelmRelease deletion done when a chart is renamed."""

    def _release(self, chart='foo-app', suspend=False):
        return {'spec': {'chart': {'spec': {'chart': chart}},
                         'suspend': suspend}}

    def _run(self, kube, desired='foo', times=None):
        """Run the helper with the clock and sleep mocked."""
        ticks = iter(times if times is not None else range(0, 1000, 10))
        with mock.patch('k8sapp_openstack.utils.time') as mock_time:
            mock_time.time.side_effect = lambda: next(ticks)
            result = app_utils.delete_helmrelease_for_chart_rename(
                'cinder', desired, timeout=30, interval=2)
        return result, mock_time

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_absent_helmrelease_is_a_noop(self, mock_kube):
        kube = mock_kube.return_value
        kube.get_custom_resource.return_value = None

        result, _ = self._run(kube)

        self.assertFalse(result)
        kube.patch_custom_resource.assert_not_called()
        kube.delete_custom_resource.assert_not_called()

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_same_chart_is_a_noop(self, mock_kube):
        kube = mock_kube.return_value
        kube.get_custom_resource.return_value = self._release('foo')

        result, _ = self._run(kube)

        self.assertFalse(result)
        kube.patch_custom_resource.assert_not_called()
        kube.delete_custom_resource.assert_not_called()

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_different_chart_suspends_verifies_deletes_and_waits(
            self, mock_kube):
        kube = mock_kube.return_value
        order = mock.Mock()
        kube.patch_custom_resource.side_effect = order.patch
        kube.delete_custom_resource.side_effect = order.delete
        # initial read, verify after the patch, two reads while waiting
        kube.get_custom_resource.side_effect = [
            self._release('foo-app', suspend=True),
            self._release('foo-app', suspend=True),
            self._release('foo-app', suspend=True),
            None]

        result, mock_time = self._run(kube)

        self.assertTrue(result)
        self.assertEqual(4, kube.get_custom_resource.call_count)
        crd = (constants.FLUXCD_CRD_HELM_REL_GROUP,
               constants.FLUXCD_CRD_HELM_REL_VERSION,
               app_constants.HELM_NS_OPENSTACK,
               constants.FLUXCD_CRD_HELM_REL_PLURAL,
               'cinder')
        # Already suspended before the hook: the finalizer is left alone.
        self.assertEqual(
            [mock.call.patch(*crd, {'spec': {'suspend': True}}),
             mock.call.delete(*crd)],
            order.mock_calls)
        mock_time.sleep.assert_called_with(2)

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_finalizer_cleared_before_delete_when_hook_suspends(
            self, mock_kube):
        kube = mock_kube.return_value
        kube.get_custom_resource.side_effect = [
            self._release('foo-app', suspend=False),
            self._release('foo-app', suspend=True),
            None]

        result, _ = self._run(kube)

        self.assertTrue(result)
        bodies = [c[0][-1] for c in kube.patch_custom_resource.call_args_list]
        self.assertEqual(
            [{'spec': {'suspend': True}}, {'metadata': {'finalizers': []}}],
            bodies)
        kube.delete_custom_resource.assert_called_once()

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_finalizer_fallback_after_timeout(self, mock_kube):
        kube = mock_kube.return_value
        present = self._release('foo-app', suspend=True)
        # initial, verify, wait (still there, past the deadline), then gone
        kube.get_custom_resource.side_effect = [
            present, present, present, None]

        result, _ = self._run(kube, times=[0, 100])

        self.assertTrue(result)
        bodies = [c[0][-1] for c in kube.patch_custom_resource.call_args_list]
        self.assertEqual(
            [{'spec': {'suspend': True}}, {'metadata': {'finalizers': []}}],
            bodies)

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_still_present_after_finalizer_fallback_returns_none(
            self, mock_kube):
        kube = mock_kube.return_value
        present = self._release('foo-app', suspend=True)
        kube.get_custom_resource.return_value = present

        result, _ = self._run(kube, times=[0, 100])

        self.assertIsNone(result)

    @mock.patch('k8sapp_openstack.utils._clear_helmrelease_finalizer',
                return_value=False)
    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_finalizer_clear_failure_before_delete_returns_none(
            self, mock_kube, mock_clear):
        kube = mock_kube.return_value
        kube.get_custom_resource.side_effect = [
            self._release('foo-app', suspend=False),
            self._release('foo-app', suspend=True)]

        result, _ = self._run(kube)

        self.assertIsNone(result)
        mock_clear.assert_called_once()
        kube.delete_custom_resource.assert_not_called()

    @mock.patch('k8sapp_openstack.utils._clear_helmrelease_finalizer',
                return_value=False)
    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_finalizer_clear_failure_in_fallback_returns_none(
            self, mock_kube, mock_clear):
        kube = mock_kube.return_value
        present = self._release('foo-app', suspend=True)
        # Already suspended, so the finalizer is only cleared by the
        # fallback after the timeout.
        kube.get_custom_resource.return_value = present

        result, _ = self._run(kube, times=[0, 100])

        self.assertIsNone(result)
        mock_clear.assert_called_once()
        kube.delete_custom_resource.assert_called_once()

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_suspend_not_verified_returns_none_and_does_not_delete(
            self, mock_kube):
        kube = mock_kube.return_value
        kube.get_custom_resource.return_value = self._release(
            'foo-app', suspend=False)

        result, _ = self._run(kube)

        self.assertIsNone(result)
        kube.delete_custom_resource.assert_not_called()

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_api_error_on_initial_read_returns_none(self, mock_kube):
        kube = mock_kube.return_value
        kube.get_custom_resource.side_effect = KubeApiException(
            status=HTTPStatus.INTERNAL_SERVER_ERROR)

        result, _ = self._run(kube)

        self.assertIsNone(result)
        kube.patch_custom_resource.assert_not_called()
        kube.delete_custom_resource.assert_not_called()

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_api_error_on_suspend_returns_none_and_does_not_delete(
            self, mock_kube):
        kube = mock_kube.return_value
        kube.get_custom_resource.return_value = self._release(
            'foo-app', suspend=False)
        kube.patch_custom_resource.side_effect = KubeApiException(
            status=HTTPStatus.INTERNAL_SERVER_ERROR)

        result, _ = self._run(kube)

        self.assertIsNone(result)
        kube.delete_custom_resource.assert_not_called()

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_api_error_on_verify_read_returns_none_and_does_not_delete(
            self, mock_kube):
        kube = mock_kube.return_value
        kube.get_custom_resource.side_effect = [
            self._release('foo-app', suspend=False),
            KubeApiException(status=HTTPStatus.INTERNAL_SERVER_ERROR)]

        result, _ = self._run(kube)

        self.assertIsNone(result)
        kube.delete_custom_resource.assert_not_called()

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_api_error_on_delete_returns_none(self, mock_kube):
        kube = mock_kube.return_value
        kube.get_custom_resource.side_effect = [
            self._release('foo-app', suspend=True),
            self._release('foo-app', suspend=True)]
        kube.delete_custom_resource.side_effect = KubeApiException(
            status=HTTPStatus.INTERNAL_SERVER_ERROR)

        result, _ = self._run(kube)

        self.assertIsNone(result)
        kube.delete_custom_resource.assert_called_once()

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_api_error_during_wait_returns_none(self, mock_kube):
        kube = mock_kube.return_value
        kube.get_custom_resource.side_effect = [
            self._release('foo-app', suspend=True),
            self._release('foo-app', suspend=True),
            KubeApiException(status=HTTPStatus.INTERNAL_SERVER_ERROR)]

        result, _ = self._run(kube, times=[0, 1])

        self.assertIsNone(result)
        kube.delete_custom_resource.assert_called_once()

    @mock.patch('k8sapp_openstack.utils.kubernetes.KubeOperator')
    def test_api_error_on_read_after_finalizer_fallback_returns_none(
            self, mock_kube):
        kube = mock_kube.return_value
        present = self._release('foo-app', suspend=True)
        kube.get_custom_resource.side_effect = [
            present, present, present,
            KubeApiException(status=HTTPStatus.INTERNAL_SERVER_ERROR)]

        result, _ = self._run(kube, times=[0, 100])

        self.assertIsNone(result)


class GetHelmReleaseChartNameTest(dbbase.ControllerHostTestCase):
    """Tests for reading a HelmRelease chart name from a synced manifest."""

    @mock.patch('k8sapp_openstack.utils.cutils.'
                'generate_synced_fluxcd_manifests_fqpn')
    def test_reads_chart_name(self, mock_fqpn):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, 'cinder'))
            with open(os.path.join(tmp, 'cinder', 'helmrelease.yaml'),
                      'w') as f:
                f.write('spec:\n  chart:\n    spec:\n      chart: foo\n')
            mock_fqpn.return_value = tmp

            self.assertEqual(
                'foo',
                app_utils.get_helmrelease_chart_name('app', '1.0', 'cinder'))

    @mock.patch('k8sapp_openstack.utils.cutils.'
                'generate_synced_fluxcd_manifests_fqpn')
    def test_missing_manifest_returns_none(self, mock_fqpn):
        with tempfile.TemporaryDirectory() as tmp:
            mock_fqpn.return_value = tmp

            self.assertIsNone(
                app_utils.get_helmrelease_chart_name('app', '1.0', 'cinder'))

    @mock.patch('k8sapp_openstack.utils.cutils.'
                'generate_synced_fluxcd_manifests_fqpn')
    def test_malformed_manifest_returns_none(self, mock_fqpn):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, 'cinder'))
            with open(os.path.join(tmp, 'cinder', 'helmrelease.yaml'),
                      'w') as f:
                f.write('spec: {}\n')
            mock_fqpn.return_value = tmp

            self.assertIsNone(
                app_utils.get_helmrelease_chart_name('app', '1.0', 'cinder'))
