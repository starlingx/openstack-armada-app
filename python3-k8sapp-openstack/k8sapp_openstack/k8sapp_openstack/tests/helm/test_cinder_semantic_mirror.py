#
# Copyright (c) 2026 Wind River Systems, Inc.
#
# SPDX-License-Identifier: Apache-2.0
#

"""The pre-apply artifact check mirrors the chart's mount destinations and the
static defaults of the values that become mounts. These tests compare both with
their sources: cinder-static-overrides.yaml, and the chart's own
cinder.utils.chart_mount_paths rendered with helm (skipped without helm or the
pinned chart tarball, like the other render tests).
"""

import json
import os
import shutil
import subprocess  # nosec B404
import tempfile

import mock
import testtools
import yaml

from k8sapp_openstack import utils as app_utils
from k8sapp_openstack.common import constants as app_constants
from k8sapp_openstack.tests.helm import test_cinder_artifacts as render

STATIC_OVERRIDES = os.path.join(
    render.REPO_ROOT, "stx-openstack-helm-fluxcd", "stx-openstack-helm-fluxcd",
    "manifests", "cinder", "cinder-static-overrides.yaml")


def _lookup(data, dotted):
    current = data
    for key in dotted.split("."):
        if not isinstance(current, dict) or key not in current:
            return False, None
        current = current[key]
    return True, current


def _fake_user_overrides(values):
    """app_utils.get_user_override over a plain values dictionary."""
    def lookup(chart, name):
        assert chart == app_constants.HELM_CHART_CINDER
        return _lookup(values, name)
    return lookup


class StaticOverridesMirrorTestCase(testtools.TestCase):

    def setUp(self):
        super(StaticOverridesMirrorTestCase, self).setUp()
        with open(STATIC_OVERRIDES) as handle:
            self.static = yaml.safe_load(handle)

    def test_configuration_defaults_match_the_static_overrides(self):
        for name, default in app_constants.CINDER_CONF_MOUNT_DEFAULTS:
            found, value = _lookup(self.static, name)
            self.assertTrue(found, "%s is not in the static overrides" % name)
            self.assertEqual(default, value, name)

    def test_the_static_coordination_backend_mounts_nothing(self):
        found, url = _lookup(
            self.static, app_constants.OVERRIDE_COORDINATION_BACKEND_URL)
        self.assertTrue(found)
        self.assertFalse(url.startswith("file://"), url)

    def test_backup_mount_point_base_default_matches(self):
        found, value = _lookup(
            self.static, app_constants.OVERRIDE_BACKUP_MOUNT_POINT_BASE)
        self.assertTrue(found)
        self.assertEqual(app_constants.CINDER_BACKUP_MOUNT_POINT_BASE, value)

    def test_artifacts_default_to_an_empty_list(self):
        found, value = _lookup(self.static, app_constants.OVERRIDE_ARTIFACTS)
        self.assertTrue(found)
        self.assertEqual([], value)

    def test_consumers_are_rendered_by_default(self):
        for name in ("manifests.deployment_volume",
                     "manifests.deployment_backup"):
            self.assertEqual((True, True), _lookup(self.static, name))


class ChartMountPathsMirrorTestCase(render.CinderArtifactRenderTestCase):
    """The lifecycle destination list equals the chart's own."""

    TEMPLATE = "zz-chart-paths.yaml"

    def chart_paths(self, user_values=None):
        """Destinations cinder.utils.chart_mount_paths yields for the values."""
        template = os.path.join(self.chart, "templates", self.TEMPLATE)
        with open(template, "w") as handle:
            handle.write(
                'paths: {{ splitList "\\n" (tuple . "cinder_volume" '
                '| include "cinder.utils.chart_mount_paths") | toJson }}\n')
        self.addCleanup(os.remove, template)

        tmp = tempfile.mkdtemp(prefix="cinder-values-")
        self.addCleanup(shutil.rmtree, tmp, True)
        command = ["helm", "template", "c", self.chart,
                   "-s", "templates/" + self.TEMPLATE, "-f", STATIC_OVERRIDES]
        if user_values:
            path = os.path.join(tmp, "user.yaml")
            with open(path, "w") as handle:
                yaml.safe_dump(user_values, handle)
            command += ["-f", path]
        result = subprocess.run(  # nosec B603
            command, capture_output=True, text=True, check=False)
        self.assertEqual(0, result.returncode, result.stderr[-600:])
        lines = [line for line in result.stdout.splitlines()
                 if line.startswith("paths: ")]
        self.assertEqual(1, len(lines), result.stdout[-400:])
        return json.loads(lines[0][len("paths: "):])

    def lifecycle_paths(self, user_values=None):
        lookup = _fake_user_overrides(user_values or {})
        with mock.patch.object(app_utils, "get_user_override",
                               side_effect=lookup):
            return app_utils.get_cinder_chart_mount_paths()

    def test_defaults_match_the_chart(self):
        self.assertEqual(set(self.chart_paths()), set(self.lifecycle_paths()))

    def test_fixed_destinations_are_all_in_the_chart(self):
        chart = set(self.chart_paths())
        for path in app_constants.CINDER_CHART_MOUNT_PATHS:
            self.assertIn(path, chart)

    def test_user_overrides_match_the_chart(self):
        values = {"conf": {"cinder": {
            "oslo_concurrency": {"lock_path": "/custom/lock"},
            "DEFAULT": {"state_path": "/custom/state",
                        "log_config_append": "/custom/log/logging.conf",
                        "backup_posix_path": "/custom/backup"},
            "coordination": {"backend_url": "file:///custom/coordination"},
        }}}
        self.assertEqual(set(self.chart_paths(values)),
                         set(self.lifecycle_paths(values)))

    def test_a_non_file_coordination_backend_matches_the_chart(self):
        values = {"conf": {"cinder": {"coordination": {
            "backend_url": "memcached://memcached:11211"}}}}
        self.assertEqual(set(self.chart_paths(values)),
                         set(self.lifecycle_paths(values)))
