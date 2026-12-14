#
# Copyright (c) 2020-2026 Wind River Systems, Inc.
#
# SPDX-License-Identifier: Apache-2.0
#

import os

import mock
from sysinv.common import exception
from sysinv.helm import common
from sysinv.tests.db import base as dbbase
from sysinv.tests.db import utils as dbutils
from sysinv.tests.helm import base
import yaml

from k8sapp_openstack.common import constants as app_constants
from k8sapp_openstack.helm import keystone
from k8sapp_openstack.tests import test_plugins


class KeystoneHelmTestCase(test_plugins.K8SAppOpenstackAppMixin,
                           base.HelmTestCaseMixin):
    def setUp(self):
        super(KeystoneHelmTestCase, self).setUp()
        self.app = dbutils.create_test_app(name=self.app_name)


class KeystoneGetOverrideTest(KeystoneHelmTestCase,
                            dbbase.ControllerHostTestCase):
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_external_federation_urls', return_value={})
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_oidc_overrides', return_value={})
    @mock.patch('k8sapp_openstack.utils.is_openstack_https_ready', return_value=False)
    @mock.patch('k8sapp_openstack.utils._get_value_from_application', return_value=False)
    def test_keystone_overrides(self, *_):
        overrides = self.operator.get_helm_chart_overrides(
            app_constants.HELM_CHART_KEYSTONE,
            cnamespace=common.HELM_NS_OPENSTACK)
        self.assertOverridesParameters(overrides, {
            'pod': {},
            'endpoints': {
                'identity': {
                    'host_fqdn_override': {
                        'public': {},
                    },
                },
            },
            'conf': {},
            'network': {},
        })

    @mock.patch('os.path.exists', return_value=True)
    @mock.patch('six.moves.builtins.open', mock.mock_open(read_data="fake"))
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_external_federation_urls', return_value={})
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_oidc_overrides', return_value={})
    @mock.patch('k8sapp_openstack.utils.is_openstack_https_ready', return_value=True)
    @mock.patch('k8sapp_openstack.utils._get_value_from_application', return_value=False)
    @mock.patch(
        'k8sapp_openstack.helm.openstack.OpenstackBaseHelm.get_ca_file',
        return_value='/etc/ssl/private/openstack/ca-cert.pem'
    )
    @mock.patch(
        'k8sapp_openstack.utils.get_openstack_certificate_values',
        return_value={
            app_constants.OPENSTACK_CERT: 'fake',
            app_constants.OPENSTACK_CERT_KEY: 'fake',
            app_constants.OPENSTACK_CERT_CA: 'fake'
        }
    )
    def test_keystone_overrides_https_enabled(self, *_):
        overrides = self.operator.get_helm_chart_overrides(
            app_constants.HELM_CHART_KEYSTONE,
            cnamespace=common.HELM_NS_OPENSTACK)

        self.assertOverridesParameters(overrides, {
            'endpoints': {
                'identity': {
                    'auth': {
                        'admin': {
                            'cacert': keystone.KeystoneHelm.get_ca_file(),
                            'password': mock.ANY,
                            'region_name': mock.ANY,
                        },
                        'test': {
                            'cacert': keystone.KeystoneHelm.get_ca_file(),
                            'password': mock.ANY,
                            'region_name': mock.ANY,
                        },
                        'stx_admin': {
                            'cacert': keystone.KeystoneHelm.get_ca_file(),
                            'password': mock.ANY,
                            'region_name': mock.ANY,
                        },
                    },
                    'host_fqdn_override': {
                        'public': {
                            # 'host': mock.ANY,
                            'tls': {
                                'ca': 'fake',
                                'crt': 'fake',
                                'key': 'fake',
                            },
                        },
                    },
                },
            },
            'manifests': {
                'certificates': True,
            },
            'secrets': {
                'tls': {
                    'identity': {
                        'api': {
                            'internal': 'keystone-tls-public',
                        },
                    },
                },
            },
        })

    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_external_federation_urls', return_value={})
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_oidc_overrides', return_value={})
    @mock.patch('k8sapp_openstack.utils.is_openstack_https_ready', return_value=False)
    @mock.patch('k8sapp_openstack.utils._get_value_from_application', return_value=False)
    def test_keystone_overrides_invalid_namespace(self, *_):
        """
        Asserts that an exception is raised if an invalid namespace
        is given when retrieving Helm override parameters.
        """
        self.assertRaises(exception.InvalidHelmNamespace,
                          self.operator.get_helm_chart_overrides,
                          app_constants.HELM_CHART_KEYSTONE,
                          cnamespace=common.HELM_NS_DEFAULT)

    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_external_federation_urls', return_value={})
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_oidc_overrides', return_value={})
    @mock.patch('k8sapp_openstack.utils.is_openstack_https_ready', return_value=False)
    @mock.patch('k8sapp_openstack.utils._get_value_from_application', return_value=False)
    def test_keystone_overrides_missing_namespace(self, *_):
        """
        Tests that the default Helm override parameters
        are returned when no namespace is passed.
        """
        overrides = self.operator.get_helm_chart_overrides(
            app_constants.HELM_CHART_KEYSTONE)
        self.assertIsInstance(overrides, dict)
        self.assertIn(common.HELM_NS_OPENSTACK, overrides)

    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_external_federation_urls', return_value={})
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_oidc_overrides', return_value={})
    @mock.patch('k8sapp_openstack.utils.is_openstack_https_ready', return_value=False)
    @mock.patch('k8sapp_openstack.utils._get_value_from_application', return_value=False)
    def test_delete_project_policy_includes_domain_manager_and_protection(self, *_):
        """Verify delete_project policy has domain manager grant and protection guard."""
        overrides = self.operator.get_helm_chart_overrides(
            app_constants.HELM_CHART_KEYSTONE,
            cnamespace=common.HELM_NS_OPENSTACK)
        policy = overrides['conf']['policy']
        rule = policy['identity:delete_project']
        self.assertIn('role:manager', rule)
        self.assertIn('domain_id:%(target.project.domain_id)s', rule)
        self.assertIn('not None:%(target.project.domain_id)s', rule)
        self.assertIn('not rule:protected_projects', rule)

    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_external_federation_urls', return_value={})
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_oidc_overrides', return_value={})
    @mock.patch('k8sapp_openstack.utils.is_openstack_https_ready', return_value=False)
    @mock.patch('k8sapp_openstack.utils._get_value_from_application', return_value=False)
    def test_delete_user_policy_includes_domain_manager_and_protection(self, *_):
        """Verify delete_user policy has domain manager grant and protection guard."""
        overrides = self.operator.get_helm_chart_overrides(
            app_constants.HELM_CHART_KEYSTONE,
            cnamespace=common.HELM_NS_OPENSTACK)
        policy = overrides['conf']['policy']
        rule = policy['identity:delete_user']
        self.assertIn('role:manager', rule)
        self.assertIn('token.domain.id:%(target.user.domain_id)s', rule)
        self.assertIn('rule:protected_admins', rule)
        self.assertIn('rule:protected_services', rule)


class KeystoneDexFederationTest(KeystoneHelmTestCase,
                                dbbase.ControllerHostTestCase):
    """Tests for the DEX federation override generation.

    Covers the two-gate fix: auth methods and trusted_dashboard must be
    generated whenever is_dex_federation_enabled() is true, from a single
    evaluation threaded down to every DEX-dependent section, and the auth
    methods list must preserve pre-existing methods such as
    application_credential. The explicit and auto-detection paths that
    make up that predicate are exercised on the predicate itself, in
    tests/utils/test_utils.py, where they are observable.
    """

    def _keystone(self):
        return keystone.KeystoneHelm(self.operator)

    def _auth_method_list(self):
        result = self._keystone()._get_keystone_auth_methods()
        return result['methods'].split(',')

    # ---- _get_keystone_auth_methods: append to the default set ----

    def test_auth_methods_append_to_keystone_default(self):
        """Append mapped/openid to the Keystone default set without
        dropping any of it (oauth1 and application_credential included)."""
        method_list = self._auth_method_list()

        for base_method in ('external', 'password', 'token', 'oauth1',
                            'application_credential'):
            self.assertIn(base_method, method_list)
        self.assertIn('mapped', method_list)
        self.assertIn('openid', method_list)

    def test_auth_methods_no_duplicates(self):
        """mapped is already in the default set, so it is not duplicated
        when the DEX methods are appended; openid is added once."""
        method_list = self._auth_method_list()

        self.assertEqual(len(method_list), len(set(method_list)))
        self.assertEqual(method_list.count('mapped'), 1)
        self.assertEqual(method_list.count('openid'), 1)
        self.assertEqual(method_list[-1], 'openid')

    # ---- _get_conf_keystone_overrides: gate on the passed-in bool ----

    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_keystone_trusted_dashboard',
                return_value={'trusted_dashboard': 'x'})
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_keystone_auth_methods',
                return_value={'methods': ('external,password,token,'
                                          'application_credential,mapped,'
                                          'openid')})
    def test_keystone_overrides_include_dex_sections_when_enabled(self, *_):
        overrides = self._keystone()._get_conf_keystone_overrides(
            dex_enabled=True)

        self.assertIn('auth', overrides)
        self.assertIn('federation', overrides)

    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_keystone_trusted_dashboard',
                return_value={'trusted_dashboard': 'x'})
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_keystone_auth_methods',
                return_value={'methods': 'external,password,token'})
    def test_keystone_overrides_exclude_dex_sections_when_disabled(self, *_):
        overrides = self._keystone()._get_conf_keystone_overrides(
            dex_enabled=False)

        self.assertNotIn('auth', overrides)
        self.assertNotIn('federation', overrides)

    # ---- _get_conf_overrides: explicit OR auto, single evaluation ----

    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_external_federation_urls',
                return_value={'external': {}})
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_oidc_overrides',
                return_value={})
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_conf_keystone_overrides',
                return_value={})
    @mock.patch('k8sapp_openstack.helm.keystone.is_dex_federation_enabled')
    def test_conf_overrides_dex_federation_enabled(
            self, mock_federation_enabled, *_):
        """DEX federation enabled renders dex_idp."""
        mock_federation_enabled.return_value = True

        overrides = self._keystone()._get_conf_overrides()

        self.assertTrue(
            overrides['federation'].get('dex_idp', {}).get('enabled'))

    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_external_federation_urls',
                return_value={'external': {}})
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_oidc_overrides',
                return_value={})
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_conf_keystone_overrides',
                return_value={})
    @mock.patch('k8sapp_openstack.helm.keystone.is_dex_federation_enabled')
    def test_conf_overrides_disabled_when_neither(
            self, mock_federation_enabled, *_):
        """Federation disabled produces no dex_idp key."""
        mock_federation_enabled.return_value = False

        overrides = self._keystone()._get_conf_overrides()

        self.assertNotIn('dex_idp', overrides['federation'])

    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_external_federation_urls',
                return_value={'external': {}})
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_oidc_overrides',
                return_value={})
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_conf_keystone_overrides',
                return_value={})
    @mock.patch('k8sapp_openstack.helm.keystone.is_dex_federation_enabled')
    def test_conf_overrides_decision_evaluated_once(
            self, mock_federation_enabled, mock_ks_overrides, *_):
        """The enablement decision is made once and threaded down.

        is_dex_federation_enabled() must be called exactly once and its
        result passed to _get_conf_keystone_overrides().
        """
        mock_federation_enabled.return_value = True

        self._keystone()._get_conf_overrides()

        self.assertEqual(mock_federation_enabled.call_count, 1)
        mock_ks_overrides.assert_called_once_with(True)

    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_external_federation_urls',
                return_value={'external': {}})
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_oidc_overrides',
                return_value={})
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_conf_keystone_overrides',
                return_value={})
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._num_provisioned_controllers',
                return_value=2)
    @mock.patch('k8sapp_openstack.helm.keystone.is_dex_federation_enabled',
                return_value=False)
    def test_conf_overrides_memcache_replicas_follow_controllers(self, *_):
        """OIDCMemCacheReplicas matches the memcached pod count so every
        keystone-api replica lists the same memcached instances."""
        overrides = self._keystone()._get_conf_overrides()

        self.assertEqual(
            overrides['federation']['wsgi']['OIDCMemCacheReplicas'], 2)


# Repository root, from k8sapp_openstack/tests/helm/ up to openstack-armada-app/.
REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), *([os.pardir] * 5)))
MANIFESTS_DIR = os.path.join(
    REPO_ROOT, "stx-openstack-helm-fluxcd", "stx-openstack-helm-fluxcd",
    "manifests")

# Charts whose listeners are only present once the chart is enabled.
DISABLED_BY_DEFAULT = (
    app_constants.HELM_CHART_MASAKARI,
    app_constants.HELM_CHART_BARBICAN,
    app_constants.HELM_CHART_GNOCCHI,
    app_constants.HELM_CHART_IRONIC,
)

DEFAULT_LISTENER_NAMES = [
    'keystone-https',
    'glance-https',
    'cinder-https',
    'nova-https',
    'nova-api-internal-https',
    'novncproxy-https',
    'neutron-https',
    'heat-https',
    'cloudformation-https',
    'placement-https',
    'horizon-https',
    'aodh-https',
]


class KeystoneGatewayApiListenersTest(KeystoneHelmTestCase,
                                      dbbase.ControllerHostTestCase):
    """Tests for the listener list handed to the Gateway API ListenerSet."""

    def _keystone(self):
        return keystone.KeystoneHelm(self.operator)

    def _listeners(self, domain='example.test', https_ready=True,
                   disabled=DISABLED_BY_DEFAULT):
        """Run _get_gateway_api_listeners with the system state mocked.

        :param domain: endpoint_domain value, None when not configured
        :param https_ready: result of the system wide HTTPS check
        :param disabled: charts reported as disabled
        """
        domain_param = mock.Mock(value=domain) if domain is not None else None

        def chart_operator(chart_name):
            return mock.Mock(
                _is_enabled=mock.Mock(
                    side_effect=lambda app, chart, ns: chart not in disabled))

        app = mock.Mock()
        app.name = app_constants.HELM_APP_OPENSTACK

        with mock.patch.object(keystone.KeystoneHelm, '_get_service_parameter',
                               return_value=domain_param), \
                mock.patch.object(keystone.KeystoneHelm,
                                  '_is_openstack_https_ready',
                                  return_value=https_ready), \
                mock.patch.object(keystone.KeystoneHelm, '_get_chart_operator',
                                  side_effect=chart_operator), \
                mock.patch('k8sapp_openstack.helm.keystone.find_openstack_app',
                           return_value=app), \
                mock.patch('k8sapp_openstack.helm.keystone.get_services_fqdn_pattern',
                           return_value=app_constants.SERVICES_FQDN_PATTERN):
            return self._keystone()._get_gateway_api_listeners()

    def _by_name(self, listeners):
        return {item['name']: item for item in listeners}

    def test_default_install_lists_the_default_listeners(self):
        listeners = self._listeners()
        self.assertEqual(DEFAULT_LISTENER_NAMES,
                         [item['name'] for item in listeners])

    def test_hostnames_and_secrets(self):
        listeners = self._by_name(self._listeners())
        expected = {
            'keystone-https': ('keystone.example.test', 'keystone-tls-public'),
            'glance-https': ('glance.example.test', 'glance-tls-public'),
            'cinder-https': ('cinder.example.test', 'cinder-tls-public'),
            'nova-https': ('nova.example.test', 'nova-tls-public'),
            'nova-api-internal-https': ('nova-api-internal.example.test',
                                        'nova-tls-public'),
            'novncproxy-https': ('novncproxy.example.test',
                                 'nova-novncproxy-tls-public'),
            'neutron-https': ('neutron.example.test', 'neutron-tls-public'),
            'heat-https': ('heat.example.test', 'heat-tls-public'),
            'cloudformation-https': ('cloudformation.example.test',
                                     'cloudformation-tls-public'),
            'placement-https': ('placement.example.test',
                                'placement-tls-public'),
            'horizon-https': ('horizon.example.test', 'horizon-tls-public'),
            'aodh-https': ('aodh.example.test', 'aodh-tls-public'),
        }
        self.assertEqual(sorted(expected), sorted(listeners))
        for name, (hostname, secret) in expected.items():
            self.assertEqual(hostname, listeners[name]['hostname'])
            self.assertEqual(secret, listeners[name]['secret'])

    def test_hostname_is_lowercase(self):
        listeners = self._by_name(self._listeners(domain='Example.TEST'))
        self.assertEqual('keystone.example.test',
                         listeners['keystone-https']['hostname'])

    def test_no_endpoint_domain_gives_no_listeners(self):
        self.assertEqual([], self._listeners(domain=None))

    def test_certificate_missing_gives_no_listeners(self):
        """HTTPS not ready means no listener at all, not a plain HTTP one."""
        self.assertEqual([], self._listeners(https_ready=False))

    def test_disabled_chart_has_no_listener(self):
        names = [item['name'] for item in self._listeners()]
        self.assertNotIn('masakari-https', names)
        self.assertNotIn('barbican-https', names)
        self.assertNotIn('gnocchi-https', names)
        self.assertNotIn('ironic-https', names)

    def test_enabled_chart_has_a_listener(self):
        listeners = self._by_name(self._listeners(
            disabled=(app_constants.HELM_CHART_BARBICAN,
                      app_constants.HELM_CHART_GNOCCHI,
                      app_constants.HELM_CHART_IRONIC)))
        self.assertEqual(13, len(listeners))
        self.assertEqual('masakari.example.test',
                         listeners['masakari-https']['hostname'])
        self.assertEqual('masakari-tls-public',
                         listeners['masakari-https']['secret'])

    def test_best_effort_charts_have_listeners_when_enabled(self):
        listeners = self._by_name(self._listeners(disabled=()))
        for service in ('barbican', 'gnocchi', 'ironic'):
            self.assertEqual('%s-tls-public' % service,
                             listeners[service + '-https']['secret'])

    def test_heat_yields_two_listeners(self):
        names = [item['name'] for item in self._listeners()]
        self.assertIn('heat-https', names)
        self.assertIn('cloudformation-https', names)

    def test_heat_disabled_removes_both_listeners(self):
        names = [item['name'] for item in self._listeners(
            disabled=DISABLED_BY_DEFAULT + (app_constants.HELM_CHART_HEAT,))]
        self.assertNotIn('heat-https', names)
        self.assertNotIn('cloudformation-https', names)

    def test_nova_yields_three_listeners(self):
        names = [item['name'] for item in self._listeners()]
        for name in ('nova-https', 'nova-api-internal-https',
                     'novncproxy-https'):
            self.assertIn(name, names)

    def test_nova_disabled_removes_its_listeners(self):
        names = [item['name'] for item in self._listeners(
            disabled=DISABLED_BY_DEFAULT + (app_constants.HELM_CHART_NOVA,))]
        for name in ('nova-https', 'nova-api-internal-https',
                     'novncproxy-https'):
            self.assertNotIn(name, names)

    def test_services_without_a_listener(self):
        names = [item['name'] for item in self._listeners(disabled=())]
        for service in ('fm', 'fm-rest-api', 'ceilometer', 'rabbitmq',
                        'watcher', 'keystone-api-proxy'):
            self.assertNotIn(service + '-https', names)

    def test_listener_names_are_unique(self):
        names = [row[0] + '-https'
                 for row in keystone.KeystoneHelm.GATEWAY_API_LISTENER_TABLE]
        self.assertEqual(len(names), len(set(names)))

    def test_table_secrets_match_the_static_overrides(self):
        """Each Secret in the table is a public TLS Secret of its chart."""
        for service, secret, chart in \
                keystone.KeystoneHelm.GATEWAY_API_LISTENER_TABLE:
            path = os.path.join(MANIFESTS_DIR, chart,
                                '%s-static-overrides.yaml' % chart)
            with open(path) as handle:
                static = yaml.safe_load(handle)
            public_secrets = set()
            for entry in static['secrets']['tls'].values():
                for api in entry.values():
                    if isinstance(api, dict) and 'public' in api:
                        public_secrets.add(api['public'])
            self.assertIn(
                secret, public_secrets,
                '%s: %s is not a public TLS Secret in %s' % (
                    service, secret, path))

    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_external_federation_urls', return_value={})
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_oidc_overrides', return_value={})
    @mock.patch('k8sapp_openstack.utils.is_openstack_https_ready', return_value=False)
    @mock.patch('k8sapp_openstack.utils._get_value_from_application', return_value=False)
    def test_overrides_always_carry_the_listener_list(self, *_):
        """The list is emitted without an endpoint domain, as an empty list."""
        overrides = self.operator.get_helm_chart_overrides(
            app_constants.HELM_CHART_KEYSTONE,
            cnamespace=common.HELM_NS_OPENSTACK)
        self.assertEqual({'listeners': []}, overrides['gatewayApi'])

    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_gateway_api_listeners',
                return_value=[{'name': 'keystone-https',
                               'hostname': 'keystone.example.test',
                               'secret': 'keystone-tls-public'}])
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_external_federation_urls', return_value={})
    @mock.patch('k8sapp_openstack.helm.keystone.KeystoneHelm._get_oidc_overrides', return_value={})
    @mock.patch('k8sapp_openstack.utils.is_openstack_https_ready', return_value=False)
    @mock.patch('k8sapp_openstack.utils._get_value_from_application', return_value=False)
    def test_overrides_pass_the_listeners_through(self, *_):
        overrides = self.operator.get_helm_chart_overrides(
            app_constants.HELM_CHART_KEYSTONE,
            cnamespace=common.HELM_NS_OPENSTACK)
        self.assertEqual(
            [{'name': 'keystone-https',
              'hostname': 'keystone.example.test',
              'secret': 'keystone-tls-public'}],
            overrides['gatewayApi']['listeners'])

    def test_static_override_has_the_gate_off(self):
        path = os.path.join(MANIFESTS_DIR, 'keystone',
                            'keystone-static-overrides.yaml')
        with open(path) as handle:
            static = yaml.safe_load(handle)
        self.assertFalse(static['gatewayApi']['enabled'])
        self.assertEqual({'name': '', 'namespace': ''},
                         static['gatewayApi']['parentRef'])
        self.assertEqual([], static['gatewayApi']['listeners'])
        self.assertIsInstance(static['extraObjects'], dict)
