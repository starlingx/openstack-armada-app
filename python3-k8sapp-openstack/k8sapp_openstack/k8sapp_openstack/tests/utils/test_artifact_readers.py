#
# Copyright (c) 2026 Wind River Systems, Inc.
#
# SPDX-License-Identifier: Apache-2.0
#

"""Readers of the stored Cinder user overrides, against the test database."""

import mock
from sysinv.common import constants
from sysinv.tests.db import base
from sysinv.tests.db import utils as dbutils

from k8sapp_openstack import utils as app_utils
from k8sapp_openstack.common import artifacts
from k8sapp_openstack.common import constants as app_constants

VOLUME = app_constants.ARTIFACT_COMPONENT_VOLUME
BACKUP = app_constants.ARTIFACT_COMPONENT_BACKUP
CINDER = app_constants.HELM_CHART_CINDER


class ArtifactReadersBase(base.DbTestCase):

    def setUp(self):
        super(ArtifactReadersBase, self).setUp()
        self.app = dbutils.create_test_app(
            name='wr-openstack', app_version='26.10-0',
            status=constants.APP_APPLY_SUCCESS)

    def set_overrides(self, text):
        dbutils.create_test_helm_overrides(
            app_id=self.app.id, name=CINDER,
            namespace=app_constants.HELM_NS_OPENSTACK,
            user_overrides=text)


class GetUserOverrideTest(ArtifactReadersBase):

    def test_no_overrides(self):
        self.set_overrides(None)
        self.assertEqual((False, None),
                         app_utils.get_user_override(CINDER, 'a.b'))

    def test_absent_key(self):
        self.set_overrides('a:\n  other: 1\n')
        self.assertEqual((False, None),
                         app_utils.get_user_override(CINDER, 'a.b'))

    def test_value(self):
        self.set_overrides('a:\n  b:\n    - x\n')
        self.assertEqual((True, ['x']),
                         app_utils.get_user_override(CINDER, 'a.b'))

    def test_explicit_null_is_found(self):
        self.set_overrides('storage_conf:\n  artifacts: null\n')
        self.assertEqual(
            (True, None),
            app_utils.get_user_override(
                CINDER, app_constants.OVERRIDE_ARTIFACTS))
        self.assertEqual(
            'default', app_utils._get_value_from_application(
                'default', CINDER, app_constants.OVERRIDE_ARTIFACTS))

    def test_empty_list_and_false_are_found(self):
        self.set_overrides('a:\n  empty: []\n  disabled: false\n')
        self.assertEqual((True, []),
                         app_utils.get_user_override(CINDER, 'a.empty'))
        self.assertEqual((True, False),
                         app_utils.get_user_override(CINDER, 'a.disabled'))

    def test_path_through_a_non_mapping_is_absent(self):
        self.set_overrides('a: scalar\n')
        self.assertEqual((False, None),
                         app_utils.get_user_override(CINDER, 'a.b'))

    def test_database_unavailable(self):
        with mock.patch.object(app_utils.dbapi, 'get_instance',
                               return_value=None):
            self.assertEqual((False, None),
                             app_utils.get_user_override(CINDER, 'a'))


class CinderComponentEnabledTest(ArtifactReadersBase):

    def enabled(self, component, chart_enabled=True):
        with mock.patch.object(app_utils.cutils, 'is_chart_enabled',
                               return_value=chart_enabled):
            return app_utils.is_cinder_component_enabled(
                self.dbapi, 'wr-openstack', component)

    def test_enabled_by_default(self):
        self.set_overrides(None)
        self.assertTrue(self.enabled(VOLUME))
        self.assertTrue(self.enabled(BACKUP))

    def test_user_flag_disables_only_that_component(self):
        self.set_overrides('manifests:\n  deployment_backup: false\n')
        self.assertTrue(self.enabled(VOLUME))
        self.assertFalse(self.enabled(BACKUP))

    def test_user_flag_true_keeps_it_enabled(self):
        self.set_overrides('manifests:\n  deployment_backup: true\n')
        self.assertTrue(self.enabled(BACKUP))

    def test_null_flag_removes_the_key_so_the_chart_does_not_render(self):
        self.set_overrides('manifests:\n  deployment_volume: null\n')
        self.assertFalse(self.enabled(VOLUME))

    def test_disabled_chart_disables_both(self):
        self.set_overrides(None)
        self.assertFalse(self.enabled(VOLUME, chart_enabled=False))
        self.assertFalse(self.enabled(BACKUP, chart_enabled=False))

    def test_replicas_do_not_matter(self):
        self.set_overrides('pod:\n  replicas:\n    backup: 0\n')
        self.assertTrue(self.enabled(BACKUP))


class CinderEffectiveMountsTest(ArtifactReadersBase):

    MOUNT_A = {'name': 'a', 'mountPath': '/opt/a'}
    VOLUME_A = {'name': 'a', 'emptyDir': {}}
    PLUGIN = {'volumeMounts': [{'name': 'p', 'mountPath': '/opt/conversion'}],
              'volumes': [{'name': 'p', 'hostPath': {'path': '/opt/conversion'}}]}
    EXTRA = ('storage_conf:\n  extra_mounts:\n    cinder_volume:\n'
             '      volumeMounts:\n        - {name: a, mountPath: /opt/a}\n'
             '      volumes:\n        - {name: a, emptyDir: {}}\n')
    USER = 'pod:\n  mounts:\n    cinder_volume:\n      cinder_volume:\n'

    def effective(self, component=VOLUME):
        return app_utils.get_cinder_effective_mounts(component, self.PLUGIN)

    def test_without_overrides_the_plugin_mounts_are_used(self):
        self.set_overrides(None)
        self.assertEqual(
            (self.PLUGIN['volumeMounts'], self.PLUGIN['volumes']),
            self.effective())

    def test_extra_mounts_follow_the_plugin_mounts(self):
        self.set_overrides(self.EXTRA)
        mounts, volumes = self.effective()
        self.assertEqual(self.PLUGIN['volumeMounts'] + [self.MOUNT_A], mounts)
        self.assertEqual(self.PLUGIN['volumes'] + [self.VOLUME_A], volumes)
        self.assertEqual(
            (self.PLUGIN['volumeMounts'], self.PLUGIN['volumes']),
            self.effective(BACKUP))

    def test_a_user_list_replaces_the_plugin_and_extra_mounts(self):
        self.set_overrides(self.EXTRA + self.USER +
                           '        volumeMounts:\n'
                           '          - {name: u, mountPath: /opt/u}\n')
        mounts, volumes = self.effective()
        self.assertEqual([{'name': 'u', 'mountPath': '/opt/u'}], mounts)
        # Only the list the user set is replaced.
        self.assertEqual(self.PLUGIN['volumes'] + [self.VOLUME_A], volumes)

    def test_an_empty_user_list_still_replaces(self):
        self.set_overrides(self.EXTRA + self.USER + '        volumeMounts: []\n')
        self.assertEqual([], self.effective()[0])

    def test_a_null_user_list_still_replaces(self):
        self.set_overrides(self.EXTRA + self.USER + '        volumes: null\n')
        self.assertEqual([], self.effective()[1])

    def test_malformed_entries_are_ignored_not_rejected(self):
        self.set_overrides(
            self.USER + '        volumeMounts:\n          - junk\n'
            '          - {name: x}\n          - {name: y, mountPath: 5}\n'
            '          - {name: a, mountPath: /opt/a}\n'
            '        volumes:\n          - junk\n'
            '          - {name: a, emptyDir: {}}\n')
        self.assertEqual(([self.MOUNT_A], [self.VOLUME_A]), self.effective())

    def _not_a_list(self, name, value):
        self.set_overrides(self.USER + '        %s: %s\n' % (name, value))
        error = self.assertRaises(artifacts.ArtifactError, self.effective)
        self.assertEqual(
            'pod.mounts.cinder_volume.cinder_volume.' + name, error.config_path)

    def test_a_user_mount_list_that_is_not_a_list_is_rejected(self):
        self._not_a_list('volumeMounts', 'not-a-list')

    def test_a_user_volume_list_that_is_not_a_list_is_rejected(self):
        self._not_a_list('volumes', '{a: 1}')


class CinderChartMountPathsTest(ArtifactReadersBase):

    def test_defaults_include_the_static_lock_path(self):
        self.set_overrides(None)
        paths = app_utils.get_cinder_chart_mount_paths()
        for path in app_constants.CINDER_CHART_MOUNT_PATHS:
            self.assertIn(path, paths)
        self.assertIn('/var/lib/oslo-lock', paths)

    def test_user_values_replace_the_defaults(self):
        self.set_overrides(
            'conf:\n  cinder:\n'
            '    oslo_concurrency:\n      lock_path: /custom/lock\n'
            '    DEFAULT:\n      state_path: /custom/state\n'
            '      log_config_append: /custom/log/logging.conf\n'
            '      backup_posix_path: /custom/backup\n')
        paths = app_utils.get_cinder_chart_mount_paths()
        for path in ('/custom/lock', '/custom/state',
                     '/custom/log/logging.conf', '/custom/backup'):
            self.assertIn(path, paths)
        self.assertNotIn('/var/lib/oslo-lock', paths)

    def test_file_coordination_backend_is_a_mount(self):
        self.set_overrides(
            'conf:\n  cinder:\n    coordination:\n'
            '      backend_url: file:///custom/coordination\n')
        self.assertIn('/custom/coordination',
                      app_utils.get_cinder_chart_mount_paths())

    def test_other_coordination_backends_are_not(self):
        self.set_overrides(
            'conf:\n  cinder:\n    coordination:\n'
            '      backend_url: memcached://host:11211\n')
        paths = app_utils.get_cinder_chart_mount_paths()
        self.assertFalse([p for p in paths if 'memcached' in p])
