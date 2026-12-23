#
# Copyright (c) 2026 Wind River Systems, Inc.
#
# SPDX-License-Identifier: Apache-2.0
#

import mock
from sysinv.common import exception
from sysinv.helm import common
from sysinv.tests.db import base as dbbase
from sysinv.tests.db import utils as dbutils
from sysinv.tests.helm import base
import yaml

from k8sapp_openstack.common import constants as app_constants
from k8sapp_openstack.helm import masakari
from k8sapp_openstack.tests import test_plugins


class MasakariHelmTestCase(test_plugins.K8SAppOpenstackAppMixin,
                           base.HelmTestCaseMixin):
    def setUp(self):
        super(MasakariHelmTestCase, self).setUp()
        self.app = dbutils.create_test_app(name=self.app_name)


NOVA_BACKEND = 'k8sapp_openstack.helm.masakari.is_nova_ephemeral_ceph_enabled'
NOVA_PVC = 'k8sapp_openstack.helm.masakari.MasakariHelm._resolve_nova_pvc_overrides'
NOVA_NFS = ('k8sapp_openstack.helm.masakari.MasakariHelm.'
            '_get_instances_nfs_shares_config')


class MasakariHostFailureOverrideTest(dbbase.ControllerHostTestCase):
    """Where the evacuation disk limit applies."""

    def setUp(self):
        super(MasakariHostFailureOverrideTest, self).setUp()
        self.masakari = masakari.MasakariHelm(mock.Mock(dbapi=self.dbapi))

    def _overrides(self, ceph=False, pvc=None, nfs=None):
        with mock.patch(NOVA_BACKEND, return_value=ceph), \
                mock.patch(NOVA_PVC, return_value=pvc or {}), \
                mock.patch(NOVA_NFS, return_value=nfs or {}):
            return self.masakari._get_host_failure_overrides()

    def test_host_path_keeps_limit(self):
        self.assertEqual(self._overrides(), {})

    def test_ceph_has_no_limit(self):
        self.assertEqual(self._overrides(ceph=True),
                         {'max_evacuate_local_image_disk_gb': 0})

    def test_pvc_has_no_limit(self):
        self.assertEqual(self._overrides(pvc={'enabled': True}),
                         {'max_evacuate_local_image_disk_gb': 0})

    def test_nfs_has_no_limit(self):
        self.assertEqual(self._overrides(nfs={'enabled': True}),
                         {'max_evacuate_local_image_disk_gb': 0})

    def test_remote_storage_label_ignored(self):
        dbutils.create_test_label(host_id=self.host.id,
                                  label_key=common.LABEL_REMOTE_STORAGE,
                                  label_value=common.LABEL_VALUE_ENABLED)
        self.assertEqual(self._overrides(), {})

    def test_in_conf_overrides(self):
        with mock.patch(NOVA_BACKEND, return_value=True), \
                mock.patch(NOVA_PVC, return_value={}), \
                mock.patch(NOVA_NFS, return_value={}):
            conf = self.masakari._get_conf_overrides()
        self.assertEqual(conf['masakari']['host_failure'],
                         {'max_evacuate_local_image_disk_gb': 0})
        self.assertEqual(conf['masakari']['DEFAULT']['masakari_api_listen'],
                         '::')


class MasakariNovaStorageConfTest(MasakariHelmTestCase,
                                  dbbase.ControllerHostTestCase):
    """The disk limit follows the nova chart storage_conf."""

    def setUp(self):
        super(MasakariNovaStorageConfTest, self).setUp()
        self.masakari = masakari.MasakariHelm(mock.Mock(dbapi=self.dbapi))

    def _nova_first(self, backend=None):
        user = ''
        if backend:
            user = yaml.safe_dump({'storage_conf': {
                'storage_backends': [{'name': backend, 'enabled': True}],
                'volume_storage_class_priority': [backend]}})
        dbutils.create_test_helm_overrides(
            app_id=self.app.id, name=app_constants.HELM_CHART_NOVA,
            namespace=common.HELM_NS_OPENSTACK, user_overrides=user)

    def test_default_keeps_limit(self):
        self._nova_first()
        self.assertEqual(self.masakari._get_host_failure_overrides(), {})

    def test_host_path_keeps_limit(self):
        self._nova_first(app_constants.HOST_PATH_BACKEND_NAME)
        self.assertEqual(self.masakari._get_host_failure_overrides(), {})

    def test_nfs_has_no_limit(self):
        self._nova_first(app_constants.NFS_BACKEND_NAME)
        self.assertEqual(self.masakari._get_host_failure_overrides(),
                         {'max_evacuate_local_image_disk_gb': 0})

    @mock.patch('k8sapp_openstack.utils.get_available_volume_backends',
                return_value={})
    def test_pvc_has_no_limit(self, _classes):
        # The storage class isn't resolved here; pvc is still nova's backend.
        self._nova_first(app_constants.PVC_BACKEND_NAME)
        self.assertEqual(self.masakari._get_host_failure_overrides(),
                         {'max_evacuate_local_image_disk_gb': 0})

    @mock.patch('k8sapp_openstack.utils.is_ceph_backend_available',
                return_value=(True, None))
    def test_ceph_has_no_limit(self, _rook):
        self._nova_first(app_constants.NOVA_CEPH_BACKEND_NAME)
        self.assertEqual(self.masakari._get_host_failure_overrides(),
                         {'max_evacuate_local_image_disk_gb': 0})

    @mock.patch('k8sapp_openstack.utils.is_ceph_backend_available',
                return_value=(False, None))
    def test_ceph_without_rook_keeps_limit(self, _rook):
        # nova falls back to local disks, so the limit stays.
        self._nova_first(app_constants.NOVA_CEPH_BACKEND_NAME)
        self.assertEqual(self.masakari._get_host_failure_overrides(), {})


@mock.patch(NOVA_NFS, return_value={})
@mock.patch(NOVA_PVC, return_value={})
@mock.patch(NOVA_BACKEND, return_value=False)
class MasakariGetOverrideTest(MasakariHelmTestCase,
                              dbbase.ControllerHostTestCase):
    @mock.patch('k8sapp_openstack.utils.is_openstack_https_ready',
                return_value=False)
    def test_masakari_overrides(self, *_):
        overrides = self.operator.get_helm_chart_overrides(
            app_constants.HELM_CHART_MASAKARI,
            cnamespace=common.HELM_NS_OPENSTACK)

        # The instance monitor is enabled; the host monitor is left disabled
        # (it needs the Node-read RBAC and taint-gate).
        self.assertEqual(overrides['manifests']['instance_monitor'], True)

        # masakari-api binds :: so it is reachable on IPv6-only deployments.
        self.assertEqual(
            overrides['conf']['masakari']['DEFAULT']['masakari_api_listen'],
            '::')

        # api, engine and host monitor replicas track the provisioned
        # controller count.
        replicas = overrides['pod']['replicas']
        self.assertIn('masakari_api', replicas)
        self.assertIn('masakari_engine', replicas)
        self.assertEqual(replicas['masakari_api'],
                         replicas['masakari_host_monitor'])

        # The endpoints must carry the auth blocks so the chart does not fall
        # back to its hardcoded defaults - oslo_db.auth.admin is what the
        # db-init job needs (the "Access denied for user root" fix).
        self.assertOverridesParameters(overrides, {
            'endpoints': {
                'identity': {
                    'auth': {
                        'admin': {
                            'password': mock.ANY,
                            'region_name': mock.ANY,
                        },
                        'masakari': {
                            'password': mock.ANY,
                            'region_name': mock.ANY,
                        },
                    },
                },
                'oslo_db': {
                    'auth': {
                        'admin': {
                            'password': mock.ANY,
                        },
                        'masakari': {
                            'password': mock.ANY,
                        },
                    },
                },
                'oslo_messaging': {
                    'auth': {
                        'admin': {
                            'password': mock.ANY,
                        },
                        'masakari': {
                            'password': mock.ANY,
                        },
                    },
                },
                'instance_ha': {
                    'host_fqdn_override': {
                        'public': {},
                    },
                },
            },
        })

    @mock.patch('k8sapp_openstack.utils.is_openstack_https_ready',
                return_value=False)
    def test_masakari_overrides_invalid_namespace(self, *_):
        self.assertRaises(
            exception.InvalidHelmNamespace,
            self.operator.get_helm_chart_overrides,
            app_constants.HELM_CHART_MASAKARI,
            cnamespace=common.HELM_NS_DEFAULT)

    @mock.patch('k8sapp_openstack.utils.is_openstack_https_ready',
                return_value=False)
    def test_masakari_overrides_missing_namespace(self, *_):
        overrides = self.operator.get_helm_chart_overrides(
            app_constants.HELM_CHART_MASAKARI)

        # With no namespace the full override dict is returned, keyed by the
        # openstack namespace.
        self.assertIsInstance(overrides, dict)
        self.assertIn(common.HELM_NS_OPENSTACK, overrides)

    @mock.patch('os.path.exists', return_value=True)
    @mock.patch('six.moves.builtins.open', mock.mock_open(read_data="fake"))
    @mock.patch('k8sapp_openstack.utils.is_openstack_https_ready',
                return_value=True)
    @mock.patch(
        'k8sapp_openstack.utils.get_openstack_certificate_values',
        return_value={
            app_constants.OPENSTACK_CERT: 'fake',
            app_constants.OPENSTACK_CERT_KEY: 'fake',
            app_constants.OPENSTACK_CERT_CA: 'fake',
        })
    def test_masakari_overrides_https_enabled(self, *_):
        overrides = self.operator.get_helm_chart_overrides(
            app_constants.HELM_CHART_MASAKARI,
            cnamespace=common.HELM_NS_OPENSTACK)

        # HTTPS only changes the public endpoint. The certificates manifest
        # stays off: in this chart it only enables backend MariaDB/RabbitMQ TLS.
        self.assertOverridesParameters(overrides, {
            'endpoints': {
                'instance_ha': {
                    'scheme': {'public': 'https'},
                    'port': {'api': {'public': 443}},
                },
            },
        })
        # conf carries the api bind host and the host_failure disk limit,
        # not a keystone_authtoken cafile.
        self.assertEqual(sorted(overrides['conf']['masakari']),
                         ['DEFAULT', 'host_failure'])
        self.assertNotIn('certificates', overrides['manifests'])


class MasakariBootstrapOverrideTest(dbbase.ControllerHostTestCase):
    def setUp(self):
        super(MasakariBootstrapOverrideTest, self).setUp()
        self.masakari = masakari.MasakariHelm(mock.Mock(dbapi=self.dbapi))

    @mock.patch('k8sapp_openstack.helm.masakari.get_hosts_uuids',
                return_value=[{'name': 'compute-1', 'uuid': 'b'},
                              {'name': 'compute-0', 'uuid': 'a'}])
    @mock.patch('sysinv.common.utils.is_aio_simplex_system',
                return_value=False)
    def test_bootstrap_segment(self, *_):
        bootstrap = self.masakari._get_bootstrap_overrides()

        # Only the host list comes from the plugin; the segment itself is
        # defined in the static overrides. Sorted, so the overrides only
        # change with the host list.
        self.assertEqual(bootstrap, {
            'enabled': True,
            'structured': {
                'segments': {
                    'stx_compute': {'hosts': ['compute-0', 'compute-1']},
                },
            },
        })

    @mock.patch('k8sapp_openstack.helm.masakari.get_hosts_uuids',
                return_value=[])
    @mock.patch('sysinv.common.utils.is_aio_simplex_system',
                return_value=False)
    def test_bootstrap_no_compute_hosts(self, *_):
        # An empty list is still passed so the Job removes the last host.
        bootstrap = self.masakari._get_bootstrap_overrides()

        self.assertTrue(bootstrap['enabled'])
        self.assertEqual(
            bootstrap['structured']['segments']['stx_compute']['hosts'], [])

    @mock.patch('k8sapp_openstack.helm.masakari.get_hosts_uuids')
    @mock.patch('sysinv.common.utils.is_aio_simplex_system',
                return_value=True)
    def test_bootstrap_disabled_on_aio_simplex(self, _simplex, get_hosts):
        self.assertEqual(self.masakari._get_bootstrap_overrides(),
                         {'enabled': False})
        get_hosts.assert_not_called()

    @mock.patch('k8sapp_openstack.helm.masakari._get_value_from_application',
                return_value=['compute-1', 'compute-9'])
    @mock.patch('k8sapp_openstack.helm.masakari.get_hosts_uuids',
                return_value=[{'name': 'compute-1', 'uuid': 'b'},
                              {'name': 'compute-0', 'uuid': 'a'}])
    @mock.patch('sysinv.common.utils.is_aio_simplex_system',
                return_value=False)
    def test_bootstrap_exclude_hosts(self, _simplex, _hosts, get_value):
        # Excluded hosts are left out, so the Job removes them and doesn't add
        # them back. A name that isn't a host yet is just ignored.
        bootstrap = self.masakari._get_bootstrap_overrides()

        self.assertEqual(
            bootstrap['structured']['segments']['stx_compute']['hosts'],
            ['compute-0'])
        get_value.assert_called_once_with(
            [], app_constants.HELM_CHART_MASAKARI,
            app_constants.OVERRIDE_MASAKARI_EXCLUDE_HOSTS)

    @mock.patch('k8sapp_openstack.helm.masakari._get_value_from_application',
                return_value='compute-1')
    @mock.patch('k8sapp_openstack.helm.masakari.get_hosts_uuids',
                return_value=[{'name': 'compute-1', 'uuid': 'b'},
                              {'name': 'compute-0', 'uuid': 'a'}])
    @mock.patch('sysinv.common.utils.is_aio_simplex_system',
                return_value=False)
    def test_bootstrap_exclude_hosts_not_a_list(self, *_):
        # The pre-apply check reports it; the host list is left whole.
        bootstrap = self.masakari._get_bootstrap_overrides()

        self.assertEqual(
            bootstrap['structured']['segments']['stx_compute']['hosts'],
            ['compute-0', 'compute-1'])

    @mock.patch('k8sapp_openstack.helm.masakari._get_value_from_application',
                side_effect=exception.KubeAppNotFound(name='stx-openstack'))
    @mock.patch('k8sapp_openstack.helm.masakari.get_hosts_uuids',
                return_value=[{'name': 'compute-0', 'uuid': 'a'}])
    @mock.patch('sysinv.common.utils.is_aio_simplex_system',
                return_value=False)
    def test_bootstrap_exclude_hosts_no_app(self, *_):
        bootstrap = self.masakari._get_bootstrap_overrides()

        self.assertEqual(
            bootstrap['structured']['segments']['stx_compute']['hosts'],
            ['compute-0'])
