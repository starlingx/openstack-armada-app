#
# Copyright (c) 2023-2026 Wind River Systems, Inc.
#
# SPDX-License-Identifier: Apache-2.0
#
from copy import deepcopy
from grp import getgrnam
from http import HTTPStatus
import json
import os
from pathlib import Path
from pwd import getpwnam
import re
import secrets
import shutil
import threading
import time
from typing import Generator
from typing import Optional
from typing import Tuple

from cephclient import wrapper as ceph
from eventlet.green import subprocess
from keystoneauth1 import session as ks_session
from keystoneauth1.identity import v3 as ks_v3
from kubernetes.client.rest import ApiException as KubeApiException
from oslo_config import cfg
from oslo_log import log as logging
from oslo_serialization import base64
import requests
from sysinv.common import constants
from sysinv.common import exception
from sysinv.common import kubernetes
from sysinv.common import utils as cutils
from sysinv.common.retrying import retry
from sysinv.conductor import kube_app
from sysinv.db import api as dbapi
from sysinv.helm import common as helm_common
from sysinv.helm import utils as helm_utils
import yaml

from k8sapp_openstack.common import artifacts
from k8sapp_openstack.common import constants as app_constants

LOG = logging.getLogger(__name__)


def find_openstack_app(db):
    """Find an OpenStack app by name suffix, excluding inactive versions."""
    for app in db.kube_app_get_all():
        if app.name.endswith(constants.HELM_APP_OPENSTACK):
            return app
    raise exception.KubeAppNotFound(
        name="endswith '{}'".format(constants.HELM_APP_OPENSTACK))


def _get_value_from_application(default_value, chart_name, override_name):
    """
    Gets a value from the app constants or from the
    Helm overrides

    :param default_value: The value to return if there are no overrides
    :param chart_name: The name of the chart to look for the overrides
    :param override_name: The name of the field in values.yaml
    """
    # If the database in unavailable, return the default value
    value = default_value
    db = dbapi.get_instance()
    if db is None:
        return value

    # However, the user might have overriden the default
    # pattern. If that is the case, fetch and return the
    # user-defined one.
    # If the database is available, get the Helm overrides
    # for it. Return the default value if no overrides are
    # present, and return the override if it exists.
    app = find_openstack_app(db)

    override = db.helm_override_get(
        app_id=app.id,
        name=chart_name,
        namespace=app_constants.HELM_NS_OPENSTACK,
    )

    if override.user_overrides:
        user_overrides = yaml.load(
            override.user_overrides, Loader=yaml.FullLoader
        )

        # Deep lookup (supports nested keys)
        keys = override_name.split(".")
        current = user_overrides
        for key in keys:
            if isinstance(current, dict):
                current = current.get(key)
            else:
                current = None
                break

        # If found, use it; otherwise, keep default
        value = current if current is not None else default_value

    return value


def get_user_override(chart_name, override_name, app_id=None):
    """Look up a dotted key in the stored user overrides of a chart.

    :param app_id: sysinv id of the app whose overrides are read. Defaults to
        the OpenStack app found by name; pass it when two versions of the app
        exist, e.g. during an application-update.
    :returns: (found, value). Unlike _get_value_from_application, a key set
        to null is found: Helm removes such a key from the final values.
    """
    db = dbapi.get_instance()
    if db is None:
        return False, None

    if app_id is None:
        app_id = find_openstack_app(db).id
    override = db.helm_override_get(
        app_id=app_id,
        name=chart_name,
        namespace=app_constants.HELM_NS_OPENSTACK,
    )
    if not override.user_overrides:
        return False, None

    current = yaml.load(override.user_overrides, Loader=yaml.FullLoader)
    for key in override_name.split("."):
        if not isinstance(current, dict) or key not in current:
            return False, None
        current = current[key]
    return True, current


def is_cinder_component_enabled(db, app_name, component):
    """True if the chart and manifests.deployment_<component> are enabled."""
    if not cutils.is_chart_enabled(db, app_name,
                                   app_constants.HELM_CHART_CINDER,
                                   app_constants.HELM_NS_OPENSTACK):
        return False
    found, value = get_user_override(
        app_constants.HELM_CHART_CINDER, "manifests.deployment_" + component)
    return bool(value) if found else True


def get_cinder_effective_mounts(component, plugin_mounts):
    """Return (volume_mounts, volumes) of a consumer before artifacts.

    Helm replaces lists: a pod.mounts list set by the user replaces the one
    the plugin generates (plugin_mounts, then storage_conf.extra_mounts).
    """
    chart = app_constants.HELM_CHART_CINDER
    key = app_constants.ARTIFACT_COMPONENT_POD_KEYS[component]
    pod_mounts = "pod.mounts.%s.%s" % (key, key)
    _, extra = get_user_override(chart, "storage_conf.extra_mounts." + key)
    extra = extra if isinstance(extra, dict) else {}

    def effective(name):
        found, value = get_user_override(chart, "%s.%s" % (pod_mounts, name))
        if not found:
            extra_list = extra.get(name)
            value = list(plugin_mounts.get(name, [])) + (
                extra_list if isinstance(extra_list, list) else [])
        elif value is not None and not isinstance(value, list):
            # The chart appends artifacts to this list.
            raise artifacts.ArtifactError(
                "%s.%s" % (pod_mounts, name),
                "expected a list, got %s" % type(value).__name__)
        return [v for v in value or [] if isinstance(v, dict)]

    mounts = [m for m in effective("volumeMounts")
              if isinstance(m.get("mountPath"), str)]
    return mounts, effective("volumes")


def get_cinder_chart_mount_paths():
    """Destinations the Cinder chart mounts itself, on the effective config."""
    chart = app_constants.HELM_CHART_CINDER
    paths = list(app_constants.CINDER_CHART_MOUNT_PATHS)
    for name, default in app_constants.CINDER_CONF_MOUNT_DEFAULTS:
        found, value = get_user_override(chart, name)
        paths.append(value if found else default)

    found, url = get_user_override(
        chart, app_constants.OVERRIDE_COORDINATION_BACKEND_URL)
    if found and isinstance(url, str) and url.startswith("file://"):
        paths.append(url[len("file://"):])
    return [p for p in paths if isinstance(p, str) and p]


# Same budget and same predicate as the platform kubernetes calls, so a
# transient blip is absorbed while a deterministic failure is not: the
# predicate retries only MaxRetryError and FORBIDDEN, leaving a corrupt
# release payload or any other API status to raise on the first attempt
# rather than holding a pre-apply hook for the full budget.
@retry(stop_max_attempt_number=kubernetes.API_RETRY_ATTEMPT_NUMBER,
       wait_fixed=kubernetes.API_RETRY_INTERVAL,
       retry_on_exception=(
           kubernetes.KubeOperator._retry_on_urllibs3_MaxRetryError))
def _get_helm_release_values(release_name, namespace) -> Optional[dict]:
    """Get values from a deployed Helm release by reading the release secret.

    Absence and unreadability are reported differently, because callers
    need to tell a genuinely uninstalled release apart from a read that
    failed. Returning None for both would force every caller to treat a
    transient Kubernetes API error as a permanent misconfiguration.

    :param release_name: The name of the helm release (e.g., 'oidc-dex')
    :param namespace: The namespace where the release is deployed

    :returns: Optional[dict] -- the release values, or None if the
              release is not deployed

    :raises: the underlying exception if the release cannot be read or
             decoded, after any retries
    """
    kube = kubernetes.KubeOperator()
    secrets = kube.kube_list_secret(namespace)
    if not secrets:
        return None

    prefix = f"sh.helm.release.v1.{release_name}.v"
    release_secrets = [
        s for s in secrets
        if s.metadata.name.startswith(prefix)
    ]

    if not release_secrets:
        return None

    latest_secret = max(
        release_secrets,
        key=lambda s: int(s.metadata.name.split('.v')[-1])
    )

    release_data = latest_secret.data.get('release')
    if not release_data:
        return None

    decompressed = helm_utils.decompress_helm_release_data(release_data)
    release_json = json.loads(decompressed)
    return release_json.get('config', {})


def is_user_overrides_available(chart_name, override_name) -> bool:
    """
    Checks if a Helm Chart has user overrides defined

    :param chart_name: The name of the chart to look for the overrides
    :param override_name: The name of the field in values.yaml

    :returns: bool -- True if user overrides exists for the given field; False otherwise
    """
    override = _get_value_from_application(
        default_value=None,
        chart_name=chart_name,
        override_name=override_name
    )
    return override is not None


def override_configs(config: dict, overrides: dict) -> dict:
    """ Override configuration dictionary with another one.

    Args:
        config (dict): The original configuration dictionary.
        overrides (dict): The dictionary with overriding values.

    Returns:
        dict: The resulting configuration dictionary after applying overrides.

    Note:
        - This function performs a deep copy of the original configuration to avoid
          modifying it in place.
        - If both the original and overriding values for a key are dictionaries,
          the function merges them recursively.
        - For lists and other non-dictionary types, the overriding value completely
          replaces the original value.

    Example:
        original_config = {
            'database': {
                'host': 'localhost',
                'port': 3306,
                'credentials': {
                    'username': 'admin',
                    'password': 'admin123'
                }
            },
            'features': ['feature1', 'feature2']
        }
        overrides = {
            'database': {
                'port': 5432,
                'credentials': {
                    'password': 'newpassword'
                }
            },
            'features': ['feature3']
        }
        result = override_configs(original_config, overrides)
        # result will be:
        {
            'database': {
                'host': 'localhost',
                'port': 5432,
                'credentials': {
                    'username': 'admin',
                    'password': 'newpassword'
                }
            },
            'features': ['feature3']
        }
    """
    result = deepcopy(config)
    for k, val in overrides.items():
        if k in result and isinstance(result[k], dict) and isinstance(val, dict):
            result[k] = override_configs(result[k], val)
        else:
            result[k] = deepcopy(val)
    return result


def get_services_fqdn_pattern() -> str:
    """Get services FQDN configuration pattern

    :returns: str -- The services FQDN endpoint pattern
    """
    return _get_value_from_application(
            default_value=app_constants.SERVICES_FQDN_PATTERN,
            chart_name=app_constants.HELM_CHART_CLIENTS,
            override_name="serviceEndpointPattern")


def is_openstack_https_ready(service_name: str = app_constants.HELM_CHART_CLIENTS):
    """Check if OpenStack is ready for HTTPS.

    This function returns True if the necessary HTTPS certificates are either
    present as file content in the specified directory or defined in the system
    overrides. Specifically, it checks for the presence of the primary
    certificate and key files, while skipping the optional CA certificate.

    Args:
        service_name (str): The name of the Helm chart, used to check certificates.
                            Defaults to `app_constants.HELM_CHART_CLIENTS`.

    Returns:
        bool: True if all required HTTPS certificates are present;
              False otherwise.
    """
    # If the service name was not defined, check for the actual certificate files
    certificates = get_openstack_certificate_values(service_name)
    for cert_name in certificates:
        # The CA certificate (Certificate Authority) is not
        # required for HTTPs to be enabled, so we skip it.
        if cert_name == app_constants.OPENSTACK_CERT_CA:
            continue

        # Check if the value is defined
        if not certificates[cert_name]:
            return False
    return True


def get_openstack_certificate_values(service_name: str = app_constants.HELM_CHART_CLIENTS) -> dict:
    """Retrieve the OpenStack certificate values for HTTPS readiness.

    This function retrieves the certificate, key, and CA values required for HTTPS
    connections for the OpenStack charts. It first attempts to load these values from
    a Kubernetes secret named `<service_name>-tls-public` in the `openstack`
    namespace. If the secret does not exist or is unavailable, it defaults to
    reading the values from Helm overrides. If neither the secret nor the overrides
    are defined, it defaults to reading certificate files directly from the filesystem.

    Args:
        service_name (str): The name of the Helm chart, used to construct the secret name.
                            Defaults to `app_constants.HELM_CHART_CLIENTS`.

    Returns:
        dict[str, str]: A dictionary containing the following keys:
            - app_constants.OPENSTACK_CERT: The primary HTTPS certificate.
            - app_constants.OPENSTACK_CERT_KEY: The corresponding private key.
            - app_constants.OPENSTACK_CERT_CA: The CA certificate, if defined.

            If any of these values are unavailable, their dictionary entries are set to `None`.
    """
    # If the forceReadCertificateFiles value is set to true, then always
    # try to get the overrides from the files.
    force_read = _get_value_from_application(
            default_value=app_constants.FORCE_READ_CERT_FILES,
            chart_name=app_constants.HELM_CHART_CLIENTS,
            override_name="forceReadCertificateFiles")
    if force_read:
        LOG.debug("forceReadCertificateFiles is True. Reading certificates values from files")
        return _get_openstack_certificate_files()

    # Search for the <service_name>-tls-public secret
    try:
        # Get secret
        secret_name = f"{service_name}-tls-public"
        kube = kubernetes.KubeOperator()
        secret = kube.kube_get_secret(name=secret_name, namespace=app_constants.HELM_NS_OPENSTACK)

        # Make sure secret has 'data' attribute
        if not hasattr(secret, 'data'):
            # Simply raise an Exception here to use certificate files instead
            LOG.debug(f"Secret {secret_name} has no data attribute")
            raise Exception

        data = secret.data

        # Check for the cert and key files in the secret's data.
        # No need to check for the CA file, as it's not mandatory to have it.
        if "tls.crt" not in data or "tls.key" not in data:
            LOG.warning(f"Secret {secret_name} does not contain 'tls.crt' or 'tls.key'")
            raise Exception

        tls_crt = base64.decode_as_text(data['tls.crt'])
        tls_key = base64.decode_as_text(data['tls.key'])

        # Check and decode CA certificate, if present
        ca_crt = base64.decode_as_text(data['ca.crt']) if "ca.crt" in data else None

        # Prepare and return certificate dictionary
        certs_dict = {
            app_constants.OPENSTACK_CERT: tls_crt,
            app_constants.OPENSTACK_CERT_KEY: tls_key,
            app_constants.OPENSTACK_CERT_CA: ca_crt
        }
    except Exception:
        # Something went wrong, read certificate files.
        # This could mean that this is an upload and there are no overrides,
        # or that the host_fqdn_override is empty
        LOG.debug(f"Secret {secret_name} not found for chart {service_name}. "
                  "Attempting to retrieve OpenStack certificates from files.")
        certs_dict = _get_openstack_certificate_files()

    return certs_dict


def _get_openstack_certificate_files():
    """Retrieve OpenStack certificate files for HTTPS connections.

    This function gathers the file paths for the OpenStack certificate, key, and CA
    certificate, using default values or application-specific overrides as defined
    in Helm configurations. It reads and returns the content of each file path.

    Returns:
        dict[str, str]: A dictionary containing:
            - app_constants.OPENSTACK_CERT: Contents of the primary certificate file.
            - app_constants.OPENSTACK_CERT_KEY: Contents of the private key file.
            - app_constants.OPENSTACK_CERT_CA: Contents of the CA certificate file.

            If any of the files are unavailable or empty, their corresponding entries
            in the dictionary will be `None`.
    """
    openstack_cert_file_path = _get_value_from_application(
            default_value=app_constants.OPENSTACK_CERT_FILE_DEFAULT,
            chart_name=app_constants.HELM_CHART_CLIENTS,
            override_name="openstackCertificateFile")

    openstack_cert_key_file_path = _get_value_from_application(
            default_value=app_constants.OPENSTACK_CERT_KEY_FILE_DEFAULT,
            chart_name=app_constants.HELM_CHART_CLIENTS,
            override_name="openstackCertificateKeyFile")

    openstack_cert_ca_file_path = _get_value_from_application(
            default_value=app_constants.OPENSTACK_CERT_CA_FILE_DEFAULT,
            chart_name=app_constants.HELM_CHART_CLIENTS,
            override_name="openstackCertificateCAFile")

    return {
        app_constants.OPENSTACK_CERT: _get_file_content(openstack_cert_file_path),
        app_constants.OPENSTACK_CERT_KEY: _get_file_content(openstack_cert_key_file_path),
        app_constants.OPENSTACK_CERT_CA: _get_file_content(openstack_cert_ca_file_path)
    }


def directory_files(path: str) -> Generator:
    """Simple generator to iterate over files from a directory.

    For each `next()` call (or iteration), returns a file path
    string, e.g., `/path/to/file`.

    :param path: The directory path.
    :returns: Generator -- The file generator.
    """

    directories = [path]
    while directories:
        directory = Path(directories.pop(0))
        for pathname in directory.glob("*"):
            if pathname.is_dir():
                directories.append(str(pathname))
                continue
            else:
                yield str(pathname)


def get_clients_working_directory() -> str:
    """Get OpenStack clients' working directory path.

    :returns: str -- The clients' working directory path.
    """
    return _get_value_from_application(
            default_value=app_constants.CLIENTS_WORKING_DIR,
            chart_name=app_constants.HELM_CHART_CLIENTS,
            override_name="workingDirectoryPath")


def reset_clients_working_directory_permissions(path: str) -> bool:
    """Reset OpenStack clients' working directory permissions.

    :param path: The clients' working directory path.
    :returns: bool -- `True`, if the permissions have been reset.
                      `False`, if otherwise.
    """

    # Get the ideal UID and GID for the clients' working directory.
    try:
        WORKING_DIR_UID = getpwnam(
            app_constants.CLIENTS_WORKING_DIR_USER
        ).pw_uid
        WORKING_DIR_GID = getgrnam(
            app_constants.CLIENTS_WORKING_DIR_GROUP
        ).gr_gid
    except KeyError:
        LOG.error(
            "Unable to get UID of user "
            f"`{app_constants.CLIENTS_WORKING_DIR_USER}` and/or "
            f"GID of group `{app_constants.CLIENTS_WORKING_DIR_GROUP}."
        )
        return False

    try:
        # Reset clients' working directory permissions.
        os.chmod(path, mode=0o770)
        os.chown(path, uid=WORKING_DIR_UID, gid=WORKING_DIR_GID)

        for filepath in directory_files(path=path):
            # For files in the root directory,
            # reset both UID and GID to the ideal values.
            if Path(filepath).parent == Path(path):
                os.chown(filepath, uid=WORKING_DIR_UID, gid=WORKING_DIR_GID)
            else:
                # For files in user subdirectories,
                # only reset the GID to the ideal value.
                os.chown(filepath, uid=-1, gid=WORKING_DIR_GID)
    except Exception as e:
        LOG.error(
            "Unable to reset clients' working directory "
            f"`{path}` permissions: {e}"
        )
        return False
    return True


def create_clients_working_directory(
    path: str = ""
) -> bool:
    """Create OpenStack clients' working directory.

    :param path: The working directory path (optional).
                 If not specified, it will assume either the default or the
                 user-defined working directory path. The latter has priority
                 over the former.
    :returns: bool -- `True`, if clients' working directory has been created.
                      `False`, if otherwise.
    """

    # Get the ideal UID and GID for the clients' working directory.
    try:
        WORKING_DIR_UID = getpwnam(
            app_constants.CLIENTS_WORKING_DIR_USER
        ).pw_uid
        WORKING_DIR_GID = getgrnam(
            app_constants.CLIENTS_WORKING_DIR_GROUP
        ).gr_gid
    except KeyError:
        LOG.error(
            "Unable to get UID of user "
            f"`{app_constants.CLIENTS_WORKING_DIR_USER}` and/or "
            f"GID of group `{app_constants.CLIENTS_WORKING_DIR_GROUP}."
        )
        return False

    # Create clients' working directory.
    # (Ignore if it already exists)
    if not path:
        path = get_clients_working_directory()

    working_directory = Path(path)
    working_directory.mkdir(exist_ok=True)

    # Change clients' working directory permissions.
    try:
        os.chmod(str(working_directory), mode=0o770)
        os.chown(
            str(working_directory),
            uid=WORKING_DIR_UID,
            gid=WORKING_DIR_GID,
        )
    except Exception as e:
        LOG.error(
            "Unable to change clients' working directory "
            f"`{str(working_directory)}` permissions: {e}"
        )
        return False
    return True


def delete_clients_working_directory(
        path: str = ""
) -> bool:
    """Delete OpenStack clients' working directory.

    :param path: The working directory path (optional).
                 If not specified, it will assume either the default or the
                 user-defined working directory path. The latter has priority
                 over the former.
    :returns: bool -- `True`, if clients' working directory has been deleted.
                      `False`, if otherwise.
    """

    if path:
        working_directory = path
    else:
        working_directory = get_clients_working_directory()

    # If it is a user-defined working directory, do not delete it.
    # It may contain files that are used by other users and/or programs.
    if working_directory != app_constants.CLIENTS_WORKING_DIR:
        LOG.warning(
            f"Unable to delete OpenStack clients' working directory "
            f"`{working_directory}`. "
            f"Directory is user-defined and cannot be deleted."
        )
        return False

    # If it is the default working directory, search for additional
    # files that might have been created by users.
    for filepath in directory_files(path=working_directory):
        # Ignore files in the root directory.
        if Path(filepath).parent == Path(working_directory):
            continue

        # If there is at least one file created by users outside the
        # root directory, that is, in a user subdirectory, it means
        # that we cannot delete the clients' working directory.
        LOG.warning(
            f"Unable to delete OpenStack clients' working directory "
            f"`{working_directory}`. "
            f"There are one or more user files in subdirectories."
        )
        return False

    shutil.rmtree(working_directory, ignore_errors=True)
    return True


def get_ceph_fsid():
    """Get Ceph fsid for storage backend configuration

    Returns:
        str: Ceph's fsid if the request succeeds, None otherwise
    """
    fsid = None
    try:
        fsid = send_cmd_read_response(["ceph", "fsid"], timeout=30)
        # Check if the response includes a UUID pattern
        pattern = re.compile(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]"
                            r"{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}",
                            re.IGNORECASE)
        if len(pattern.findall(fsid)) > 0:
            fsid = fsid.strip()
            LOG.info(f'Ceph fsid {fsid} successfully recovered')
        else:
            fsid = None
            LOG.error("Ceph fsid not available through ceph fsid CLI")
    except subprocess.TimeoutExpired:
        LOG.warning("Ceph fsid CLI timed out - "
                    "Ceph cluster may be unavailable")
    except Exception as e:
        # eventlet.green.subprocess.run() raises a TimeoutExpired whose
        # class identity differs from subprocess.TimeoutExpired, so the
        # direct except above does not catch it at runtime. Detect it by
        # class name here so the timeout is reported as a warning rather
        # than a misleading error.
        if e.__class__.__name__ == "TimeoutExpired":
            LOG.warning("Ceph fsid CLI timed out - "
                        "Ceph cluster may be unavailable")
        else:
            LOG.error(f"Ceph fsid CLI failed: {str(e)}")
    return fsid


def is_central_cloud():
    db = dbapi.get_instance()
    if not db:
        LOG.error("Error checking Central Cloud. Database API isn't available")
        return False

    system = db.isystem_get_one()
    try:
        if (system.distributed_cloud_role ==
           constants.DISTRIBUTED_CLOUD_ROLE_SYSTEMCONTROLLER):
            return True
        else:
            LOG.info("System role isn't DC Central Cloud")
    except AttributeError:
        return False


def is_subcloud():
    db = dbapi.get_instance()
    system = db.isystem_get_one()

    try:
        if system.distributed_cloud_role == "subcloud":
            return True
        else:
            return False
    except AttributeError:
        return False


def _get_file_content(filename):
    """Read and return the content of a specified file.

    This function checks if a file exists at the specified path. If the file exists,
    it reads and returns the file's content. If the file is missing, it returns `None`.

    Args:
        filename (str): The path to the file to be read.

    Returns:
        str or None: The content of the file as a string, or `None` if the file does
        not exist.
    """
    if not os.path.isfile(filename):
        return None
    with open(filename) as f:
        return f.read()


def get_storage_class_names(provisioner: str = None,
                            log: bool = False) -> list[str]:
    """Return Kubernetes StorageClass names, optionally filtered by provisioner.

    Args:
        provisioner: The provisioner string to filter StorageClasses by
            (e.g., ``"csi.trident.netapp.io"``). If ``None``, returns all
            StorageClass names.
        log: Whether to enable logging for the underlying command execution via
            ``send_cmd_read_response``.

    Returns:
        A list of StorageClass names. Returns an empty list on error
        or when no matching StorageClasses are found.

    Raises:
        This function does not raise exceptions. They are caught internally, logged,
        and an empty list is returned.

    Examples:
        >>> get_storage_class_names()
        ['cephfs', 'general', 'netapp-nas-backend', 'netapp-san']

        >>> get_storage_class_names('csi.trident.netapp.io')
        ['netapp-nas-backend', 'netapp-san']
    """
    provisioner_str = provisioner if provisioner else "any"
    jsonpath = (
        f"{{range .items[?(@.provisioner==\"{provisioner}\")]}}"
        r"{.metadata.name}"
        "{\"\\n\"}"
        r"{end}"
    ) if provisioner else "{.items[*].metadata.name}"
    cmd = [
        "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
        "get", "storageclass",
        "-o", f"jsonpath={jsonpath}"
    ]
    try:
        output = send_cmd_read_response(cmd, log=log)
        if not output:
            LOG.warning(f"Unable to find storageclasses for '{provisioner_str}'"
                        " provisioner")
        return output.split()
    except Exception as e:
        LOG.error("Unexpected error while fetching storageclasses for"
                  f" '{provisioner_str}' provisioner: {e}")
        return list()


def is_netapp_storageclass_available() -> bool:
    """
    Check if there are any NetApp storageclasses defined in the system

    Returns:
        bool: True if at least one NetApp storageclass was found; false
        otherwise
    """
    netapp_storageclasses = get_storage_class_names(
        provisioner=app_constants.NETAPP_STORAGECLASS_PROVISIONER,
        log=False
    )
    if not netapp_storageclasses:
        LOG.warning("Unable to find NetApp storageclasses")
    return bool(netapp_storageclasses)


def get_pvc_storageclass(pvc_name: str) -> str:
    """This function inspects the PVC's StorageClass.

    Args:
        param pvc_name (str): Name of the PVC to inspect.

    Returns:
        str: The PVC's StorageClass or an empty string if it's not able to fetch
             the PVC's StorageClass.
    """
    cmd = [
        "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
        "-n", app_constants.HELM_NS_OPENSTACK,
        "get", "pvc", pvc_name,
        "-o", "jsonpath={.spec.storageClassName}",
    ]
    output = ""
    try:
        output = send_cmd_read_response(cmd)
        if not output:
            LOG.warning(f"Unable to find storageclasses for '{pvc_name}' "
                        "PersistentVolumeClaim")
    except Exception as e:
        LOG.error("Unexpected error while fetching storageclasses for"
                  f" '{pvc_name}' PersistentVolumeClaim: {e}")
    return output


def check_if_namespace_exists(namespace) -> bool:
    """Check if the given namespace exists.

    This function queries the Kubernetes API using
    kubectl get namespaces <namespace>.

    Returns:
        bool: 'True' if the namespace exists, 'False' otherwise.
    """
    cmd = [
        "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
        "get", "namespaces", namespace,
    ]
    output = ""
    try:
        output = send_cmd_read_response(cmd)
        return bool(output.strip())
    except Exception as e:
        LOG.error(f"Unexpected error while fetching {namespace} namespace: {e}")
        return False


def check_if_pvc_exists_in_a_namespace(namespace) -> bool:
    """Check if there is any pvc for the given namespace.

    This function queries the Kubernetes API using
    'kubectl get pvc -n <namespace>'.

    Returns:
        bool: 'True' if any PVC exists in the given namespace, 'False' otherwise.
    """
    cmd = [
        "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
        "-n", namespace,
        "get", "pvc"
    ]
    output = ""
    try:
        output = send_cmd_read_response(cmd)
        return bool(output.strip())
    except Exception as e:
        LOG.error(f"Unexpected error while fetching PVCs for {namespace}"
                  f" namespace: {e}")


def resolve_backend_storage_class(
    priority_list: list[str],
    available_backends: dict[str, str],
    backends_conf: dict[str, dict] = None,
) -> str:
    """Resolve the first StorageClass from a backend priority list.

    Backends already materialized by the caller are resolved from
    ``available_backends``. For non-strict backends with no value there, the
    Cinder ``backends_conf`` registry is consulted and ``k8s_storage_class`` is
    used when present. Missing registry entries, missing ``k8s_storage_class``
    keys, and a value of ``none`` are treated as unresolved. No fallback is
    applied; an unresolved priority list returns ``None``.

    Args:
        priority_list: Ordered list of backend identifiers, where a lower index
                       means higher priority.
        available_backends: Mapping of backend identifier to its StorageClass.
                            A falsy value (``""`` or ``None``) means the backend
                            has not resolved a StorageClass.
        backends_conf: Optional Cinder backend registry used to resolve
                       non-strict/extended backends.

    Returns:
        The resolved StorageClass name, or ``None`` when nothing resolves.
    """
    available_backends = available_backends or {}
    backends_conf_loaded = backends_conf is not None
    backends_conf = backends_conf or {}

    for backend in priority_list:
        storage_class = available_backends.get(backend)
        if not storage_class and not is_strict_backend(backend):
            if not backends_conf_loaded:
                try:
                    backends_conf = get_backends_conf()
                except (exception.HelmOverrideNotFound,
                        exception.KubeAppNotFound):
                    backends_conf = {}
                backends_conf = backends_conf or {}
                backends_conf_loaded = True
            entry = backends_conf.get(backend) or {}
            if not isinstance(entry, dict):
                entry = {}
            k8s_storage_class = entry.get('k8s_storage_class')
            if isinstance(k8s_storage_class, str):
                k8s_storage_class = k8s_storage_class.strip()
                if k8s_storage_class.lower() != 'none':
                    storage_class = k8s_storage_class
        if storage_class:
            return storage_class
    return None


def check_storageclass_change(
    priority_list: list[str],
    available_backends: dict[str, str],
    current_storage_class: str,
):
    """Validate if there was a change on the StorageClass, according to the
    priority list and backends available.

    Args:
        str: param current_storage_class: Reference StorageClass for evaluation.

        list: param priority_list: Ordered list of backend identifiers, where lower
                                   index means higher priority.
              param available_backends: Dict of backend identifiers currently available
                                        (keys), and their corresponding storage classes
                                        (values).
    Returns:
        bool: 'True' if the StorageClass changed, 'False' otherwise.
        str: Reference new StorageClass priority (``None`` when the priority
             list resolves to no available backend).
    """
    value = resolve_backend_storage_class(
        priority_list, available_backends)

    # When the priority list resolves to nothing there is no new StorageClass to
    # compare against. Treat it as "no change" so a direct call does not raise.
    if value is None:
        return False, None

    if current_storage_class and current_storage_class != value:
        return True, value
    else:
        return False, value


def check_ceph_backends(chart_name: str = app_constants.HELM_CHART_CINDER,
                          override_name: str = app_constants.OVERRIDE_STORAGE_BACKENDS) -> dict:
    """
    Check the availability of the Ceph (Rook) backend considering user overrides.
    To be considered an available backend, two conditions must be met:
    1. The backend must be discovered automatically via `is_ceph_backend_available`.
    2. If user overrides are defined for storage backends, the backend must be
       explicitly enabled in those overrides.

    Host-based Ceph support has been removed; the only supported Ceph backend
    is Rook Ceph, so the user-facing "ceph" name maps exclusively to it.

    Args:
        chart_name (str): The Helm chart name to check for user overrides.
                     Defaults to `app_constants.HELM_CHART_CINDER`.
        override_name (str): The name of the override field in values.yaml.
    Returns:
        dict: A dictionary indicating the availability of the Ceph backend:
        ```
        {
          "ceph-rook-store": True/False,
        }
        ```
    """
    ceph_backends_available = {
        app_constants.CEPH_ROOK_BACKEND_NAME:
            is_ceph_backend_available(ceph_type=constants.SB_TYPE_CEPH_ROOK)[0]
    }

    if is_user_overrides_available(chart_name=chart_name,
                                   override_name=override_name):
        enabled_backends = get_enabled_storage_backends_from_override(
            chart_name=chart_name,
            override_name=override_name
        )

        ceph_backends_available[app_constants.CEPH_ROOK_BACKEND_NAME] &= (
            app_constants.CEPH_BACKEND_NAME in enabled_backends
        )

    return ceph_backends_available


def check_netapp_backends(chart_name: str = app_constants.HELM_CHART_CINDER,
                          override_name: str = app_constants.OVERRIDE_STORAGE_BACKENDS) -> dict:
    """
    Check the availability of NetApp backends, considering user overrides.

    To be considered a available backend, two conditions must be met:
    1. The backend must be discovered automatically via `netapp_backends_auto_discovery()`.
    2. If user overrides are defined for storage backends, the backend must be
       explicitly enabled in those overrides.

    Args:
        chart_name (str): The Helm chart name to check for user overrides.
                     Defaults to `app_constants.HELM_CHART_CINDER`.
        override_name (str): The name of the override field in values.yaml.

    Returns:
        dict: A dictionary indicating the availability of each NetApp backend:
        ```
        {
          "netapp-nfs": True/False,
          "netapp-iscsi": True/False,
          "netapp-fc": True/False
        }
        ```
    """
    netapp_backends_available = netapp_backends_auto_discovery()
    if is_user_overrides_available(chart_name=chart_name,
                                   override_name=override_name):
        enabled_backends = get_enabled_storage_backends_from_override(
            chart_name=chart_name,
            override_name=override_name
        )
        netapp_backends_available[app_constants.NETAPP_NFS_BACKEND_NAME] &= (
            app_constants.NETAPP_NFS_BACKEND_NAME in enabled_backends
        )
        netapp_backends_available[app_constants.NETAPP_ISCSI_BACKEND_NAME] &= (
            app_constants.NETAPP_ISCSI_BACKEND_NAME in enabled_backends
        )
        netapp_backends_available[app_constants.NETAPP_FC_BACKEND_NAME] &= (
            app_constants.NETAPP_FC_BACKEND_NAME in enabled_backends
        )
    return netapp_backends_available


def discover_netapp_credentials(backend_type: str) -> dict:
    """
    Discover NetApp backend credentials (username and password) from Kubernetes Secrets
    referenced by TridentBackendConfig (TBC).

    This function assumes that only one protocol is deployed for the requested
    storage driver at a time. For example, `netapp-iscsi` and `netapp-fc` both use
    ``storageDriverName: ontap-san``, but you do **not** run iSCSI and FC simultaneously.
    Likewise, `netapp-nfs` uses ``storageDriverName: ontap-nas``.

    Args:
        backend_type (str):
            Logical backend type to query. Supported values:
            - `"netapp-nfs"`: filters TBCs with ``storageDriverName == "ontap-nas"``.
            - `"netapp-iscsi"`: filters TBCs with ``storageDriverName == "ontap-san"``.
            - `"netapp-fc"`: filters TBCs with ``storageDriverName == "ontap-san"``.
            Only **one** of the SAN protocols (iSCSI or FC) should be present at a time.
            If multiple TBCs match, the **first** match is used.

    Returns:
        dict:
            A dictionary with the decoded credentials:
            ```
            {
              "netapp_login": "<username>",
              "netapp_password": "<password>"
            }
            ```
            If the Secret or fields cannot be found/decoded, an empty dict
            will be returned

    Example:
        >>> discover_netapp_credentials("netapp-iscsi")
        {"netapp_login": "<username>", "netapp_password": <password>"}

        >>> discover_netapp_credentials("invalid-backend")
        {}
    """
    credentials = dict()
    bt = backend_type.strip().lower()
    if bt not in app_constants.NETAPP_SUPPORTED_BACKENDS:
        LOG.error(
            f"Unsupported backend '{bt}'. "
            f"Supported backends: {app_constants.NETAPP_SUPPORTED_BACKENDS}"
        )
        return credentials
    driver = app_constants.NETAPP_BACKEND_TO_TYPE[bt]
    san_type = app_constants.NETAPP_BACKEND_TO_SAN_TYPE.get(bt)
    jsonpath = (
        f'{{range .items[?(@.spec.storageDriverName=="{driver}")]}}'
        + r'{.spec.sanType}'
        + r'{"\t"}'
        + r'{.spec.credentials.name}'
        + r'{"\n"}'
        + r'{end}'
    )
    cmd = [
        "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
        "get", "tridentbackendconfigs",
        "-n", app_constants.OPENSTACK_NETAPP_NAMESPACE,
        "-o", f"jsonpath={jsonpath}"
    ]
    try:
        # Discover credentials secret name via tridentbackendconfigs filtered by
        # storageDriverName, with sanType discrimination for SAN backends
        output = send_cmd_read_response(cmd, log=False)
        if not output:
            LOG.error(f"No tridentbackendconfigs with storageDriverName='{driver}'"
                      "found or missing '.spec.credentials.name' definition.")
            return credentials
        secret_name = ""
        for line in output.splitlines():
            if not san_type:
                secret_name = line.strip()
                break
            line_san_type, _, line_secret = line.partition("\t")
            if line_san_type.strip() == san_type:
                secret_name = line_secret.strip()
                break
        if not secret_name:
            LOG.error(f"No tridentbackendconfigs with storageDriverName='{driver}'"
                      f" and sanType='{san_type}' found.")
            return credentials
        # Read base64(username::password) from the Secret via jsonpath
        cmd = [
            "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
            "get", "secret", secret_name,
            "-n", app_constants.OPENSTACK_NETAPP_NAMESPACE,
            "-o", "jsonpath={.data.username}{\"::\"}{.data.password}"
        ]
        b64_creds = send_cmd_read_response(cmd, log=False)
        if not b64_creds or "::" not in b64_creds:
            LOG.error(f"Secret '{secret_name}' missing credentials")
            return credentials
        b64_user, b64_pass = b64_creds.split("::", 1)
        # Decode base64 credentials
        username = base64.decode_as_text(b64_user)
        password = base64.decode_as_text(b64_pass)
        credentials['netapp_login'] = username
        credentials['netapp_password'] = password
    except Exception as e:
        LOG.error("Error recovering credentials for '{backend_type}' backend: "
                  f"{e}")
    return credentials


def discover_netapp_configs(backend_type: str) -> dict:
    """
    Discover OpenStack-compatible NetApp backend configuration from
    TridentBackendConfig (TBC) objects in the designated namespace.

    This function follows the same style and assumptions as
    ``discover_netapp_credentials``:
      - Filters TBCs **only** by ``.spec.storageDriverName``.
      - Assumes that for SAN drivers (``ontap-san``), only **one** protocol
        is deployed at a time (either iSCSI or FC). Because of this, the
        **first** matching TBC is considered authoritative.
      - Uses a single `kubectl` jsonpath call that concatenates both
        ``managementLIF`` and ``svm`` with a sentinel delimiter, then splits
        locally in Python.

    Args:
        backend_type (str):
            Logical backend type to query. Supported values:
            - `"netapp-nfs"`: filters TBCs with ``storageDriverName == "ontap-nas"``.
            - `"netapp-iscsi"`: filters TBCs with ``storageDriverName == "ontap-san"``.
            - `"netapp-fc"`: filters TBCs with ``storageDriverName == "ontap-san"``.
            Only **one** of the SAN protocols (iSCSI or FC) should be present at a time.
            If multiple TBCs match, the **first** match is used.

    Returns:
        dict:
            An OpenStack-compatible configuration dict. If discovery fails (e.g.,
            TBC fields missing), an **empty dict** is returned and an error is logged.
            Returned object (OpenStack Cinder NetApp unified driver compatible):
                {
                    "netapp_storage_protocol": "nfs" | "iscsi" | "fc",
                    "netapp_server_hostname": "<managementLIF>",
                    "netapp_server_port": <int>,
                    "netapp_transport_type": "http" | "https",
                    "netapp_vserver": "<svm>"
                }

    Example:
        >>> discover_netapp_configs("netapp-iscsi")
        {
            "volume_driver": "cinder.volume.drivers.netapp.common.NetAppDriver",
            "netapp_storage_family": "ontap_cluster",
            "netapp_storage_protocol": "iscsi",
            "netapp_vserver": "svm_iscsi",
            "netapp_server_hostname": "10.0.0.10",
            "netapp_server_port": 443,
            "netapp_transport_type": "https",
        }
    """
    openstack_config = dict()
    bt = backend_type.strip().lower()
    if bt not in app_constants.NETAPP_SUPPORTED_BACKENDS:
        LOG.error(
            f"Unsupported backend '{bt}'. "
            f"Supported backends: {app_constants.NETAPP_SUPPORTED_BACKENDS}"
        )
        return openstack_config
    driver = app_constants.NETAPP_BACKEND_TO_TYPE[bt]
    netapp_protocol = app_constants.NETAPP_BACKEND_TO_OPENSTACK_PROTOCOL[bt]
    san_type = app_constants.NETAPP_BACKEND_TO_SAN_TYPE.get(bt)
    # Emit one line per TBC: sanType\tmanagementLIF:::svm
    # For NAS, sanType is absent so kubectl omits it; the line is just managementLIF:::svm
    # For SAN, sanType discriminates between iSCSI and FC when both TBCs are present
    jsonpath = (
        f'{{range .items[?(@.spec.storageDriverName=="{driver}")]}}'
        + r'{.spec.sanType}'
        + r'{"\t"}'
        + r'{.spec.managementLIF}'
        + r'{":::"}'
        + r'{.spec.svm}'
        + r'{"\n"}'
        + r'{end}'
    )
    cmd = [
        "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
        "get", "tridentbackendconfigs",
        "-n", app_constants.OPENSTACK_NETAPP_NAMESPACE,
        "-o", f"jsonpath={jsonpath}"
    ]
    try:
        output = send_cmd_read_response(cmd, log=False).strip()
        if not output:
            LOG.error("Could not retrieve managementLIF and svm for "
                      f"driver='{driver}'.")
            return openstack_config
        mgmt_lif_svm = ""
        for line in output.splitlines():
            if not san_type:
                mgmt_lif_svm = line.strip()
                break
            line_san_type, _, rest = line.partition("\t")
            if line_san_type.strip() == san_type:
                mgmt_lif_svm = rest.strip()
                break
        if not mgmt_lif_svm or ":::" not in mgmt_lif_svm:
            LOG.error(f"No tridentbackendconfigs with storageDriverName='{driver}'"
                      f" and sanType='{san_type}' found.")
            return openstack_config
        mgmt_lif, svm = mgmt_lif_svm.split(":::", 1)
        if not mgmt_lif or not svm:
            LOG.error(f"Missing managementLIF or svm for driver='{driver}'.")
            return openstack_config
        openstack_config["volume_driver"] = app_constants.NETAPP_CINDER_VOLUME_DRIVER
        openstack_config["netapp_storage_family"] = app_constants.NETAPP_STORAGE_FAMILY
        openstack_config["netapp_storage_protocol"] = netapp_protocol
        openstack_config["netapp_vserver"] = svm
        openstack_config["netapp_server_hostname"] = mgmt_lif
        openstack_config["netapp_server_port"] = app_constants.NETAPP_DEFAULT_SERVER_PORT
        openstack_config["netapp_transport_type"] = app_constants.NETAPP_DEFAULT_SERVER_TRANSPORT_TYPE
    except Exception as e:
        LOG.error(f"Error recovering configs for '{backend_type}' backend: {e}")
    return openstack_config


def netapp_backends_auto_discovery() -> dict:
    """
    Check for the presence of NetApp backends (NFS, iSCSI and SCSi via FC) using
    storageclasses and tridentbackends objects

    Calling the 'tridentctl' directly does not work with the STX-Openstack plugins,
    so we use kubectl instead

    Returns:
        dict: A dictionary indicating the availability of 'nfs', 'iscsi' or 'fc' backends.
              Example: {"netapp-nfs": True, "netapp-iscsi": False, "netapp-fc": False}
    """
    namespace = _get_value_from_application(
        default_value=app_constants.OPENSTACK_NETAPP_NAMESPACE,
        chart_name=app_constants.HELM_CHART_CLIENTS,
        override_name="netAppNamespace")

    backends_map = {
        app_constants.NETAPP_NFS_BACKEND_NAME: False,
        app_constants.NETAPP_ISCSI_BACKEND_NAME: False,
        app_constants.NETAPP_FC_BACKEND_NAME: False
    }

    try:
        kube = kubernetes.KubeOperator()

        # Get the controller pod for NetApp
        pods = kube.kube_get_pods_by_selector(namespace,
                                              f"app={app_constants.NETAPP_CONTROLLER_LABEL}", "")
        if not pods:
            LOG.info(f"No pods were found in '{namespace}' namespace"
                      f" with 'app={app_constants.NETAPP_CONTROLLER_LABEL}' label")
            return backends_map

        # Searching for available NetApp backend protocols
        # The output will be in the format:
        # <Storage Drive Name>:<NAS Type>:<SAN Type>
        # Examples: ontap-nas:nfs:iscsi (since the type is 'ontap-nas', we'll retrieve 'nfs')
        #           ontap-san:nfs:iscsi (since the type is 'ontap-san', we'll retrieve 'iscsi')
        jsonpath = (
            r"'{range .items[*]}"
            r"{.config.ontap_config.storageDriverName}"
            "{\":\"}"
            r"{.config.ontap_config.nasType}"
            "{\":\"}"
            r"{.config.ontap_config.sanType}"
            "{\"\\n\"}"
            r"{end}'"
        )
        cmd = [
            "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
            "-n", namespace,
            "get", "tridentbackends",
            "-o", f"jsonpath={jsonpath}"
        ]
        protocol_info = send_cmd_read_response(cmd, log=False)
        if not protocol_info:
            LOG.error("Unable to get trident backends")
            return backends_map

        protocols_found = []
        for info in protocol_info.split("\n"):
            if "ontap-nas" in info:
                nas_type = info.split(":")[1].strip()
                if nas_type == app_constants.NFS_NAS_TYPE:
                    protocols_found.append(app_constants.NETAPP_NFS_BACKEND_NAME)
                else:
                    LOG.warning(f"Unknown NAS type '{nas_type}' found in "
                                "trident backends")
            elif "ontap-san" in info:
                san_type = info.split(":")[2].strip()
                if san_type == app_constants.NETAPP_FC_SAN_TYPE:
                    protocols_found.append(app_constants.NETAPP_FC_BACKEND_NAME)
                elif san_type == app_constants.NETAPP_ISCSI_SAN_TYPE:
                    protocols_found.append(app_constants.NETAPP_ISCSI_BACKEND_NAME)
                else:
                    LOG.warning(f"Unknown SAN type '{san_type}' found in "
                                "trident backends")
                protocols_found.append(info.split(":")[2])

        # Updating backends_map
        if protocols_found:
            for k in backends_map.keys():
                backends_map[k] = k in protocols_found

        return backends_map

    except KubeApiException as e:
        LOG.error(f"Failed to get trident controller pod name: {e}")
        return backends_map
    except subprocess.CalledProcessError as e:
        LOG.error(
            "Kubectl command did not return successful return code: "
            f"{e.returncode}. Error message was: {e.output}"
        )
        return backends_map
    except subprocess.TimeoutExpired as e:
        LOG.error(f"Kubectl command timed out: {e}")
        return backends_map
    except Exception as e:
        LOG.error(f"Unexpected error while fetching NetApp backends: {e}")
        return backends_map


def is_netapp_available() -> bool:
    """Checks if NetApp backend is available

    Returns:
        bool: True if Netapp backend is available; False otherwise
    """
    netapp_backends = check_netapp_backends()
    return any(netapp_backends.values())


def is_ceph_backend_available(ceph_type: str =
                              constants.SB_TYPE_CEPH_ROOK) -> tuple[bool, str]:
    """Checks if the given Ceph storage backend type is available

    Args:
        ceph_type (str): Ceph backend type. Defaults to the Rook Ceph type,
            which is the only Ceph backend supported since host-based Ceph
            was removed.

    Returns:
        tuple[bool, str]:
            bool: True if the given Ceph backend type is available, False otherwise
            message: Message complementing the return when bool is false
    """
    db = dbapi.get_instance()
    if db is None:
        message = app_constants.DB_API_NOT_AVAILABLE
        LOG.error(message)
        return False, message

    ceph_backends = db.storage_backend_get_list_by_type(
        backend_type=ceph_type)
    if (not ceph_backends) or (len(ceph_backends) == 0):
        message = f"No {ceph_type} backend available"
        LOG.warning(message)
        return False, message

    state = ceph_backends[0].state
    task = ceph_backends[0].task

    if ceph_type == constants.SB_TYPE_CEPH:
        # Based on tests, for ceph the task value cannot be verified as
        # 'applied'. Sometimes we can see the task=None even for healthy ceph.
        # host-based Ceph is no longer provisioned by stx-openstack, but the
        # function must still behave correctly if called with SB_TYPE_CEPH.
        available = (state == constants.SB_STATE_CONFIGURED)
    else:
        available = (state == constants.SB_STATE_CONFIGURED) \
                    and (task == constants.APP_APPLY_SUCCESS)

    if not available and ceph_type == constants.SB_TYPE_CEPH_ROOK:
        LOG.error(f"{ceph_type} backend is not available - "
                    f"state={state}, task={task}")
        return False, app_constants.CEPH_BACKEND_NOT_CONFIGURED
    return available, ""


def is_rook_ceph_api_available() -> bool:
    """Check if Rook Ceph manager API is available (running and responding)

    Returns:
        bool: True if Rook Ceph manager API is available, False otherwise
    """
    # Check if Rook Ceph manager pods are running
    try:
        label = f"app={app_constants.CEPH_ROOK_MANAGER_APP}"
        field_selector = app_constants.POD_SELECTOR_RUNNING
        kube = kubernetes.KubeOperator()
        pods = kube.kube_get_pods_by_selector(app_constants.HELM_NS_ROOK_CEPH,
                                              label,
                                              field_selector)
        if len(pods) == 0:
            LOG.error("Rook Ceph manager API is not running")
            return False
    except Exception as e:
        LOG.warning(f"Cannot check Rook Ceph API pods: {str(e)}")

    # Check if Rook Ceph manager API is responding
    ceph_api = ceph.CephWrapper()
    try:
        ceph_api.fsid(body='text', timeout=10)
    except Exception as e:
        LOG.error(f"Rook Ceph manager API is not responding: {str(e)}")
        return False
    LOG.info("Rook Ceph manager API is available")
    return True


def is_openstack_enabled_compute_node(host, host_labels) -> bool:
    """
    Check if a given host follows a set of rules to be considered 'openstack enabled'.
    The host must be a unlocked/provisioned Compute/Worker node.

    Args:
        host (ihost object): Host to be checked.
        host_labels (dict):  A dictionary of labels associated with the host.

    Returns:
        bool: True if conditions are met; False otherwise.
    """
    if constants.COMPUTE_NODE_LABEL not in host_labels:
        return False
    if constants.WORKER not in cutils.get_personalities(host):
        return False
    if host.invprovision in [constants.PROVISIONED, constants.PROVISIONING]:
        return True
    if host.ihost_action in [constants.UNLOCK_ACTION, constants.FORCE_UNLOCK_ACTION]:
        return True
    return False


def get_openstack_enabled_compute_nodes(hosts, labels_by_host) -> list:
    """
    Given a list of hosts, selects the ones that are 'openstack enabled'.

    Args:
        host (list): List of ihosts objects in the system.
        labels_by_host (dict): Dict that associate labels with each host by its ID.

    Returns:
        list: Subset of hosts that are 'openstack enabled'.
    """
    enabled_hosts = []
    for host in hosts:
        if is_openstack_enabled_compute_node(host, labels_by_host.get(host.id, set())):
            enabled_hosts.append(host)
    return enabled_hosts


def squash_collection_elements(collection) -> set:
    """
    Given a collection of iterable objects (sets, lists, tuples), squash all
    the unique elements into one single set

    Args:
        collection (collection of iterables): The collecton of iterables that will be
         squashed

    Returns:
        set: A set containing the unique elements found in the collection items.
    """
    squashed = set()
    for item in collection:
        squashed.update(i for i in item)
    return squashed


def is_a_valid_vswitch_label_combination(vswitch_labels, label_combinations=None) -> bool:
    """
    Check if a given set of vswitch labels is a valid combination of labels.

    Args:
        vswitch_labels (set): Set of vswitch labels to be validated.
        label_combinations (list, optional): If given, use this list of label
         combinations to build the set of vswitch labels. If not given, it will
         use the VSWITCH_ALLOWED_COMBINATIONS constant instead.

    Returns:
        bool: True if combination is valid, False otherwise
    """
    if not label_combinations:
        label_combinations = app_constants.VSWITCH_ALLOWED_COMBINATIONS
    return vswitch_labels in label_combinations


def get_interface_datanets(db=None) -> dict:
    """
    Retrieves all interface data network objects from the given database

    Args:
        db: The database instance. If not given, the default instance is used.

    Returns:
        list: A list with the interface data network objects.
    """
    if db is None:
        db = dbapi.get_instance()
    return db.interface_datanetwork_get_all()


def get_vlan_os_interface_name(ifname):
    """
    Derive the OS VLAN interface name from a platform interface name.

    Based on the naming logic from sysinv/puppet/interface.py
    get_vlan_os_ifname() method:
        vlan100     -> vlan#100     (vlan + digits)
        eth0.100    -> eth0#100     (name.digits)
        custom-vlan -> custom-vlan  (anything else, kept as-is)

    Args:
        ifname: The platform interface name (e.g. "vlan100", "eth0.100")

    Returns:
        str: The OS VLAN interface name (e.g. "vlan#100", "eth0#100")
    """
    if re.search(r"^vlan[0-9]+$", ifname):
        return "vlan#%s" % ifname[4:]
    match = re.search(r"\.[0-9]+$", ifname)
    if match:
        return ifname[:match.start()] + '#' + ifname[match.start() + 1:]
    return ifname


def platform_interface_sort_key(iface):
    """
    Sort interfaces the way the platform does.

    Replicates the ordering of sysinv/puppet/interface.py interface_sort_key()
    method for the interface types that can be assigned a data network, so that
    bridge indexes derived from it match the ones assigned by the platform.

    The platform sorts PCI interfaces last (is_pci_interface(), keyed on the
    ifclass pci-sriov/pci-passthrough, not the iftype).  That branch is not
    replicated here because this only sorts data class interfaces, and a data
    class interface is never pci-sriov/pci-passthrough, so is_pci_interface()
    is always false for them.  SR-IOV is an ifclass, not an iftype, so such
    interfaces still carry a normal iftype (ethernet/ae/vf); they get no
    br-phy bridge and are skipped by the caller.

    Unlike the platform version, which raises SysinvException('Invalid
    iftype') on an unknown interface type, this sorts it last instead: this
    code runs while generating Helm overrides and must never abort an
    application upload.

    Args:
        iface: The platform interface object.

    Returns:
        tuple: The sort key of the interface.
    """
    iftype = iface['iftype']
    if iftype == constants.INTERFACE_TYPE_VIRTUAL:
        return 0, iface['ifname']
    if iftype == constants.INTERFACE_TYPE_ETHERNET:
        return 1, iface['ifname']
    if iftype == constants.INTERFACE_TYPE_AE:
        return 2, iface['ifname']
    if iftype == constants.INTERFACE_TYPE_VLAN:
        return 3, iface['ifname']
    return 4, iface['ifname']


def get_host_bridge_map(interfaces):
    """
    Map data interface name to OVS bridge name for a single host.

    Only meaningful with OVS-DPDK, where the physical bridges are created by
    the platform and the application must not invent their names.

    Reproduces the platform's naming: sysinv/puppet/ovs.py _get_port_config()
    creates exactly one bridge per data class interface, named 'br-phy<index>'
    following platform_interface_sort_key() order, with datapath_type=netdev
    and the DPDK ports already attached.  The index does not depend on the data
    networks assigned to the interface.

    Interfaces of any other class are not included: the platform creates no
    br-phy bridge for them.  SR-IOV interfaces are handled separately by
    get_host_sriov_bridge_map(), because the OVS agent still needs a bridge to
    bind the DHCP/L3/metadata helper ports of an SR-IOV data network.

    Args:
        interfaces: The interfaces of a single host.

    Returns:
        dict: The bridge name of every data interface, indexed by interface
              name.
    """
    ifaces = [i for i in interfaces
              if i['ifclass'] == constants.INTERFACE_CLASS_DATA]
    return {iface['ifname']: app_constants.OVS_BRIDGE_NAME_DATA % index
            for index, iface in enumerate(
                sorted(ifaces, key=platform_interface_sort_key))}


def get_host_sriov_bridge_map(interfaces):
    """
    Map SR-IOV data interface name to OVS bridge name for a single host.

    Only meaningful with OVS-DPDK.  The platform creates br-phy bridges only
    for data class interfaces (sysinv/puppet/ovs.py _get_port_config()), never
    for SR-IOV interfaces.  However, the OVS agent still handles the
    DHCP/L3/metadata helper ports of an SR-IOV data network, so those networks
    must appear in bridge_mappings pointing at a bridge that exists.

    With OVS-kernel the agent creates every bridge it is told to create, so the
    legacy per-datanet numbering already provided one.  With OVS-DPDK the data
    (br-phy) bridges become platform-owned and are removed from auto_bridge_add;
    the SR-IOV bridges named here are still requested from the agent via
    auto_bridge_add so they exist for the mapping to reference.  A distinct
    br-sriov name space is used so these never collide with the platform's
    br-phy bridges.

    Args:
        interfaces: The interfaces of a single host.

    Returns:
        dict: The bridge name of every SR-IOV data interface, indexed by
              interface name.
    """
    ifaces = [i for i in interfaces
              if i['ifclass'] == constants.INTERFACE_CLASS_PCI_SRIOV]
    return {iface['ifname']: app_constants.OVS_BRIDGE_NAME_SRIOV % index
            for index, iface in enumerate(
                sorted(ifaces, key=platform_interface_sort_key))}


def get_labels_by_host(labels) -> dict:
    """
    Given a set of labels, build a dict in the format 'host_id':'label=value' for
    each label

    Args:
        labels (iterable): An iterable object containing a set os labels.

    Returns:
        dict: A dict in the format 'host_id':'label=value'
    """
    labels_by_host = dict()
    for label in labels:
        labels_by_host.setdefault(label.host_id, set()).add(
            label.label_key + "=" + label.label_value.lower())
    return labels_by_host


def get_system_vswitch_labels(db, label_combinations=None) -> tuple[set, set]:
    """
    Check for the vswitch labels in the system and returns them as a set.

    Args:
        db (dbapi instance): Instance of the API's database.
        label_combinations (list, optional): If given, use this list of label
         combinations to build the set of vswitch labels. If not given, it will
         use the VSWITCH_ALLOWED_COMBINATIONS constant instead.

    Returns:
        tuple: A tuple of 2 sets: (system_labels, conflicts). The first element
        contains the set of valid system labels found and the second one is the
        set of conflicting labels.
    """

    system_vswitch_labels = set()
    conflicts = set()

    valid_combinations = set()
    invalid_combinations = set()

    if not label_combinations:
        label_combinations = app_constants.VSWITCH_ALLOWED_COMBINATIONS
    allowed_labels = squash_collection_elements(label_combinations)

    hosts = db.ihost_get_list()
    labels = db.label_get_all()

    labels_by_host = get_labels_by_host(labels)
    enabled_hosts = get_openstack_enabled_compute_nodes(hosts, labels_by_host)

    if not enabled_hosts:
        # If no hosts were found, both sets must be empty
        return set(), set()

    # Here we loop through all enabled hosts, getting the vswitch labels combninations for
    #  each one. Then we group the combinations as tuples into 'valid' and 'invalid' sets.
    #  At the end we check if there are invalid combinations or there are more than one
    #  valid combination to add them to the 'conflicts' set.
    for host in enabled_hosts:
        # Get the labels that match the 'allowed_labels' set.
        host_vswitch_labels = allowed_labels.intersection(labels_by_host.get(host.id))
        if is_a_valid_vswitch_label_combination(host_vswitch_labels, label_combinations):
            # Add the valid combination on this host to the 'valid' set
            valid_combinations.add(tuple(host_vswitch_labels))
        else:
            # Invalid combination found on the host: add to the 'invalid' set
            if len(host_vswitch_labels) == 0:
                invalid_combinations.add((app_constants.VSWITCH_LABEL_NONE,))
            else:
                invalid_combinations.add(tuple(host_vswitch_labels))

    # Checking if different combinations were found on different hosts. If true, add
    #  to the invalid set.
    if len(valid_combinations) > 1:
        invalid_combinations.update(valid_combinations)
        valid_combinations = set()

    # Squashing the valid vswitch label combinations into a set of labels
    system_vswitch_labels = squash_collection_elements(valid_combinations)

    # Squashing the invalid vswitch label combinations into a set of labels
    conflicts = squash_collection_elements(invalid_combinations)

    return system_vswitch_labels, conflicts


def get_current_vswitch_label(label_combinations=None) -> set:
    """
    Returns the current vswitch label on the system.

    Args:
        label_combinations (list, optional): If given, use this list of label
         combinations to build the set of vswitch labels. If not given, it will
         use the VSWITCH_ALLOWED_COMBINATIONS constant instead.

    Returns:
        set: the current valid vswitch label combination of the system;
        returns empty if invalid/not found
    """

    if not label_combinations:
        label_combinations = app_constants.VSWITCH_ALLOWED_COMBINATIONS

    current_vswitch_labels = get_vswitch_label_from_override_file()
    if is_a_valid_vswitch_label_combination(current_vswitch_labels, label_combinations):
        LOG.debug("Vswitch label was found in override file.")
        return current_vswitch_labels

    LOG.debug("Vswitch label was not found in override file. Searching compute labels.")

    # If vswitch label not found in file or invalid, try to search in the nodes' labels
    db = dbapi.get_instance()
    if not db:
        LOG.error("Database API is not available.")
        return set()

    vswitch_labels, conflicts = get_system_vswitch_labels(db, label_combinations)

    current_vswitch_labels = set()
    if len(conflicts) == 0:
        if len(vswitch_labels) > 0:
            LOG.info(f"Vswitch labels found: {','.join(map(str, vswitch_labels))}.")
            current_vswitch_labels = vswitch_labels
        else:
            # On a DC System Controller (central cloud) there are no
            # openstack-enabled compute nodes by design, so skip the error.
            if not is_central_cloud():
                LOG.error("There are no openstack-enabled compute nodes.")
    else:
        if len(conflicts) == 1:
            if app_constants.VSWITCH_LABEL_NONE in conflicts:
                if len(vswitch_labels) == 0:
                    LOG.error("No vswitch labels found on any openstack host in the system.")
                else:
                    LOG.error("There are openstack hosts without vswitch labels.")
        else:
            if app_constants.VSWITCH_LABEL_NONE in conflicts:
                LOG.error("There are openstack hosts with divergent vswitch labels in the system"
                      " and/or there are openstack hosts without vswitch labels.")
            else:
                LOG.error("There are openstack hosts with divergent vswitch labels in the system.")

    return current_vswitch_labels


def get_vswitch_label_from_override_file() -> set:
    """
    Searches for the vswitch type label on the Neutron chart override file.

    Returns:
        set: Vswitch type labels if found; {VSWITCH_LABEL_NONE} if not found.
    """
    labels = _get_value_from_application(
        default_value=[app_constants.VSWITCH_LABEL_NONE],
        chart_name=app_constants.HELM_CHART_NEUTRON,
        override_name="vswitch_labels"
    )
    return set(labels)


def get_enabled_storage_backends_from_override(
    chart_name: str = app_constants.HELM_CHART_CINDER,
    override_name: str = app_constants.OVERRIDE_STORAGE_BACKENDS,
    default_storage_backends=None
) -> list:
    """
    Retrieves the available storage backends from Cinder's
    override file

    Args:
        chart_name (str): The Helm Chart name
        override_name (str): The name of the override field in values.yaml.
        default_storage_backends (list): Default backends list used when there
            is no user override.

    Returns:
        list: a list of enabled backends names (for instance,
        ["ceph", "netap_nfs"]), as defined in the overrides file
    """

    if default_storage_backends is None:
        default_storage_backends = app_constants.DEFAULT_STORAGE_BACKEND_SELECT

    storage_backends = _get_value_from_application(
        default_value=default_storage_backends,
        chart_name=chart_name,
        override_name=override_name
    )
    return [backend["name"] for backend in storage_backends if backend["enabled"]] if storage_backends else []


def get_backends_conf(
    chart_name: str = app_constants.HELM_CHART_CINDER,
) -> dict:
    """Retrieve backends_conf entries from user overrides, keyed by name.

    Each entry in storage_conf.backends_conf is a dict with at least a
    ``name`` field. Returns a dict keyed by that name.

    Args:
        chart_name: The Helm chart name to query user overrides for.

    Returns:
        dict: Mapping of backend name to its backends_conf entry.
              Empty dict when no user override is defined.

    Example:
        >>> get_backends_conf()
        {
            "dell-powerstore-iscsi": {
                "name": "dell-powerstore-iscsi",
                "protocol": "iscsi",
                "k8s_storage_class": "none",
                "volume_backend": { ... }
            }
        }
    """
    backends_conf_list = _get_value_from_application(
        default_value=[],
        chart_name=chart_name,
        override_name=app_constants.OVERRIDE_BACKENDS_CONF
    )
    if not backends_conf_list:
        return {}
    return {entry['name']: entry for entry in backends_conf_list if 'name' in entry}


def resolve_secret_ref(secret_ref: dict) -> dict:
    """Resolve an ESB secretRef into cinder.conf credential fields.

    Reads the Kubernetes Secret referenced by secret_ref and maps its keys
    into target cinder.conf field names. Namespace is optional and the default
    value is 'openstack'.

    Args:
        secret_ref: dict from 'backends_conf' entry. It
            has the shape::

                {
                    "name": "<k8s-secret-name>",
                    "namespace": "<namespace>",   # optional, default openstack
                    "keys": {
                        "<cinder_conf_field>": "<secret_data_key>",
                        ...
                    }
                }

    Returns:
        dict: Mapping of target cinder.conf field name to the decoded Secret
              value. Returns an empty dict when secret_ref is empty/absent
    """
    resolved = dict()

    if not secret_ref:
        return resolved

    secret_name = secret_ref.get('name')
    keys = secret_ref.get('keys') or {}

    if not secret_name or not keys:
        LOG.warning("resolve_secret_ref: secretRef is missing 'name' or "
                    "'keys'; skipping credential resolution.")
        return resolved

    namespace = secret_ref.get('namespace') or app_constants.HELM_NS_OPENSTACK
    if secret_ref.get('namespace'):
        LOG.info(f"resolve_secret_ref: using explicit namespace {namespace!r}")
    else:
        LOG.info(f"resolve_secret_ref: no namespace declared; defaulting to "
                 f"{namespace!r}")
    try:
        LOG.info(f"resolve_secret_ref: reading Secret {secret_name!r} from "
                 f"namespace {namespace!r} via KubeOperator")
        kube = kubernetes.KubeOperator()
        secret = kube.kube_get_secret(name=secret_name, namespace=namespace)
        data = getattr(secret, 'data', None) if secret else None
        if not data:
            LOG.error(f"resolve_secret_ref: Secret {secret_name!r} not found "
                      f"or has no data in namespace {namespace!r}.")
            return resolved

        for target_field, secret_key in keys.items():
            if secret_key not in data:
                LOG.warning(f"resolve_secret_ref: Secret key {secret_key!r} not "
                          f"found in Secret {secret_name!r} (namespace "
                          f"{namespace!r}). Skipping field {target_field!r}.")
                continue
            resolved[target_field] = base64.decode_as_text(data[secret_key])

    except Exception as e:
        LOG.error(f"resolve_secret_ref: error resolving secretRef "
                  f"{secret_name!r} in namespace {namespace!r}: {e}")

    return resolved


def get_storage_backends_priority_list(
    chart: str,
    override_name: str = app_constants.OVERRIDE_STORAGE_PRIORITY,
    default_priority_list=None
) -> list:
    """
    Retrieves the list of storage backends' priority from the given
    override file.

    Args:
        chart (str): Helm Chart name.
        override_name (str): Path for the chart override key.
        default_priority_list (list): Default priority list to use when no user
            override is defined.

    Returns:
        list: A list with the storage backends ordered by priority.
    """

    if default_priority_list is None:
        default_priority_list = app_constants.DEFAULT_VOLUME_PRIORITY_LIST

    return _get_value_from_application(
        default_value=default_priority_list,
        chart_name=chart,
        override_name=override_name
    )


def get_storage_backup_priority_list(chart: str = app_constants.HELM_CHART_CINDER) -> list:
    """
    Retrieves the list of backup storage backends' priority from
    the given override file.

        Args:
        chart: Helm Chart name (optional)

    Returns:
        list: a list with the backup's storage backends ordered by
        priority
    """
    return _get_value_from_application(
        default_value=app_constants.DEFAULT_BACKUP_PRIORITY_LIST,
        chart_name=chart,
        override_name=app_constants.OVERRIDE_BACKUP_PRIORITY
    )


def is_vswitch_combination_enabled(vswitch_combination, label_combinations=None) -> bool:
    """
    Check if the given vswitch label combination is enabled.

    Args:
        vswitch_combination (set): The vswitch label combination to be checked.
        label_combinations (list, optional): Collection of possible vswitch label combinations

    Returns:
        bool: True if vswitch label is found and enabled.
    """
    vswitch_labels = get_current_vswitch_label(label_combinations)
    return vswitch_labels == vswitch_combination


def is_openvswitch_enabled(label_combinations=None) -> bool:
    """
    Check if openvswitch is enabled.

    Returns:
        bool: True if openvswitch is enabled.
        label_combinations (list, optional): Collection of possible vswitch label combinations
    """
    return is_vswitch_combination_enabled({app_constants.OPENVSWITCH_LABEL}, label_combinations)


def is_openvswitch_dpdk_enabled(label_combinations=None) -> bool:
    """
    Check if openvswitch-dpdk is enabled.

    Returns:
        bool: True if openvswitch-dpdk is enabled.
        label_combinations (list, optional): Collection of possible vswitch label combinations
    """
    return is_vswitch_combination_enabled(
        {app_constants.OPENVSWITCH_LABEL, app_constants.DPDK_LABEL}, label_combinations
    )


def send_cmd_read_response(cmd: list[str], log: bool = True,
                           timeout: int = None) -> str:
    """
    Send command and reads its response as a string

    Args:
        cmd (list[str]): List containing each entry of the command
        log (bool): if True, print the logs (default)
        timeout (int): timeout in seconds for the command execution
                       (default: None, no timeout)

    Returns:
        str: Command response, if successful
    """
    process = subprocess.run(
        args=cmd,
        capture_output=True,
        text=True,
        shell=False,
        timeout=timeout
    )
    if log:
        if process.stdout.rstrip():
            LOG.info(f"Stdout: {process.stdout.rstrip()}")
        if process.stderr.rstrip():
            LOG.error(f"Stderr: {process.stderr.rstrip()}")
    process.check_returncode()

    return process.stdout.rstrip()


def update_helmrelease(release, patch):
    """
    Update the Helmrelease of a Helm chart.

    Args:
        release (str): The name of the Helmrelease to update.
        patch (dict): Patch to apply to the Helmrelease.
    """

    cmd = [
        "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
        "patch", "helmrelease", release,
        "-n", app_constants.HELM_NS_OPENSTACK,
        "--type", "merge",
        "-p", json.dumps(patch)
    ]

    try:
        send_cmd_read_response(cmd)

    except KubeApiException as e:
        LOG.error(f"Failed to update helmrelease: {release}, with error: {e}")
    except Exception as e:
        LOG.error(f"Unexpected error while updating helmrelease: {e}")


def list_not_ready_helmreleases(namespace=app_constants.HELM_NS_OPENSTACK):
    """List HelmReleases in a namespace whose Ready condition is not True.

    An aborted apply can leave a HelmRelease mid-install (that is, not yet
    ready): the install action can never finish, so helm never completes the
    uninstall and the fluxcd finalizer never clears. Those are the ones that
    wedge the kustomize delete. A release reporting Ready=True is healthy and
    is left out so the normal helm uninstall path handles it.

    Returns:
        list[dict]: for each not-Ready release, a dict with its ``name`` (the
            HelmRelease CR name) and ``release`` (spec.releaseName, the helm
            release to uninstall). ``release`` falls back to the CR name when
            spec.releaseName is unset.
    """
    kube = kubernetes.KubeOperator()
    try:
        releases = kube.list_namespaced_custom_resources(
            constants.FLUXCD_CRD_HELM_REL_GROUP,
            constants.FLUXCD_CRD_HELM_REL_VERSION,
            namespace,
            constants.FLUXCD_CRD_HELM_REL_PLURAL)
    except Exception as e:
        LOG.error(f"Unexpected error while listing helmreleases in "
                  f"{namespace}: {e}")
        return []

    not_ready = []
    for release in releases or []:
        name = release.get("metadata", {}).get("name")
        if not name:
            continue
        conditions = release.get("status", {}).get("conditions", [])
        ready = next((c.get("status") for c in conditions
                      if c.get("type") == "Ready"), None)
        if ready != "True":
            release_name = release.get("spec", {}).get("releaseName") or name
            not_ready.append({"name": name, "release": release_name})
    return not_ready


def get_helmrelease_info(name, namespace=app_constants.HELM_NS_OPENSTACK):
    """Get the current chart version and state of a single HelmRelease.

    Args:
        name (str): HelmRelease CR name.
        namespace (str): namespace of the HelmRelease.

    Returns:
        dict or None: ``None`` if the HelmRelease does not exist or could not
            be retrieved (the API error is logged). Otherwise a dict with:

            - ``name``: the HelmRelease CR name.
            - ``version``: the chart version the HelmRelease currently
              requests, spec.chart.spec.version. None if it is not set.
              Only the spec is considered: status.history can hold older
              or in-flight versions while the release is being updated.
            - ``state``: the status of the Ready condition ("True", "False"
              or "Unknown"), or None when the release has no Ready condition.
    """
    kube = kubernetes.KubeOperator()
    try:
        release = kube.get_custom_resource(
            constants.FLUXCD_CRD_HELM_REL_GROUP,
            constants.FLUXCD_CRD_HELM_REL_VERSION,
            namespace,
            constants.FLUXCD_CRD_HELM_REL_PLURAL,
            name)
    except Exception as e:
        LOG.error(f"Unexpected error while getting helmrelease "
                  f"{namespace}/{name}: {e}")
        return None

    if not release:
        return None

    version = ((release.get("spec") or {}).get("chart") or {}).get(
        "spec", {}).get("version")

    status = release.get("status") or {}
    state = next((c.get("status") for c in status.get("conditions") or []
                  if c.get("type") == "Ready"), None)

    return {"name": name, "version": version, "state": state}


def _clear_helmrelease_finalizer(kube, namespace, name):
    """Last-resort: blank the fluxcd finalizer on a HelmRelease CR.

    Only used when the graceful suspend + helm uninstall could not complete,
    so a genuinely wedged CR does not block the remove indefinitely.
    """
    try:
        kube.patch_custom_resource(
            constants.FLUXCD_CRD_HELM_REL_GROUP,
            constants.FLUXCD_CRD_HELM_REL_VERSION,
            namespace,
            constants.FLUXCD_CRD_HELM_REL_PLURAL,
            name,
            {"metadata": {"finalizers": []}})
        return True
    except Exception as e:
        LOG.error(f"Failed to clear finalizer on helmrelease "
                  f"{namespace}/{name}: {e}")
        return False


def _helmrelease_present(kube, namespace, name):
    """Return True if the HelmRelease CR still exists."""
    try:
        return bool(kube.get_custom_resource(
            constants.FLUXCD_CRD_HELM_REL_GROUP,
            constants.FLUXCD_CRD_HELM_REL_VERSION,
            namespace,
            constants.FLUXCD_CRD_HELM_REL_PLURAL,
            name))
    except Exception:
        # Can't tell; the kustomize delete that follows is the backstop.
        return False


def uninstall_stuck_helmreleases(namespace=app_constants.HELM_NS_OPENSTACK,
                                 finalize_timeout=30, interval=2):
    """Tear down the HelmReleases an aborted apply left not-Ready.

    Each one is suspended and helm uninstalled, then deleted and given
    finalize_timeout seconds for the controller to clear its finalizer. A
    release whose install was still running when the apply was aborted is
    not finalized until that install times out, so its finalizer is cleared
    once the wait expires; Helm has already removed the release by then.
    The finalizer is also cleared if the uninstall itself fails.

    Args:
        namespace (str): namespace of the HelmReleases.
        finalize_timeout (int): seconds to wait for the controller to
            finalize the deleted HelmReleases.
        interval (int): seconds between checks while waiting.

    Returns:
        int: number of HelmReleases successfully uninstalled.
    """
    not_ready = list_not_ready_helmreleases(namespace)
    kube = kubernetes.KubeOperator()
    uninstalled = []
    for entry in not_ready:
        name = entry["name"]
        release = entry["release"]
        LOG.info(f"Uninstalling stuck helmrelease {namespace}/{name} "
                 f"(release {release}) so the application remove is not "
                 f"blocked on it.")

        # Stop the controller from reconciling/recreating during teardown.
        try:
            kube.patch_custom_resource(
                constants.FLUXCD_CRD_HELM_REL_GROUP,
                constants.FLUXCD_CRD_HELM_REL_VERSION,
                namespace,
                constants.FLUXCD_CRD_HELM_REL_PLURAL,
                name,
                {"spec": {"suspend": True}})
        except Exception as e:
            LOG.warning(f"Could not suspend helmrelease {namespace}/{name} "
                        f"before uninstall: {e}")

        # delete_helm_release has its own timeout, so a helm that cannot
        # finish fails fast rather than wedging the remove.
        try:
            helm_utils.delete_helm_release(release, namespace=namespace)
        except Exception as e:
            LOG.warning(f"helm uninstall of {namespace}/{release} did not "
                        f"complete ({e}); clearing the fluxcd finalizer as a "
                        f"last resort so the remove is not blocked.")
            _clear_helmrelease_finalizer(kube, namespace, name)
            continue
        uninstalled.append(name)

    # Delete them here rather than leaving it to the kustomize delete, so a
    # HelmRelease the controller won't finalize is caught now instead of
    # blocking the remove until the 180s delete timeout.
    for name in uninstalled:
        try:
            kube.delete_custom_resource(
                constants.FLUXCD_CRD_HELM_REL_GROUP,
                constants.FLUXCD_CRD_HELM_REL_VERSION,
                namespace,
                constants.FLUXCD_CRD_HELM_REL_PLURAL,
                name)
        except Exception as e:
            LOG.warning(f"Could not delete helmrelease {namespace}/{name}: "
                        f"{e}")

    pending = list(uninstalled)
    deadline = time.time() + finalize_timeout
    while pending:
        pending = [n for n in pending
                   if _helmrelease_present(kube, namespace, n)]
        if not pending or time.time() >= deadline:
            break
        time.sleep(interval)

    for name in pending:
        LOG.info(f"helmrelease {namespace}/{name} was not finalized within "
                 f"{finalize_timeout}s; its release is already uninstalled, "
                 f"so clearing the fluxcd finalizer to let the remove "
                 f"complete.")
        _clear_helmrelease_finalizer(kube, namespace, name)
    return len(uninstalled)


def list_terminating_pvcs(namespace=app_constants.HELM_NS_OPENSTACK):
    """List PVCs in a namespace that are stuck with a deletionTimestamp set.

    Returns:
        list[str]: names of PVCs that have been marked for deletion.
    """
    kube = kubernetes.KubeOperator()
    try:
        core = kube._get_kubernetesclient_core()
        pvcs = core.list_namespaced_persistent_volume_claim(namespace)
    except Exception as e:
        LOG.error(f"Unexpected error while listing PVCs in {namespace}: {e}")
        return []
    return [pvc.metadata.name for pvc in pvcs.items
            if pvc.metadata.deletion_timestamp is not None]


def strip_stuck_pvc_finalizers(namespace=app_constants.HELM_NS_OPENSTACK,
                               retries=10, interval=3):
    """Clear finalizers on PVCs stuck terminating so the namespace can go.

    After the PVCs are deleted, poll briefly to give them a chance to be
    reclaimed on their own; any still terminating after the wait have their
    finalizers cleared so they are not orphaned when the namespace is removed.

    Args:
        namespace (str): namespace to scan for stuck PVCs.
        retries (int): number of poll iterations.
        interval (int): seconds to wait between iterations.
    """
    kube = kubernetes.KubeOperator()
    for _ in range(retries):
        stuck = list_terminating_pvcs(namespace)
        if not stuck:
            return
        # Give the normal delete a chance before forcing the finalizers off.
        time.sleep(interval)
        for pvc in list_terminating_pvcs(namespace):
            LOG.info(f"Clearing finalizer on PVC {namespace}/{pvc} stuck "
                     f"terminating so the namespace can be removed.")
            try:
                core = kube._get_kubernetesclient_core()
                core.patch_namespaced_persistent_volume_claim(
                    pvc, namespace, {"metadata": {"finalizers": []}})
            except Exception as e:
                LOG.error(f"Failed to clear finalizer on PVC "
                          f"{namespace}/{pvc}: {e}")


def force_finalize_namespace(namespace=app_constants.HELM_NS_OPENSTACK):
    """Force a namespace stuck in Terminating to finalize.

    Clears the namespace's spec.finalizers through the finalize subresource.
    Used as a fallback when the normal namespace delete times out.

    Returns:
        bool: True if the namespace was finalized or is already gone,
              False if the finalize could not be completed.
    """
    kube = kubernetes.KubeOperator()
    try:
        core = kube._get_kubernetesclient_core()
        ns = core.read_namespace(namespace)
    except KubeApiException as e:
        if e.status == HTTPStatus.NOT_FOUND:
            # Namespace already gone, nothing to do.
            return True
        LOG.error(f"Failed to read namespace {namespace}: {e}")
        return False
    except Exception as e:
        LOG.error(f"Failed to read namespace {namespace}: {e}")
        return False

    if ns.spec is not None and ns.spec.finalizers:
        ns.spec.finalizers = []
        try:
            core.replace_namespace_finalize(namespace, ns)
            LOG.info(f"Force-finalized namespace {namespace}.")
        except KubeApiException as e:
            if e.status != HTTPStatus.NOT_FOUND:
                LOG.error(f"Failed to force-finalize namespace "
                          f"{namespace}: {e}")
                return False
        except Exception as e:
            LOG.error(f"Failed to force-finalize namespace {namespace}: {e}")
            return False

    # Clearing spec.finalizers only unblocks a namespace held by its own
    # finalizers. A namespace can stay in Terminating for other reasons (a
    # resource inside it holding a finalizer, an unavailable APIService), so
    # confirm it is actually gone rather than assuming success.
    try:
        still_present = kube.kube_get_namespace(namespace)
    except Exception as e:
        LOG.error(f"Failed to confirm namespace {namespace} removal: {e}")
        return False
    if still_present:
        LOG.warning(f"Namespace {namespace} is still present after "
                    f"force-finalize; it is held by something other than "
                    f"its own finalizers.")
        return False
    return True


def get_app_version_list(base_dir: str, app_name: str) -> list:
    """
    Retrieve a list of versions for a given application from YAML files.

    Args:
        base_dir (str): The base directory where application data is stored.
        app_name (str): The name of the application.

    Returns:
        list: A list of versions for the specified application.
    """
    return os.listdir(os.path.join(base_dir, app_name))


def get_image_list(image_dir: str) -> list:
    """
    Retrieve a list of images for a given application from YAML files.

    Args:
        image_dir (str): The base directory where application data is stored.

    Returns:
        list: A list of images for the specified application.
    """
    with open(image_dir, 'r', encoding='utf-8') as f:
        return yaml.safe_load(f)["download_images"]


def get_residual_images(image_file_dir: str, app_version: str, app_version_list: list) -> list:
    """
    Retrieve a list of residual images for a given application.

    Args:
        image_file_dir (str): The directory containing the image files.
        app_version (str): The specific version of the application.
        app_version_list (list): A list of all available application versions.

    Returns:
        list: A list of residual images that are present in older versions
              but not in the current version.
    """

    new_images_list = get_image_list(image_file_dir)
    app_version_list.remove(app_version)

    old_images_list = []
    last_version = app_version
    for version in app_version_list:
        file_name = image_file_dir.replace(last_version, version)
        old_images_list.extend(get_image_list(file_name))
        last_version = version

    return list(set(old_images_list) - set(new_images_list))


def delete_residual_images(image_list: list):
    """Remove a list of images from the system registry.
    Args:
        image (list): A list of image names to be removed.
    """

    image_json = list_crictl_images()

    for image in image_list:
        image_id = get_image_id(image, image_json)
        if not image_id:
            LOG.error(f"Image {image} not found in the system registry.")
            continue
        LOG.info(f"Removing residual image: {image}")
        cmd = [
            "crictl", "rmi", image_id
        ]
        try:
            process = subprocess.run(
                    args=["bash", "-c", f"source /etc/platform/openrc && {' '.join(cmd)}"],
                    capture_output=True,
                    text=True,
                    shell=False)

            LOG.info(f"Stdout: {process.stdout}")
            LOG.info(f"Stderr: {process.stderr}")
            process.check_returncode()
        except Exception as e:
            LOG.error(f"Unexpected error while removing image {image}: {e}")


def list_crictl_images() -> json:
    """List all images in the system registry.
    Returns: A dict of images in the system registry.
    """
    cmd = [
        "crictl", "images", "--output", "json"
    ]
    try:
        process = subprocess.run(
                args=["bash", "-c", f"source /etc/platform/openrc && {' '.join(cmd)}"],
                capture_output=True,
                text=True,
                shell=False)

        LOG.info(f"Stderr: {process.stderr}")
        process.check_returncode()
        return json.loads(process.stdout)
    except Exception as e:
        LOG.error(f"Unexpected error while listing images: {e}")
        return None


def get_image_id(image_name: str, image_json: json) -> str:
    """Get the image ID from the system registry.
    Args:
        image_name (str): The name of the image.
        image_json (json): The dict of images in the system registry.
    Returns:
        str: The image ID.
    """
    for image in image_json["images"]:
        if image_name in image["repoTags"]:
            return image["id"]
    return None


def get_number_of_controllers() -> int:
    """Get the number of controllers in the system

    Returns:
        int: Number of controllers
    """

    number_of_controllers = 0

    try:
        cmd = [
            "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
            "get", "hosts", "-o", "NAME", "--all-namespaces"
        ]
        controllers_str = send_cmd_read_response(cmd)
        number_of_controllers = controllers_str.count('controller')
    except Exception as e:
        LOG.error(f"Unexpected error while getting number of controllers: {e}")

    return number_of_controllers


def get_pvc_provisioner(pvc_name: str) -> str:
    """Return the CSI provisioner (driver) backing a PVC.

    Resolves the PVC's StorageClass and then that StorageClass's
    ``provisioner`` field. This is the CSI driver name that a
    VolumeSnapshotClass must reference (via its ``driver`` field) in order to
    be able to snapshot the PVC. Deriving the driver from the PVC keeps the
    snapshot logic backend-agnostic instead of assuming a fixed backend.

    Args:
        pvc_name (str): Name of the PVC to inspect.

    Returns:
        str: The provisioner/driver string (e.g. ``"csi.trident.netapp.io"``
             or ``"rbd.csi.ceph.com"``), or an empty string if it cannot be
             determined.
    """
    storageclass_name = get_pvc_storageclass(pvc_name)
    if not storageclass_name:
        return ""

    cmd = [
        "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
        "get", "storageclass", storageclass_name,
        "-o", "jsonpath={.provisioner}",
    ]
    try:
        provisioner = send_cmd_read_response(cmd)
        if not provisioner:
            LOG.warning(f"Unable to determine provisioner for storageclass "
                        f"'{storageclass_name}' (PVC '{pvc_name}')")
        return provisioner.strip() if provisioner else ""
    except Exception as e:
        LOG.error("Unexpected error while fetching provisioner for storageclass"
                  f" '{storageclass_name}' (PVC '{pvc_name}'): {e}")
        return ""


def get_snapshot_class_for_provisioner(provisioner: str) -> str:
    """Return the name of an existing VolumeSnapshotClass for a CSI driver.

    Looks up the VolumeSnapshotClasses already present on the system and
    returns the first one whose ``driver`` matches ``provisioner``. The class
    must already exist; this function never creates one. Matching is done by
    driver (not by name), so it works for any storage backend whose
    VolumeSnapshotClass has been configured on the system (e.g. the Trident
    class on NetApp), without assuming a fixed snapshot-class name.

    Args:
        provisioner (str): CSI driver name to match against each
            VolumeSnapshotClass ``driver`` field, e.g.
            ``"csi.trident.netapp.io"``.

    Returns:
        str: The name of a matching VolumeSnapshotClass, or an empty string if
             none exists (or the provisioner is empty).
    """
    if not provisioner:
        return ""

    jsonpath = (
        f"{{range .items[?(@.driver==\"{provisioner}\")]}}"
        r"{.metadata.name}"
        "{\"\\n\"}"
        r"{end}"
    )
    cmd = [
        "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
        "get", "volumesnapshotclasses.snapshot.storage.k8s.io",
        "-o", f"jsonpath={jsonpath}",
    ]
    try:
        output = send_cmd_read_response(cmd, log=False)
        names = output.split() if output else []
        if not names:
            LOG.warning("Unable to find a VolumeSnapshotClass for provisioner"
                        f" '{provisioner}'")
        return names[0] if names else ""
    except Exception as e:
        LOG.error("Unexpected error while fetching volumesnapshotclasses for"
                  f" provisioner '{provisioner}': {e}")
        return ""


def get_num_provisioned_controllers() -> int:
    """Return the number of provisioned, enabled controllers.

    Counts controllers that are unlocked, enabled, available or degraded and
    have their VIM services enabled. These criteria mirror
    sysinv/helm/base.py:_num_provisioned_controllers; keep them in sync if
    that set changes.

    Returns:
        int: Number of provisioned controllers (0 if none match or the count
             cannot be determined). Callers that need a non-zero floor should
             apply it themselves.
    """
    number_of_controllers = 0

    try:
        db = dbapi.get_instance()
        if db is None:
            LOG.error("Could not get dbapi instance while getting number of "
                      "provisioned controllers")
            return number_of_controllers
        number_of_controllers = int(db.count_hosts_matching_criteria(
            personality=constants.CONTROLLER,
            administrative=constants.ADMIN_UNLOCKED,
            operational=constants.OPERATIONAL_ENABLED,
            availability=[constants.AVAILABILITY_AVAILABLE,
                          constants.AVAILABILITY_DEGRADED],
            vim_progress_status=constants.VIM_SERVICES_ENABLED))
    except Exception as e:
        LOG.error("Unexpected error while getting number of provisioned "
                  f"controllers: {e}")

    return number_of_controllers


def check_and_create_rook_ceph_snapshot_class(snapshot_class: str, path: str):
    """
    Check if a SnapshotClass exists for Rook Ceph PVCs. If not, create the class.

    Params:
        snapshot_class (str): Name of the Rook Ceph snapshot class
        path (str): Path to temporary files
    """

    try:
        cmd = [
            "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
            "-n", app_constants.HELM_NS_OPENSTACK,
            "get", "volumesnapshotclasses.snapshot.storage.k8s.io",
            snapshot_class
        ]
        send_cmd_read_response(cmd)

    except Exception:
        # Create class
        LOG.info(f"Trying to create snapshot class {snapshot_class}")

        try:
            # Host-based Ceph support has been removed; the only
            # supported Ceph backend is Rook Ceph.
            secret_name = app_constants.CEPH_ROOK_RBD_SECRET_NAME
            secret_ns = app_constants.HELM_NS_ROOK_CEPH
            driver = app_constants.CEPH_ROOK_RBD_DRIVER
            cluster_id = app_constants.HELM_APP_ROOK_CEPH
            snapclass_dict = {
                "apiVersion": 'snapshot.storage.k8s.io/v1',
                "kind": "VolumeSnapshotClass",
                "deletionPolicy": "Delete",
                "driver": driver,
                "metadata": {
                    "name": snapshot_class,
                },
                "parameters": {
                    "clusterID": cluster_id,
                    "csi.storage.k8s.io/snapshotter-secret-name": secret_name,
                    "csi.storage.k8s.io/snapshotter-secret-namespace": secret_ns,
                    "snapshotNamePrefix": app_constants.CEPH_RBD_SNAPSHOT_PREFIX,
                },
            }

            # Dumping config to json file
            filename = f"{path}/{snapshot_class}-class.json"
            with open(filename, "w") as fp:
                json.dump(snapclass_dict, fp)

            cmd = [
                "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
                "create", "-f", filename
            ]
            send_cmd_read_response(cmd)

            os.remove(filename)

            LOG.info(f"Created new snapshot class '{snapshot_class}'")

        except Exception as e:
            LOG.error("Unexpected error while checking/creating snapshot"
                      f"class {snapshot_class}: {e}")


def create_pvc_snapshot(snapshot_name: str, pvc_name: str, snapshot_class: str,
                        path: str = "/tmp", annotations: dict = None) -> bool:
    """
    Create a PVC snapshot

    Params:
        snapshot_name (str): Name of the snapshot
        pvc_name (str): PVC whose snapshot will be taken
        snapshot_class (str): Name of the snapshot class to be used
        path (str): Path to temporary files
        annotations (dict): Optional annotations for the VolumeSnapshot

    Returns:
        bool: True if the snapshot was created, False otherwise (the error
              is logged).
    """

    try:
        # Check if snapshot class exists. If not, create it
        LOG.info(f"Checking if snapshot class {snapshot_class} already exists.")
        check_and_create_rook_ceph_snapshot_class(snapshot_class, path)

        # Snapshot config
        snapshot_dict = {
            "apiVersion": "snapshot.storage.k8s.io/v1",
            "kind": "VolumeSnapshot",
            "metadata": {
                "name": snapshot_name,
                "namespace": app_constants.HELM_NS_OPENSTACK,
            },
            "spec": {
                "volumeSnapshotClassName": snapshot_class,
                "source": {
                    "persistentVolumeClaimName": pvc_name,
                },
            },
        }
        if annotations:
            snapshot_dict["metadata"]["annotations"] = dict(annotations)

        # Dumping config to json file
        filename = f"{path}/{pvc_name}-snapshot.json"
        with open(filename, "w") as fp:
            json.dump(snapshot_dict, fp)

        # Creating snapshot
        LOG.info(f"Creating new PVC snapshot '{snapshot_name}'")
        cmd = [
            "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
            "create", "-f", filename
        ]
        send_cmd_read_response(cmd)

        os.remove(filename)

    except Exception as e:
        LOG.error(f"Unexpected error while creating PVC snapshot: {e}")
        return False

    return True


def wait_for_snapshot_ready(snapshot_name: str, timeout: int) -> bool:
    """
    Wait until a PVC snapshot reports readyToUse

    Params:
        snapshot_name (str): Name of the snapshot
        timeout (int): Seconds to wait

    Returns:
        bool: True if the snapshot is ready, False on timeout or error (the
              error is logged).
    """
    cmd = [
        "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
        "-n", app_constants.HELM_NS_OPENSTACK,
        "wait", "--for=jsonpath={.status.readyToUse}=true",
        f"volumesnapshots.snapshot.storage.k8s.io/{snapshot_name}",
        f"--timeout={timeout}s"
    ]
    try:
        # kubectl stops waiting after `timeout`; the process is killed only
        # if it is still running after the extra margin (kubectl hung).
        send_cmd_read_response(
            cmd,
            timeout=timeout + app_constants.KUBECTL_WAIT_TIMEOUT_MARGIN)
    except Exception as e:
        LOG.error(f"PVC snapshot '{snapshot_name}' is not ready to use "
                  f"after {timeout}s: {e}")
        return False
    return True


def restore_pvc_snapshot(snapshot_name: str,
                         pvc_name: str,
                         statefulset_name: str,
                         path: str = "/tmp", *,
                         update_app_id) -> "app_constants.RestoreResult":
    """
    Restore a PVC snapshot, if possible

    Scales the StatefulSet down to 0 and restores the PVC from its snapshot.
    Scaling the StatefulSet back up is intentionally left to the caller so it
    can be done once, after all PVCs have been restored, using the desired
    replica count (see scale_statefulset).

    Only a snapshot taken by the update being recovered is restored: its
    update-app-id annotation must match update_app_id. A snapshot left by an
    earlier update, or taken by code that did not annotate it, would roll
    MariaDB back to older data, so it is treated as not found.

    Params:
        snapshot_name (str): Name of the snapshot
        pvc_name (str): PVC whose snapshot was taken of
        statefulset_name (str): Name of the statefulset using the PVC
        path (str): Path to temporary files
        update_app_id: sysinv app id of the update being recovered

    Returns:
        RestoreResult: NOT_FOUND if no snapshot of this update existed
            (StatefulSet left untouched); RESTORED if the PVC was restored; or
            FAILED_AFTER_SCALEDOWN if a snapshot existed and the StatefulSet
            was scaled to 0 but the restore then failed. The caller scales the
            StatefulSet back up for RESTORED and FAILED_AFTER_SCALEDOWN (both
            leave it at 0), and only skips the scale-up for NOT_FOUND.
    """
    # First, check whether the snapshot exists and belongs to this update.
    # This is done before touching the StatefulSet so that a recover with no
    # snapshots taken is a true no-op: NOT_FOUND means the StatefulSet was
    # never scaled down.
    try:
        cmd = [
            "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
            "-n", app_constants.HELM_NS_OPENSTACK,
            "get", "volumesnapshots.snapshot.storage.k8s.io", snapshot_name,
            "-o", "json"
        ]
        snapshot = json.loads(send_cmd_read_response(cmd, log=False))
    except Exception as e:
        LOG.warning(f"No snapshot '{snapshot_name}' to restore ({e}); leaving "
                    f"StatefulSet '{statefulset_name}' untouched")
        return app_constants.RestoreResult.NOT_FOUND

    metadata = snapshot.get("metadata") or {}
    annotations = metadata.get("annotations") or {}
    taken_by = annotations.get(
        app_constants.MARIADB_SNAPSHOT_UPDATE_APP_ID_ANNOTATION)
    if taken_by != str(update_app_id):
        taken_version = annotations.get(
            app_constants.MARIADB_SNAPSHOT_UPDATE_APP_VERSION_ANNOTATION)
        LOG.warning(
            f"Snapshot '{snapshot_name}' was not taken by the update being "
            f"recovered (app id {taken_by or 'not set'}, version "
            f"{taken_version or 'not set'}, created "
            f"{metadata.get('creationTimestamp')}; expected app id "
            f"{update_app_id}); not restoring it and leaving StatefulSet "
            f"'{statefulset_name}' untouched")
        return app_constants.RestoreResult.NOT_FOUND

    # The snapshot exists; from here on the StatefulSet is scaled to 0, so any
    # failure must still return FAILED_AFTER_SCALEDOWN (not NOT_FOUND) so the
    # caller scales it back up and MariaDB is not stranded at zero replicas.
    try:
        # Set sts replicas to zero
        cmd = [
            "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
            "-n", app_constants.HELM_NS_OPENSTACK,
            "scale", "sts", statefulset_name, "--replicas=0"
        ]
        send_cmd_read_response(cmd)

        # Get PVC capacity and storage class name
        cmd = [
            "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
            "-n", app_constants.HELM_NS_OPENSTACK,
            "get", "pvc", pvc_name,
            "-o=custom-columns=C1:.spec.resources.requests.storage,C2:.spec.storageClassName",
            "--no-headers"
        ]
        output = send_cmd_read_response(cmd)
        capacity, storageclass_name = " ".join(output.split()).split(" ")

        # Delete old PVC
        cmd = [
            "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
            "-n", app_constants.HELM_NS_OPENSTACK,
            "delete", "pvc", pvc_name
        ]
        send_cmd_read_response(cmd)

        # Apply snapshot
        pvc_snapshot_dict = {
            "apiVersion": "v1",
            "kind": "PersistentVolumeClaim",
            "metadata": {
                "name": pvc_name,
                "namespace": app_constants.HELM_NS_OPENSTACK,
            },
            "spec": {
                "storageClassName": storageclass_name,
                "dataSource": {
                    "name": snapshot_name,
                    "kind": "VolumeSnapshot",
                    "apiGroup": "snapshot.storage.k8s.io",
                },
                "accessModes": [
                    "ReadWriteOnce"
                ],
                "resources": {
                    "requests": {
                        "storage": capacity
                    },
                },
            },
        }

        filename = f"{path}/{pvc_name}-snapshot-to-apply.json"
        with open(filename, "w") as fp:
            json.dump(pvc_snapshot_dict, fp)

        LOG.info(f"Restoring PVC snapshot '{snapshot_name}'")
        cmd = [
            "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
            "create", "-f", filename
        ]
        send_cmd_read_response(cmd)

        os.remove(filename)

        return app_constants.RestoreResult.RESTORED

    except Exception as e:
        LOG.error(f"Restore of PVC snapshot '{snapshot_name}' failed after "
                  f"the StatefulSet was scaled down: {e}")
        return app_constants.RestoreResult.FAILED_AFTER_SCALEDOWN


def scale_statefulset(statefulset_name: str, replicas: int):
    """Scale a StatefulSet to the given number of replicas.

    Params:
        statefulset_name (str): Name of the statefulset
        replicas (int): Desired number of replicas
    """
    try:
        cmd = [
            "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
            "-n", app_constants.HELM_NS_OPENSTACK,
            "scale", "sts", statefulset_name, f"--replicas={replicas}"
        ]
        send_cmd_read_response(cmd)
    except Exception as e:
        LOG.error(f"Unexpected error while scaling statefulset "
                  f"{statefulset_name} to {replicas} replicas: {e}")


def delete_snapshot(
        snapshot_name: str, *, ignore_not_found=False,
        timeout: int = app_constants.MARIADB_SNAPSHOT_READY_TIMEOUT) -> bool:
    """
    Delete a PVC snapshot

    kubectl waits until the snapshot object is gone, so a snapshot with the
    same name can be created right after. The wait is limited to `timeout`
    seconds: without --timeout, kubectl would wait up to 168h for a snapshot
    whose finalizer is never removed (e.g. snapshot-controller down).

    Params:
        snapshot_name (str): Name of the snapshot to be removed
        ignore_not_found (bool): Whether to ignore not found. Default: False.
        timeout (int): Seconds to wait for the snapshot to be gone (> 0).

    Returns:
        bool: True if the snapshot was deleted (or was not found, with
              ignore_not_found), False otherwise (the error is logged).
    """
    cmd = [
        "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
        "-n", app_constants.HELM_NS_OPENSTACK,
        "delete",
    ]

    if ignore_not_found:
        cmd.append("--ignore-not-found")

    cmd.extend([f"--timeout={timeout}s",
                "volumesnapshots.snapshot.storage.k8s.io", snapshot_name])

    try:
        # kubectl stops waiting after `timeout`; the process is killed only
        # if it is still running after the extra margin (kubectl hung).
        send_cmd_read_response(
            cmd,
            timeout=timeout + app_constants.KUBECTL_WAIT_TIMEOUT_MARGIN)
    except Exception as e:
        LOG.error(f"Could not delete PVC snapshot '{snapshot_name}' "
                  f"within {timeout}s: {e}")
        return False
    return True


def delete_kubernetes_resource(resource_type, resource_name):
    """
    Delete a Kubernetes resource.

    Args:
        resource_type (str): The type of the Kubernetes resource.
        resource_name (str): The name of the Kubernetes resource.
    """
    try:
        cmd = [
            "kubectl", "--kubeconfig", kubernetes.KUBERNETES_ADMIN_CONF,
            "delete", resource_type, resource_name,
            "-n", app_constants.HELM_NS_OPENSTACK
        ]
        send_cmd_read_response(cmd)
    except KubeApiException as e:
        LOG.error(f"Failed to delete {resource_type}: {resource_name}, with error: {e}")
    except Exception as e:
        LOG.error(f"Unexpected error while deleting {resource_type}: {e}")


def get_mariadb_chart_version(app_name, app_version):
    """Get the MariaDB Helm chart version for a given application version.

    Reads the MariaDB HelmRelease manifest synced on the system for the
    specified application version and returns 'spec.chart.spec.version'.

    Note:
        Parses the manifest file directly rather than reusing
        AppOperator._get_list_of_charts(), which is bound to a single
        application version (app.sync_fluxcd_manifest) and is expensive
        (it runs 'kubectl kustomize'). Recovery needs to inspect two
        versions, so a lightweight direct read is preferred.

    Args:
        app_name (str): The application name (e.g. 'wr-openstack').
        app_version (str): The application version whose manifests will
            be inspected.

    Returns:
        str or None: The MariaDB chart version, or None if it could not
            be determined (e.g. manifest missing or malformed).
    """
    manifests_fqpn = cutils.generate_synced_fluxcd_manifests_fqpn(
        app_name, app_version)
    helmrelease_path = os.path.join(
        manifests_fqpn,
        app_constants.FLUXCD_HELMRELEASE_MARIADB,
        "helmrelease.yaml"
    )

    try:
        with open(helmrelease_path, "r", encoding="utf-8") as f:
            helmrelease = yaml.safe_load(f)
        return helmrelease["spec"]["chart"]["spec"]["version"]
    except (FileNotFoundError, KeyError, TypeError, yaml.YAMLError) as e:
        LOG.warning(
            f"Could not determine MariaDB chart version for {app_name} "
            f"{app_version} from '{helmrelease_path}': {e}"
        )
        return None


def get_helmrelease_chart_name(app_name, app_version, release_dir):
    """Get the chart name a HelmRelease uses in a given application version.

    Reads the HelmRelease manifest synced on the system for the specified
    application version and returns 'spec.chart.spec.chart'.

    Args:
        app_name (str): The application name.
        app_version (str): The application version whose manifests will
            be inspected.
        release_dir (str): The manifest directory of the HelmRelease
            (e.g. 'cinder').

    Returns:
        str or None: The chart name, or None if it could not be determined
            (e.g. manifest missing or malformed).
    """
    manifests_fqpn = cutils.generate_synced_fluxcd_manifests_fqpn(
        app_name, app_version)
    helmrelease_path = os.path.join(
        manifests_fqpn, release_dir, "helmrelease.yaml")

    try:
        with open(helmrelease_path, "r", encoding="utf-8") as f:
            helmrelease = yaml.safe_load(f)
        return helmrelease["spec"]["chart"]["spec"]["chart"]
    except (FileNotFoundError, KeyError, TypeError, yaml.YAMLError) as e:
        LOG.warning(
            f"Could not determine the chart name of {release_dir} for "
            f"{app_name} {app_version} from '{helmrelease_path}': {e}"
        )
        return None


def delete_helmrelease_for_chart_rename(
        release, desired_chart, namespace=app_constants.HELM_NS_OPENSTACK,
        timeout=120, interval=2):
    """Delete a suspended HelmRelease whose chart name is about to change.

    When the chart name of a HelmRelease changes, Flux uninstalls the
    existing Helm release before installing the new one. The uninstall
    runs the pre-delete hooks of the chart and recreates every resource.
    Flux skips the uninstall when the HelmRelease is suspended at the
    time it is deleted, and a new HelmRelease with an empty history over
    an existing Helm release is adopted through an upgrade instead.

    The HelmRelease is acted on only when it exists and its live chart
    name differs from ``desired_chart``. Kubernetes API errors are logged
    and reported through the return value, not raised. The caller must
    treat None as a failure: going on to the apply with the HelmRelease
    still present would trigger the uninstall this function avoids.

    Args:
        release (str): The HelmRelease name.
        desired_chart (str): The chart name of the new application version.
        namespace (str): The HelmRelease namespace.
        timeout (int): Seconds to wait for the object to be gone.
        interval (int): Seconds between checks.

    Returns:
        bool or None: True if the HelmRelease was deleted, False if there
            was nothing to do, None if it failed. A failure is logged and
            nothing is deleted when the suspend cannot be verified or the
            finalizer cannot be cleared before the delete.
    """
    kube = kubernetes.KubeOperator()
    crd = (constants.FLUXCD_CRD_HELM_REL_GROUP,
           constants.FLUXCD_CRD_HELM_REL_VERSION,
           namespace,
           constants.FLUXCD_CRD_HELM_REL_PLURAL)

    try:
        # Returns None when the object does not exist and raises on any
        # other error.
        obj = kube.get_custom_resource(*crd, release)
    except Exception as e:
        LOG.error(f"Failed to read HelmRelease {namespace}/{release}: {e}")
        return None
    if not obj:
        LOG.info(f"HelmRelease {namespace}/{release} not found, "
                 f"nothing to do")
        return False

    live_chart = obj["spec"]["chart"]["spec"]["chart"]
    if live_chart == desired_chart:
        LOG.info(f"HelmRelease {namespace}/{release} already uses chart "
                 f"{desired_chart}, nothing to do")
        return False

    was_suspended = bool(obj["spec"].get("suspend"))
    LOG.info(f"HelmRelease {namespace}/{release} chart changes from "
             f"{live_chart} to {desired_chart}: deleting it while "
             f"suspended so the Helm release is kept "
             f"(already suspended: {was_suspended})")

    try:
        kube.patch_custom_resource(*crd, release, {"spec": {"suspend": True}})
        current = kube.get_custom_resource(*crd, release)
    except Exception as e:
        LOG.error(f"Failed to suspend HelmRelease {namespace}/{release}: "
                  f"{e}")
        return None
    if current and not current["spec"].get("suspend"):
        LOG.error(f"HelmRelease {namespace}/{release} is not suspended, "
                  f"refusing to delete it")
        return None

    if not was_suspended:
        # The controller may still hold the object as not suspended, and
        # would then uninstall on delete. Without the finalizer it cannot.
        if not _clear_helmrelease_finalizer(kube, namespace, release):
            LOG.error(f"Could not clear the finalizer of HelmRelease "
                      f"{namespace}/{release}, refusing to delete it")
            return None

    try:
        kube.delete_custom_resource(*crd, release)
    except Exception as e:
        LOG.error(f"Failed to delete HelmRelease {namespace}/{release}: "
                  f"{e}")
        return None

    deadline = time.time() + timeout
    while True:
        try:
            present = kube.get_custom_resource(*crd, release)
        except Exception as e:
            LOG.error(f"Failed to check whether HelmRelease "
                      f"{namespace}/{release} is gone: {e}")
            return None
        if not present:
            break
        if time.time() > deadline:
            LOG.warning(f"HelmRelease {namespace}/{release} still present "
                        f"after {timeout}s, clearing its finalizer")
            if not _clear_helmrelease_finalizer(kube, namespace, release):
                LOG.error(f"Could not clear the finalizer of HelmRelease "
                          f"{namespace}/{release}")
                return None
            time.sleep(interval)
            try:
                present = kube.get_custom_resource(*crd, release)
            except Exception as e:
                LOG.error(f"Failed to check whether HelmRelease "
                          f"{namespace}/{release} is gone: {e}")
                return None
            if present:
                LOG.error(f"HelmRelease {namespace}/{release} still "
                          f"present after the finalizer was cleared")
                return None
            break
        time.sleep(interval)

    LOG.info(f"HelmRelease {namespace}/{release} deleted")
    return True


def force_app_reconciliation(app_op: kube_app.AppOperator,
                             app: kube_app.AppOperator.Application,
                             exclude_charts: list = None):
    """Force FluxCD reconciliation for all the app helmreleases

    Args:
        app_op (AppOperator): System Inventory AppOperator object
        app (AppOperator.Application): Application we are recovering from
        exclude_charts (list): Optional list of helmrelease metadata names to
            skip. Used when a chart was intentionally deleted during recovery
            (e.g. MariaDB), so it is not reconciled while it is absent.
    """
    exclude_charts = exclude_charts or []
    charts = {
        c.metadata_name: {
            "namespace": c.namespace,
            "chart_label": c.chart_label,
            "helm_repo_name": c.helm_repo_name
        }
        for c in app_op._get_list_of_charts(app)
    }
    for release_name, chart_obj in list(charts.items()):
        if release_name in exclude_charts:
            LOG.info(f"Skipping FluxCD reconciliation for helmrelease "
                     f"{release_name} of application {app.name} {app.version}")
            continue
        LOG.info(f"Forcing FluxCD reconciliation for helmrelease {release_name}"
                 f" of application {app.name} {app.version}")
        try:
            helm_utils.call_fluxcd_reconciliation(release_name,
                                                  chart_obj["namespace"])
        except Exception as e:
            LOG.error(f"Error while forcing FluxCD reconciliation for "
                      f"helmrelease {release_name} of application {app.name} "
                      f"{app.version}: {e}")


def get_hosts_uuids() -> list[dict]:
    """
    Retrieve a list containing dicts relating each compute node
    hostname in the system with its respective UUID

    Returns:
        list[dicts]: list of dicts containing the keys "name" and "uuid"
        for each compute node found.
    """
    db = dbapi.get_instance()
    hosts = db.ihost_get_list()
    labels = db.label_get_all()

    hosts_uuids_list = []

    labels_by_host = get_labels_by_host(labels)
    enabled_hosts = get_openstack_enabled_compute_nodes(hosts, labels_by_host)

    for host in enabled_hosts:
        hostname = str(host.hostname)
        uuid = str(host.uuid)
        hosts_uuids_list.append(
            {
                'name': hostname,
                'uuid': uuid,
            }
        )
    return hosts_uuids_list


def get_ip_families() -> set:
    """
    Checks the current IP families supported by the cluster service network.

    Returns:
        set of int: IP families supported by the deployment. The set may
        contain IPV4_FAMILY, IPV6_FAMILY, or both for dual-stack
        deployments. Returns an empty set if the IP families are invalid or
        cannot be checked.
    """
    db = dbapi.get_instance()
    try:
        network = db.network_get_by_type(constants.NETWORK_TYPE_CLUSTER_SERVICE)
    except exception.NetworkTypeNotFound:
        LOG.error("Error checking ip families deployed. Invalid network type "
                  f"{constants.NETWORK_TYPE_CLUSTER_SERVICE}")
        return set()

    ip_families = set()
    net_addr_pools = db.network_addrpool_get_by_network_id(network.id)
    for net_pool in net_addr_pools:
        pool = db.address_pool_get(net_pool.address_pool_uuid)
        ip_families.add(pool.family)

    if len(ip_families) == 0:
        LOG.error("Error checking ip families deployed. Couldn't recover "
                  "address pools associated to the cluster service network.")
    LOG.info(f"IP Families supported: {ip_families}")
    return ip_families


def is_ipv4() -> bool:
    """
    Check if the cluster service network is deployed on IPv4 only mode.

    Returns:
        bool: True if the cluster service network is deployed on IPv4 only mode,
        False otherwise.
    """
    ip_families = get_ip_families()
    return (constants.IPV4_FAMILY in ip_families) and \
           (constants.IPV6_FAMILY not in ip_families)


def get_server_list() -> str:
    """
    Retrieve a list of servers for all projects

    Returns:
        str: The output to the command to list servers.
    """
    cmd = [
        "openstack", "server", "list", "--all-projects"
    ]
    try:
        process = subprocess.run(
                args=["bash", "-c", f"source /var/opt/openstack/admin-openrc && {' '.join(cmd)}"],
                capture_output=True,
                text=True,
                shell=False)

        LOG.info(f"Stdout: {process.stdout}")
        LOG.info(f"Stderr: {process.stderr}")
        process.check_returncode()
        servers = str(process.stdout)
        return servers.strip()
    except Exception as e:
        LOG.error(f"Unexpected error while retrieving servers list: {e}")
        # If the app fails to apply or is aborted before the clients pod is up
        # it will fall in this exception. This will return an empty string
        # to ensure that the return is not None
        return ""


def is_strict_backend(name: str) -> bool:
    """Classify a backend name as strict ("native") or extended (ESB).

    All names in app_constants.STRICT_BACKEND_NAMES are strict; anything
    else is ESB. The 'ceph' name covers both Host-based Ceph and Rook Ceph.

    Args:
        name: The backend name to classify.

    Returns:
        True if the backend is a strict (or "native") backend, False otherwise.
    """
    return name in app_constants.STRICT_BACKEND_NAMES


def is_reserved_storage_class_name(name: str) -> bool:
    """Return True if ``name`` collides with a reserved storage class name.

    The reserved set (``app_constants.RESERVED_STORAGE_CLASS_NAMES``) is
    owned by the strict backends and cannot be reused for a user-defined
    (ESB) backend in storage_conf.backends_conf; such a collision is
    rejected by the pre-apply semantic check. The set may grow over time.

    Matching is exact and case-insensitive: 'NETAPP-NFS', 'NetApp-Nfs'
    and 'netapp-nfs' all collide with the reserved name 'netapp-nfs'.

    Args:
        name: Candidate backend / storage class name. Non-strings and
            empty values are treated as non-reserved so callers can pass
            raw user-override values without pre-validating them.

    Returns:
        True when ``name`` is a reserved storage class name, else False.
    """
    if not isinstance(name, str) or not name:
        return False
    return name.lower() in app_constants.RESERVED_STORAGE_CLASS_NAMES


def get_available_volume_backends(chart_name: str = app_constants.HELM_CHART_CINDER,
                                  override_name: str = app_constants.OVERRIDE_STORAGE_BACKENDS,
                                  default_storage_backends=None) -> dict:
    """
    Searches for all available backends volume available.

    Returns:
        dict[string, string]: A dictionary containing the backend volumes with corresponding
        storage class name.

    Args:
        chart_name (str): The Helm chart name to check for user overrides.
                     Defaults to `app_constants.HELM_CHART_CINDER`.
        override_name (str): The name of the override field in values.yaml.
        default_storage_backends (list | None): Default backend list passed to
                     get_enabled_storage_backends_from_override() when
                     filtering ESB entries. Controls which backends are
                     considered "enabled" when no user override is present for
                     ``override_name``. When None, ``DEFAULT_STORAGE_BACKEND_SELECT``
                     (Cinder's default) is used. Callers in a different chart
                     context (e.g. Nova PVC) should pass their own default list
                     so that ESB entries are filtered against the correct set
                     of enabled backends.

    Example:
        >>> get_available_volume_backends()
        {
            "ceph": "ceph-rbd",
            "netapp-nfs": "netapp-nas-backend",
            "netapp-iscsi": "",  # NetApp iscsi backend not available
            "netapp-fc": "netapp-fc-backend",
            "extended-storage": "extended-storage-backend",
        }
    """
    ceph_backends = check_ceph_backends(chart_name, override_name)
    ceph_storage_class = ""

    # if there's a Ceph (Rook) backend available we must report the correct
    # storage class. Host-based Ceph has been removed, so the "ceph" backend
    # resolves solely from Rook.
    if ceph_backends.get(app_constants.CEPH_ROOK_BACKEND_NAME, False):
        LOG.info(f"Rook Ceph backend is available and enabled for {chart_name} Helm Chart.")
        ceph_storage_class = get_rook_ceph_rbd_storage_class_name()
    else:
        LOG.warning(f"No Ceph backend is available or enabled for {chart_name} Helm Chart.")

    netapp_backend = check_netapp_backends(chart_name, override_name)
    available_volume_backends = {
        app_constants.CEPH_BACKEND_NAME: ceph_storage_class,
        app_constants.NETAPP_NFS_BACKEND_NAME: (
            get_netapp_storage_class_name(app_constants.NETAPP_NFS_BACKEND_NAME)
            if netapp_backend.get(app_constants.NETAPP_NFS_BACKEND_NAME, False)
            else ""
        ),
        app_constants.NETAPP_ISCSI_BACKEND_NAME: (
            get_netapp_storage_class_name(app_constants.NETAPP_ISCSI_BACKEND_NAME)
            if netapp_backend.get(app_constants.NETAPP_ISCSI_BACKEND_NAME, False)
            else ""
        ),
        app_constants.NETAPP_FC_BACKEND_NAME: (
            get_netapp_storage_class_name(app_constants.NETAPP_FC_BACKEND_NAME)
            if netapp_backend.get(app_constants.NETAPP_FC_BACKEND_NAME, False)
            else ""
        ),
    }

    # Append Extended Storage Backend (ESB) entries from backends_conf
    backends_conf = _get_value_from_application(
        default_value=[],
        chart_name=chart_name,
        override_name=app_constants.OVERRIDE_BACKENDS_CONF
    )

    enabled_backends = get_enabled_storage_backends_from_override(
        chart_name=chart_name,
        override_name=override_name,
        default_storage_backends=default_storage_backends,
    )

    for entry in backends_conf:
        name = entry.get("name", "")
        if not name or is_strict_backend(name):
            continue  # strict backends handled above; silently ignored here
        if name not in enabled_backends:
            continue  # not enabled in storage_backends

        storage_class = entry.get("k8s_storage_class")
        if isinstance(storage_class, str) and storage_class.lower() == "none":
            storage_class = None
        available_volume_backends[name] = storage_class or ""

    return available_volume_backends


def get_rook_ceph_rbd_storage_class_name() -> str:

    """Return the name of the first Rook Ceph RBD StorageClass.

    The StorageClass is always resolved from the Rook RBD provisioner.

    Returns:
        The name of the first matching Rook Ceph RBD StorageClass as a string,
        or an empty string if none are found.

    Examples:
        >>> get_rook_ceph_rbd_storage_class_name()
        'rook-ceph-rbd' or 'general'
    """
    provisioner = app_constants.CEPH_ROOK_RBD_DRIVER
    ceph_rbd_sc_names = get_storage_class_names(provisioner)
    # Returns the first storage class found for the given Ceph RBD provisioner
    return ceph_rbd_sc_names[0] if ceph_rbd_sc_names else ""


def get_netapp_storage_class_name(backend_type) -> str:
    """
    Check the storage class name for the given NetApp backend type.

    For SAN backends (netapp-iscsi, netapp-fc), fetches all StorageClasses
    matching ``parameters.backendType`` and filters by ``parameters.sanType``
    to differentiate iSCSI from FC when both are deployed simultaneously.
    Falls back to the first ``backendType`` match when no StorageClass defines
    ``parameters.sanType`` (single-SAN backward compatibility).

    Args:
        backend_type (str): The logical NetApp backend name. Must be one of:
            - ``app_constants.NETAPP_NFS_BACKEND_NAME`` ("netapp-nfs")
            - ``app_constants.NETAPP_ISCSI_BACKEND_NAME`` ("netapp-iscsi")
            - ``app_constants.NETAPP_FC_BACKEND_NAME`` ("netapp-fc")

    Returns:
        str: The name of the first matching NetApp StorageClass, or an empty
             string if none are found.

    Examples:
        >>> get_netapp_storage_class_name(app_constants.NETAPP_NFS_BACKEND_NAME)
        'netapp-nas-backend'
        >>> get_netapp_storage_class_name(app_constants.NETAPP_ISCSI_BACKEND_NAME)
        'netapp-iscsi'
        >>> get_netapp_storage_class_name(app_constants.NETAPP_FC_BACKEND_NAME)
        'netapp-fc'
        >>> get_netapp_storage_class_name("invalid-backend")
        ''
    """
    if backend_type not in app_constants.NETAPP_SUPPORTED_BACKENDS:
        LOG.error(f"Invalid backend_type '{backend_type}' provided for"
                  " NetApp storage class retrieval.")
        return ""

    driver = app_constants.NETAPP_BACKEND_TO_TYPE[backend_type]
    san_type = app_constants.NETAPP_BACKEND_TO_SAN_TYPE.get(backend_type)

    # Fetch all StorageClasses matching backendType, emitting name and sanType
    # per line. For SAN backends, sanType filtering is done in Python because
    # kubectl jsonpath does not support && compound filter expressions.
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
        "-o", f"jsonpath={jsonpath}"
    ]
    try:
        output = send_cmd_read_response(cmd, log=False)
    except Exception as e:
        LOG.error("Unexpected error while fetching storageclasses for"
                  f" NetApp backend type '{backend_type}': {e}")
        return ""

    if not output:
        LOG.warning(f"Unable to find storageclass for NetApp backend type"
                    f" '{backend_type}'.")
        return ""
    if not san_type:
        # No sanType filtering needed, return first match for NAS backend
        return output.splitlines()[0].split("\t")[0]
    # SAN: prefer the StorageClass that explicitly declares the matching sanType.
    # Falls back to the first backendType match for single-SAN environments
    # where StorageClasses do not define parameters.sanType.
    fallback = ""
    for line in output.splitlines():
        name, _, sc_san_type = line.partition("\t")
        if sc_san_type == san_type:
            return name
        if not fallback:
            fallback = name

    LOG.warning(
        f"No storageclass found with backendType='{driver}' and "
        f"sanType='{san_type}'. Falling back to backendType-only match. "
        f"storageclass='{fallback}'"
    )
    return fallback


def is_dex_enabled() -> bool:
    """
    Determine whether DEX integration is enabled in Keystone overrides.

    Returns:
        bool: True if DEX integration is enabled, False otherwise.
    """
    enabled = _get_value_from_application(
        default_value=False,
        chart_name=app_constants.HELM_CHART_KEYSTONE,
        override_name="conf.federation.dex_idp.enabled")

    return enabled


def is_dex_federation_enabled() -> bool:
    """
    Determine whether DEX federation should be active for this apply.

    True when the operator stored conf.federation.dex_idp.enabled=true as
    a keystone override (is_dex_enabled()), or when live auto-detection
    passes (auto_config_dex_federation()).

    The or short-circuits deliberately: an explicit override skips the
    live health probe, pinning the decision to a value that cannot flip
    between keystone override generation and the pre-apply hook.

    Consumers do not share one evaluation. Override generation and the
    hook call this independently, so an apply enabled only by
    auto-detection still evaluates the probe twice and keeps that gap;
    sharing one decision per apply needs the lifecycle operator to thread
    it through and is not done here.

    Returns:
        True if DEX federation should be enabled, False otherwise.
    """
    return is_dex_enabled() or auto_config_dex_federation()


def _get_dex_client_id() -> str:
    """
    Read the OIDCClientID configured as a keystone helm override.

    Single accessor for the client id that ties keystone to a dex
    staticClient. Every DEX helper needs it, so it lives here rather than
    being re-derived at each call site.

    Returns:
        The configured OIDCClientID, or DEX_CLIENT_ID_DEFAULT if unset.
    """
    return _get_value_from_application(
        default_value=app_constants.DEX_CLIENT_ID_DEFAULT,
        chart_name=app_constants.HELM_CHART_KEYSTONE,
        override_name=app_constants.KEYSTONE_OIDC_CLIENT_ID_OVERRIDE
    )


def _resolve_dex_client_secret(
        client_id: str) -> Tuple[Optional[str], Optional[str], bool]:
    """
    Resolve the DEX client secret from the deployed oidc-auth-apps release.

    Reports why resolution failed instead of logging it, so the caller can
    name the cause in the message an operator sees, and reports separately
    whether the release is deployed at all: an absent release is a
    supported topology, while a deployed one that does not carry the
    client is a misconfiguration. Each step is shape checked, so malformed
    release values - another application's overrides, which this does not
    validate - report a reason rather than raising an AttributeError the
    caller could not tell from a failed read. A release that could not be
    read is not reported here; _get_helm_release_values() propagates that.

    Args:
        client_id: The OIDCClientID whose staticClient to look for.

    Returns:
        (secret, None, True) once resolved, otherwise
        (None, reason, release_deployed) where reason is a phrase naming
        the condition that failed and release_deployed is False only when
        the release itself is absent.

    Raises:
        Exception: propagated from _get_helm_release_values() if the
                   oidc-dex helm release cannot be read.
    """
    release = app_constants.DEX_HELM_RELEASE_NAME

    helm_values = _get_helm_release_values(
        release_name=release,
        namespace=app_constants.DEX_CHART_NAMESPACE
    )

    if helm_values is None:
        return None, f"the '{release}' helm release is not deployed", False
    if not isinstance(helm_values, dict):
        return (None,
                f"the '{release}' helm release values are not a mapping",
                True)

    config = helm_values.get('config')
    static_clients = (
        config.get('staticClients') if isinstance(config, dict) else None
    )
    if not isinstance(static_clients, list):
        return None, (f"the '{release}' helm release declares no "
                      f"staticClients list"), True

    client = next(
        (c for c in static_clients
         if isinstance(c, dict) and c.get('id') == client_id),
        None
    )
    if client is None:
        return None, (f"the '{release}' helm release declares no "
                      f"staticClient with id '{client_id}'"), True
    if not client.get('secret'):
        return None, (f"the staticClient with id '{client_id}' in the "
                      f"'{release}' helm release has an absent or empty "
                      f"secret"), True

    return client['secret'], None, True


def get_dex_client_secret() -> str:
    """Get the DEX client secret from oidc-auth-apps dex helm release.

    Finds the static client matching the OIDCClientID configured in keystone
    and returns its secret, or the default value if no usable secret is
    found, including when the matching static client stores an empty one.

    An unreadable release propagates rather than defaulting, because the
    only caller, update_dex_redirect_uri(), writes this value into the
    oidc-dex overrides, where defaulting on a failed read would publish
    the documented placeholder as a real client secret. That caller reads
    the same release beforehand; removing the resulting second read goes
    with removing the fabricated staticClient it feeds, tracked
    separately.

    Returns:
        The DEX client secret string.

    Raises:
        Exception: propagated from _get_helm_release_values() if the
                   oidc-dex helm release cannot be read.
    """
    client_id = _get_dex_client_id()
    secret, unresolved_reason, _ = _resolve_dex_client_secret(client_id)
    if secret is not None:
        return secret

    LOG.warning(
        f"Using the default DEX client secret for OIDCClientID "
        f"'{client_id}': {unresolved_reason}"
    )
    return app_constants.DEX_CLIENT_SECRET_DEFAULT


def get_dex_issuer_url(db, dex_enabled) -> str:
    """
    Retrieve the OIDC issuer URL from system parameters.

    Args:
        db: The system database instance.
        dex_enabled (bool): Indicates if Dex is enabled via user overrides.

    Returns:
        str: The OIDC issuer URL if it exists. Returns an empty string if Dex is disabled
            and the parameter is not found.

    Raises:
        NotFound: If Dex is enabled but the OIDC issuer URL cannot be retrieved.
    """
    try:
        oidc_issuer_url = db.service_parameter_get_one(
            service=constants.SERVICE_TYPE_KUBERNETES,
            section=constants.SERVICE_PARAM_SECTION_KUBERNETES_APISERVER,
            name=constants.SERVICE_PARAM_NAME_OIDC_ISSUER_URL)
        return oidc_issuer_url.value
    except Exception as e:
        if dex_enabled:
            LOG.error(f"Failed to retrieve OIDC issuer URL: {e}")
            raise exception.NotFound("Failed to retrieve OIDC issuer URL")
        else:
            return ""


def get_dex_health_check_config() -> dict:
    """
    Return Dex health check settings drawn from Helm overrides.

    Returns:
        dict: A dictionary containing timeout, retries, verify and endpoint entries
              that define how the Dex health endpoint should be probed.
    """

    defaults = {
        "timeout": app_constants.DEX_HEALTH_CHECK_DEFAULT_TIMEOUT,
        "retries": app_constants.DEX_HEALTH_CHECK_DEFAULT_RETRIES,
        "verify": app_constants.DEX_HEALTH_CHECK_DEFAULT_VERIFY,
        "endpoint": app_constants.DEX_HEALTH_CHECK_DEFAULT_ENDPOINT,
    }

    timeout = _get_value_from_application(
        default_value=defaults["timeout"],
        chart_name=app_constants.HELM_CHART_KEYSTONE,
        override_name="conf.federation.dex_conf.timeout",
    )
    retries = _get_value_from_application(
        default_value=defaults["retries"],
        chart_name=app_constants.HELM_CHART_KEYSTONE,
        override_name="conf.federation.dex_conf.retries",
    )
    verify = _get_value_from_application(
        default_value=defaults["verify"],
        chart_name=app_constants.HELM_CHART_KEYSTONE,
        override_name="conf.federation.dex_conf.verify",
    )
    endpoint = _get_value_from_application(
        default_value=defaults["endpoint"],
        chart_name=app_constants.HELM_CHART_KEYSTONE,
        override_name="conf.federation.dex_conf.probe_endpoint",
    )

    config = {
        "timeout": timeout,
        "retries": retries,
        "verify": verify,
        "endpoint": endpoint,
    }

    return config


def oidc_parameters_exist(db) -> bool:
    """
    Check if all required OIDC parameters are present in the system.

    Args:
        db: Sysinv DB connection used to query service parameters.

    Returns:
        bool: True when every required OIDC parameter exists, False otherwise.
    """

    required_params = [
        constants.SERVICE_PARAM_NAME_OIDC_ISSUER_URL,
        constants.SERVICE_PARAM_NAME_OIDC_CLIENT_ID,
        constants.SERVICE_PARAM_NAME_OIDC_USERNAME_CLAIM,
        constants.SERVICE_PARAM_NAME_OIDC_GROUPS_CLAIM,
    ]

    for param in required_params:
        try:
            db.service_parameter_get_one(
                service=constants.SERVICE_TYPE_KUBERNETES,
                section=constants.SERVICE_PARAM_SECTION_KUBERNETES_APISERVER,
                name=param,
            )
        except Exception as e:
            LOG.warning(f"OIDC parameter missing: {param} ({e})")
            return False

    return True


def check_dex_healthy(db, dex_enabled) -> bool:
    """
    Check Dex health using the OIDC issuer URL (/healthz endpoint).

    Args:
        db: Sysinv DB connection used to obtain service parameters.
        dex_enabled (bool): Flag indicating whether Dex should be considered enabled.

    Returns:
        bool: True when the health endpoint responds successfully, False otherwise.
    """

    issuer_url = get_dex_issuer_url(db, dex_enabled)
    if not issuer_url:
        LOG.warning("Dex issuer URL is empty.")
        return False

    health_cfg = get_dex_health_check_config()

    verify_option = health_cfg.get("verify", app_constants.DEX_HEALTH_CHECK_DEFAULT_VERIFY)
    retries = health_cfg.get("retries", app_constants.DEX_HEALTH_CHECK_DEFAULT_RETRIES)
    timeout = health_cfg.get("timeout", app_constants.DEX_HEALTH_CHECK_DEFAULT_TIMEOUT)
    endpoint = health_cfg.get("endpoint", app_constants.DEX_HEALTH_CHECK_DEFAULT_ENDPOINT)
    health_url = issuer_url.rstrip("/") + endpoint

    for attempt in range(1, retries + 1):
        try:
            response = requests.get(health_url, timeout=timeout, verify=verify_option)

            if not response.ok:
                LOG.warning(
                    f"Dex health check attempt {attempt}/{retries} failed "
                    f"(HTTP {response.status_code})."
                )
            else:
                LOG.info("Dex health check passed.")
                return True
        except requests.exceptions.RequestException as exc:
            LOG.error(
                "Error during Dex health check on attempt "
                f"{attempt}/{retries}: {exc}"
            )

    return False


def get_external_service_url(dbapi, service_name, https_ready):
    """
    Construct external URL for an OpenStack service.

    Args:
        dbapi: Database API instance
        service_name (str): The name of the service (e.g., 'keystone', 'horizon')
        https_ready (bool): True if HTTPS/TLS is configured, False for HTTP

    Returns:
        str: External service URL (e.g., "https://keystone.example.com")
             Returns empty string if endpoint_domain is not configured

    Examples:
        >>> get_external_service_url(db, 'keystone', True)
        'https://keystone.example.com'
        >>> get_external_service_url(db, 'horizon', False)
        'http://horizon.example.com'
    """
    try:
        endpoint_domain = get_endpoint_domain(dbapi)
        if endpoint_domain:
            fqdn_pattern = get_services_fqdn_pattern()
            location = fqdn_pattern.format(
                service_name=service_name,
                endpoint_domain=endpoint_domain
            ).lower()
            protocol = 'https' if https_ready else 'http'
            return f"{protocol}://{location}"
    except Exception:
        pass

    return ""


def auto_config_dex_federation():
    """Evaluate conditions to enable dex_idp automatically.

    Returns:
        bool: False if any of the following conditions are met:
            - User has explicitly disabled DEX federation via helm overrides
            (when conf.federation.dex_idp.enabled is set to False in keystone chart overrides)
            - Required OIDC parameters are missing from the system configuration
            (when any mandatory OIDC service parameters are not configured in the database)
            - DEX service is not responding to health checks
            (when the DEX /healthz endpoint is unreachable or returning error responses)
            - Endpoint domain is not configured in the system
            (when the endpoint_domain service parameter is missing or empty)
    """
    db = dbapi.get_instance()

    if is_user_overrides_available(
        app_constants.HELM_CHART_KEYSTONE,
        app_constants.DEX_IDP_OVERRIDE
    ):
        check_user_override = _get_value_from_application(
            default_value=app_constants.DEX_DEFAULT_IDP_OVERRIDE,
            chart_name=app_constants.HELM_CHART_KEYSTONE,
            override_name=app_constants.DEX_IDP_OVERRIDE)
        if check_user_override is False:
            return False

    if not oidc_parameters_exist(db):
        LOG.info("Skipping DEX federation auto config due to missing OIDC parameters")
        return False

    if not check_dex_healthy(db, dex_enabled=True):
        LOG.info("Skipping DEX federation auto config due to DEX health condition: not healthy")
        return False

    if not get_endpoint_domain(db):
        LOG.info("Skipping DEX federation auto config due to missing endpoint domain configuration")
        return False

    return True


def pre_apply_create_dex_resources_secret(kube):
    """
    Create the Kubernetes secret containing DEX credentials used for
    DEX-Keystone integration, when is_dex_federation_enabled().

    The secret contains:
    - password: The OIDC client secret retrieved from the dex chart overrides
    - passphrase: A randomly generated passphrase for OIDCCryptoPassphrase

    Args:
        kube: Kubernetes operator instance used to interact
            with the cluster and manage secrets.

    Raises:
        SysinvException: If the oidc-dex helm release cannot be read or
                        decoded, if a deployed release does not yield the
                        client secret, or if creating or updating the
                        secret fails. Each case carries its own message,
                        so the app status names the actual cause. An
                        absent release is not one of these cases; it falls
                        back to the default client secret.
        Exception: propagated from the keystone override reads, which sit
                        outside the release-read handler so that a
                        malformed override is not reported as a failed
                        release read.
    """
    if not is_dex_federation_enabled():
        LOG.info("DEX integration is not enabled, skipping secret creation")
        return

    # The client id comes from a keystone override, not from the oidc-dex
    # release, so it is read outside the try to keep a failed override
    # lookup from being reported below as a failed release read. The
    # handler stays broad: narrowing it to the Kubernetes API exception
    # types would let a decode failure leave the hook as a traceback with
    # no message in the app status.
    client_id = _get_dex_client_id()
    try:
        dex_client_secret, unresolved_reason, release_deployed = (
            _resolve_dex_client_secret(client_id))
    except Exception as e:
        msg = (
            f"Cannot read the '{app_constants.DEX_HELM_RELEASE_NAME}' helm "
            f"release from namespace "
            f"'{app_constants.DEX_CHART_NAMESPACE}' to resolve the DEX "
            f"client secret, after exhausting the bounded retries: {e}. "
            f"The release may be readable again shortly, so this is "
            f"distinct from oidc-auth-apps not being applied. Verify that "
            f"the Kubernetes API is reachable and that the release secret "
            f"can be decoded, then retry the apply."
        )
        LOG.error(msg)
        raise exception.SysinvException(msg)

    if dex_client_secret is None and not release_deployed:
        # A system with no local release is not misconfigured: in the
        # default centralized Distributed Cloud setup oidc-auth-apps runs
        # only on the System Controller, whose staticClient carries the
        # documented default secret, so that default is both the only
        # value available here and the value keystone needs. Failing the
        # apply would break a working topology, so keep the pre-existing
        # fallback and record which secret was used and why.
        LOG.warning(
            f"Using the default DEX client secret for OIDCClientID "
            f"'{client_id}': {unresolved_reason}, so oidc-auth-apps is "
            f"applied elsewhere - a centralized Distributed Cloud System "
            f"Controller, for instance. Federated authentication will "
            f"work only if that DEX declares a staticClient with id "
            f"'{client_id}' carrying the default secret."
        )
        dex_client_secret = app_constants.DEX_CLIENT_SECRET_DEFAULT
    elif dex_client_secret is None:
        msg = (
            f"Cannot resolve the DEX client secret for OIDCClientID "
            f"'{client_id}' from oidc-auth-apps: {unresolved_reason}. "
            f"Refusing to write {app_constants.DEX_SECRET_NAME} with a "
            f"placeholder secret that would cause silent authentication "
            f"failures. Verify that the "
            f"'{app_constants.DEX_HELM_RELEASE_NAME}' helm release "
            f"declares a staticClient with id '{client_id}' carrying a "
            f"non-empty secret."
        )
        LOG.error(msg)
        raise exception.SysinvException(msg)

    secret_exists = kube.kube_get_secret(app_constants.DEX_SECRET_NAME, app_constants.HELM_NS_OPENSTACK)

    if secret_exists:
        # Update existing secret with the current dex client secret
        # This ensures the secret stays in sync with oidc-auth-apps
        try:
            existing_passphrase = secret_exists.data.get('passphrase', '')
            if existing_passphrase:
                # Keep the existing passphrase to avoid breaking OIDCCryptoPassphrase
                passphrase = existing_passphrase
            else:
                passphrase = base64.encode_as_text(secrets.token_urlsafe(64).encode())

            secret_body = {
                'apiVersion': kubernetes.CERT_MANAGER_VERSION,
                'kind': 'Secret',
                'metadata': {
                    'name': app_constants.DEX_SECRET_NAME,
                    'namespace': app_constants.HELM_NS_OPENSTACK
                },
                'type': constants.K8S_SECRET_TYPE_OPAQUE,
                'data': {
                    'password': base64.encode_as_text(dex_client_secret.encode()),
                    'passphrase': passphrase,
                }
            }
            kube.kube_patch_secret(
                app_constants.DEX_SECRET_NAME,
                app_constants.HELM_NS_OPENSTACK,
                secret_body
            )
            LOG.info(
                f"Secret {app_constants.DEX_SECRET_NAME} updated with "
                f"dex client secret from oidc-auth-apps"
            )
        except Exception as e:
            msg = "Failed to update DEX credentials secret: %s" % str(e)
            LOG.error(msg)
            raise exception.SysinvException(msg)
    else:
        # Create new secret
        secret_body = {
            'apiVersion': kubernetes.CERT_MANAGER_VERSION,
            'kind': 'Secret',
            'metadata': {
                'name': app_constants.DEX_SECRET_NAME,
                'namespace': app_constants.HELM_NS_OPENSTACK
            },
            'type': constants.K8S_SECRET_TYPE_OPAQUE,
            'data': {
                'password': base64.encode_as_text(dex_client_secret.encode()),
                'passphrase': base64.encode_as_text(secrets.token_urlsafe(64).encode()),
            }
        }
        try:
            kube.kube_create_secret(app_constants.HELM_NS_OPENSTACK, secret_body)
            LOG.info(
                f"Secret {app_constants.DEX_SECRET_NAME} created with "
                f"dex client secret from oidc-auth-apps"
            )
        except Exception as e:
            msg = "Failed to create DEX credentials secret: %s" % str(e)
            LOG.error(msg)
            raise exception.SysinvException(msg)


def delete_dex_secret():
    """
    Delete the DEX Secret in the OpenStack namespace if it exists.
    """

    kube = kubernetes.KubeOperator()
    dex_secret = kube.kube_get_secret(app_constants.DEX_SECRET_NAME, app_constants.HELM_NS_OPENSTACK)

    if dex_secret:
        kube.kube_delete_secret(app_constants.DEX_SECRET_NAME, app_constants.HELM_NS_OPENSTACK)
    else:
        LOG.info(
            f"Secret {app_constants.DEX_SECRET_NAME} is not present \
            in the {app_constants.HELM_NS_OPENSTACK}. Skipping deletion")


def get_storage_tls_host_cert():
    """Get the configured host-side storage TLS CA certificate path."""
    host_cert = _get_value_from_application(
        default_value=None,
        chart_name=app_constants.HELM_CHART_CINDER,
        override_name=app_constants.OVERRIDE_STORAGE_TLS_HOST_CERT
    )

    if host_cert is None:
        # Legacy 26.03 compatibility; remove with storage_conf.netapp_tls support.
        host_cert = _get_value_from_application(
            default_value=None,
            chart_name=app_constants.HELM_CHART_CINDER,
            override_name=app_constants.OVERRIDE_NETAPP_TLS_HOST_CERT
        )

    return host_cert or app_constants.STORAGE_TLS_DEFAULT_HOST_CERT


def get_storage_tls_container_certs():
    """Get storage TLS CA certificate mount paths inside Cinder containers."""
    container_certs = _get_value_from_application(
        default_value=None,
        chart_name=app_constants.HELM_CHART_CINDER,
        override_name=app_constants.OVERRIDE_STORAGE_TLS_CONTAINER_CERT
    )

    if container_certs is None:
        # Legacy 26.03 compatibility; remove with storage_conf.netapp_tls support.
        container_certs = _get_value_from_application(
            default_value=None,
            chart_name=app_constants.HELM_CHART_CINDER,
            override_name=app_constants.OVERRIDE_NETAPP_TLS_CONTAINER_CERT
        )

    if container_certs is None:
        container_certs = app_constants.STORAGE_TLS_DEFAULT_CONTAINER_CERT

    if isinstance(container_certs, str):
        container_certs = [container_certs]

    return [cert for cert in container_certs if cert] if container_certs else []


def migrate_legacy_netapp_ca_cert_secret(kube):
    """Copy the legacy 26.03 netapp-ca-cert into the generalized storage-ca-cert."""
    namespace = app_constants.HELM_NS_OPENSTACK
    old_secret_name = app_constants.NETAPP_CA_CERT_SECRET_NAME
    new_secret_name = app_constants.STORAGE_CA_CERT_SECRET_NAME

    old_secret = kube.kube_get_secret(old_secret_name, namespace)
    new_secret = kube.kube_get_secret(new_secret_name, namespace)

    if not old_secret or new_secret:
        return

    secret_data = getattr(old_secret, 'data', None)
    secret_data = deepcopy(secret_data) if isinstance(secret_data, dict) else {}
    if not secret_data:
        LOG.warning(
            f"Secret {old_secret_name} has no data. "
            f"Skipping migration to {new_secret_name}."
        )
        return

    secret_type = getattr(old_secret, 'type', None)
    if not isinstance(secret_type, str):
        secret_type = constants.K8S_SECRET_TYPE_OPAQUE

    secret_body = {
        'apiVersion': kubernetes.CERT_MANAGER_VERSION,
        'kind': 'Secret',
        'metadata': {
            'name': new_secret_name,
            'namespace': namespace
        },
        'type': secret_type,
        'data': secret_data
    }

    kube.kube_create_secret(namespace, secret_body)
    LOG.info(f"Secret {old_secret_name} migrated to {new_secret_name}")


def create_host_ca_cert_secret(kube, host_cert_path, secret_name, secret_key,
                                      namespace=app_constants.HELM_NS_OPENSTACK):
    """Manages the creation of certificate secrets from provided host paths.
    If a secret resource with the same name already exists it will be patched
    with the certificate file contents. Secret creation is skipped if the
    host path does not exist or is empty.
    """
    if not host_cert_path or not os.path.isfile(host_cert_path):
        LOG.info(
            f"Secret '{secret_name}' not found at '{host_cert_path}'. "
            "Secret will not be created."
        )
        return

    try:
        with open(host_cert_path, 'r') as cert_file:
            cert_content = cert_file.read()
    except IOError as e:
        LOG.warning(f"Failed to read secret '{secret_name}' from '{host_cert_path}': {e}")
        return

    if not cert_content.strip():
        LOG.warning(f"Certificate at '{host_cert_path}' is empty. Skipping secret '{secret_name}' creation.")
        return

    secret_exists = kube.kube_get_secret(secret_name, namespace)

    secret_body = {
        'apiVersion': kubernetes.CERT_MANAGER_VERSION,
        'kind': 'Secret',
        'metadata': {
            'name': secret_name,
            'namespace': namespace
        },
        'type': constants.K8S_SECRET_TYPE_OPAQUE,
        'data': {
            secret_key: base64.encode_as_text(cert_content.encode()),
        }
    }

    try:
        if secret_exists:
            kube.kube_patch_secret(secret_name, namespace, secret_body)
            LOG.info(f"Secret {secret_name} updated from host path certificate: {host_cert_path}")
        else:
            kube.kube_create_secret(namespace, secret_body)
            LOG.info(f"Secret {secret_name} created from host path certificate: {host_cert_path}")
    except Exception as e:
        LOG.error(f"Failed to create/update secret {secret_name} from host path certificate: {host_cert_path}: {e}")


def create_storage_ca_cert_secret(kube):
    """
    Create or update a Kubernetes secret containing the storage CA certificate.

    Reads the certificate from the host filesystem and stores it as a K8s secret,
    making it available across all controllers without requiring the file on each.

    Args:
        kube: Kubernetes operator instance.

    """
    host_cert = get_storage_tls_host_cert()

    create_host_ca_cert_secret(kube, host_cert,
                               app_constants.STORAGE_CA_CERT_SECRET_NAME,
                               app_constants.STORAGE_CA_CERT_SECRET_KEY)


def create_netapp_ca_cert_secret(kube):
    """Deprecated. Use create_storage_ca_cert_secret."""
    create_storage_ca_cert_secret(kube)


def delete_storage_ca_cert_secret():
    """Delete storage CA certificate secrets from the OpenStack namespace."""
    kube = kubernetes.KubeOperator()
    namespace = app_constants.HELM_NS_OPENSTACK

    for secret_name in [
        app_constants.STORAGE_CA_CERT_SECRET_NAME,
        app_constants.NETAPP_CA_CERT_SECRET_NAME
    ]:
        secret = kube.kube_get_secret(secret_name, namespace)

        if secret:
            kube.kube_delete_secret(secret_name, namespace)
            LOG.info(f"Secret {secret_name} deleted from {namespace} namespace")
        else:
            LOG.info(
                f"Secret {secret_name} is not present in the {namespace} namespace. "
                "Skipping deletion."
            )


def delete_netapp_ca_cert_secret():
    """Deprecated. Use delete_storage_ca_cert_secret."""
    delete_storage_ca_cert_secret()


def is_storage_ca_cert_secret_available() -> bool:
    """Check if a storage CA certificate secret exists in the OpenStack namespace."""
    try:
        kube = kubernetes.KubeOperator()
        for secret_name in [
            app_constants.STORAGE_CA_CERT_SECRET_NAME,
            app_constants.NETAPP_CA_CERT_SECRET_NAME
        ]:
            secret = kube.kube_get_secret(
                secret_name,
                app_constants.HELM_NS_OPENSTACK
            )
            if secret is not None:
                return True
        return False
    except Exception as e:
        LOG.error(f"Error checking storage CA certificate secret: {e}")
        return False


def is_netapp_ca_cert_secret_available() -> bool:
    """Deprecated. Use is_storage_ca_cert_secret_available."""
    return is_storage_ca_cert_secret_available()


def get_endpoint_domain(dbapi) -> str:
    """
    This function queries the StarlingX system database for the value
    of the `endpoint_domain` parameter.

    Args:
        dbapi: Database API instance providing access to service
          parameters.

    Returns:
        str: The configured endpoint domain (e.g., `"example.com"`).
             Returns an empty string if the parameter is missing,
             unset, or if an exception occurs during retrieval.

    Examples:
        >>> get_endpoint_domain(dbapi)
        'example.com'
        >>> get_endpoint_domain(dbapi)  # When parameter is missing
        ''
    """
    try:
        endpoint_domain = dbapi.service_parameter_get_one(
            service=constants.SERVICE_TYPE_OPENSTACK,
            section=constants.SERVICE_PARAM_SECTION_OPENSTACK_HELM,
            name=constants.SERVICE_PARAM_NAME_ENDPOINT_DOMAIN,
        )

        return str(endpoint_domain.value) if endpoint_domain else ""

    except Exception as e:
        LOG.warning(f"Endpoint domain parameter is missing: ({e})")
        return ""


def get_keystone_websso_redirect_uri(dbapi, https_ready) -> str:
    """
    Build the Keystone WebSSO redirect URI for DEX federation.

    This function constructs the full redirect URI that DEX needs to redirect
    users back to Keystone after successful OIDC authentication. The URI is
    built from the external Keystone service URL and the WebSSO redirect path.

    Args:
        dbapi: Database API instance
        https_ready (bool): True if HTTPS/TLS is configured for OpenStack

    Returns:
        str: Full redirect URI (e.g.,
             "https://keystone.example.com/v3/auth/OS-FEDERATION/identity_providers/dex/protocols/openid/websso/redirect")
             Returns empty string if endpoint_domain is not configured.
    """
    external_keystone_url = get_external_service_url(dbapi, 'keystone', https_ready)
    if not external_keystone_url:
        LOG.debug("External Keystone URL not available, cannot build redirect URI")
        return ""

    redirect_uri = f"{external_keystone_url.rstrip('/')}{app_constants.KEYSTONE_WEBSSO_REDIRECT_PATH}"
    LOG.debug(f"Built Keystone WebSSO redirect URI: {redirect_uri}")
    return redirect_uri


def update_dex_redirect_uri(dbapi, new_redirect_uri) -> bool:
    """
    Add a redirect URI to DEX staticClients configuration in oidc-auth-apps.

    This function updates the helm overrides for the oidc-dex chart in
    oidc-auth-apps to include the specified redirect URI. It preserves
    any existing user configuration and only modifies the staticClients entry.

    Args:
        dbapi: Database API instance
        new_redirect_uri (str): The redirect URI to add to the static client

    Returns:
        bool: True if the override was updated successfully, False otherwise
    """
    if not new_redirect_uri:
        LOG.warning("Empty redirect URI provided, skipping DEX override update")
        return False

    # Get the client ID configured in keystone
    client_id = _get_dex_client_id()

    # Get oidc-auth-apps application
    try:
        app = dbapi.kube_app_get(constants.HELM_APP_OIDC_AUTH)
    except Exception as e:
        LOG.warning(f"oidc-auth-apps not found, skipping redirect URI update: {e}")
        return False

    # Get combined helm values
    try:
        helm_values = _get_helm_release_values(
            release_name=app_constants.DEX_HELM_RELEASE_NAME,
            namespace=app_constants.DEX_CHART_NAMESPACE
        )
    except Exception as e:
        # An unreadable release says nothing about whether a matching
        # staticClient exists, so there is no safe edit to make: below,
        # a client that appears absent is created from scratch.
        LOG.warning(
            f"Cannot read the '{app_constants.DEX_HELM_RELEASE_NAME}' helm "
            f"release, skipping redirect URI update: {e}"
        )
        return False

    # Find the target client in deployed values
    target_client = None
    if helm_values:
        deployed_clients = helm_values.get('config', {}).get('staticClients', [])
        for client in deployed_clients:
            if client.get('id') == client_id:
                target_client = client.copy()
                break

    # Check if URI already exists
    if target_client:
        existing_uris = set(target_client.get('redirectURIs', []))
        if new_redirect_uri in existing_uris:
            LOG.info(f"Redirect URI already exists for client '{client_id}': {new_redirect_uri}")
            return True
        # Add new URI to existing client configuration
        existing_uris.add(new_redirect_uri)
        target_client['redirectURIs'] = list(existing_uris)
    else:
        # Client doesn't exist, create new one with secret
        target_client = {
            'id': client_id,
            'secret': get_dex_client_secret(),
            'redirectURIs': [new_redirect_uri]
        }

    # Save to database
    try:
        # Get existing user_overrides to preserve other configurations
        existing_user_overrides = {}
        try:
            override = dbapi.helm_override_get(
                app_id=app.id,
                name=app_constants.DEX_HELM_CHART_NAME,
                namespace=app_constants.DEX_CHART_NAMESPACE
            )
            if override.user_overrides:
                existing_user_overrides = yaml.safe_load(override.user_overrides) or {}
        except Exception:
            # Override doesn't exist, create it
            dbapi.helm_override_create({
                'name': app_constants.DEX_HELM_CHART_NAME,
                'namespace': app_constants.DEX_CHART_NAMESPACE,
                'app_id': app.id
            })

        # Merge staticClients into existing user_overrides
        if 'config' not in existing_user_overrides:
            existing_user_overrides['config'] = {}

        # Update only the staticClients for the target client_id
        existing_static_clients = existing_user_overrides['config'].get('staticClients', [])

        # Find and update or append the target client
        client_updated = False
        for i, client in enumerate(existing_static_clients):
            if client.get('id') == client_id:
                existing_static_clients[i] = target_client
                client_updated = True
                break

        if not client_updated:
            existing_static_clients.append(target_client)

        existing_user_overrides['config']['staticClients'] = existing_static_clients

        dbapi.helm_override_update(
            app_id=app.id,
            name=app_constants.DEX_HELM_CHART_NAME,
            namespace=app_constants.DEX_CHART_NAMESPACE,
            values={'user_overrides': yaml.dump(existing_user_overrides)}
        )
        LOG.info(f"Updated DEX redirect URIs for client '{client_id}' with: {new_redirect_uri}")
        return True
    except Exception as e:
        LOG.error(f"Failed to update DEX redirect URI in helm overrides: {e}")
        return False


def trigger_oidc_auth_apps_reapply(context, conductor_obj) -> bool:
    """
    Trigger evaluation and re-apply of oidc-auth-apps to apply updated helm overrides.

    This function uses the conductor's evaluate_app_reapply mechanism to trigger
    the application framework's standard re-apply workflow. The framework will:
    1. Regenerate helm overrides (picking up user_override changes)
    2. Set the reapply flag if changes are detected
    3. Apply the app during the next audit cycle when system is ready

    Args:
        context: Request context
        conductor_obj: Conductor manager instance (provides evaluate_app_reapply)

    Returns:
        bool: True if the evaluation was triggered successfully, False otherwise
    """
    try:
        conductor_obj.evaluate_app_reapply(
            context,
            constants.HELM_APP_OIDC_AUTH
        )
        LOG.info("Triggered oidc-auth-apps reapply evaluation to update DEX configuration")
        return True
    except Exception as e:
        LOG.error(f"Failed to trigger oidc-auth-apps reapply evaluation: {e}")
        return False


def post_apply_update_dex_redirect_uri(context, conductor_obj) -> bool:
    """
    Main entry point for updating DEX redirect URI in post-apply lifecycle.

    This function orchestrates the process of adding the Keystone WebSSO
    redirect URI to the DEX staticClients configuration in oidc-auth-apps.

    The function performs the following steps:
    1. Check if DEX integration is enabled
    2. Check if endpoint_domain is configured
    3. Check if oidc-auth-apps is installed and applied
    4. Build the Keystone WebSSO redirect URI
    5. Update DEX helm overrides with the new redirect URI
    6. Apply oidc-auth-apps to activate the changes

    Args:
        context: Request context
        conductor_obj: Conductor manager instance

    Returns:
        bool: True if the update and apply were successful or skipped due to
              pre-conditions not being met. False if an error occurred.
    """
    dbapi = conductor_obj.dbapi

    # Check if DEX integration is enabled
    if not is_dex_enabled():
        LOG.debug("DEX integration not enabled, skipping redirect URI update")
        return True

    # Check if endpoint_domain is configured
    endpoint_domain = get_endpoint_domain(dbapi)
    if not endpoint_domain:
        LOG.debug("endpoint_domain not configured, skipping redirect URI update")
        return True

    # Check if oidc-auth-apps is installed and applied
    try:
        app = dbapi.kube_app_get(constants.HELM_APP_OIDC_AUTH)
        if app.status != constants.APP_APPLY_SUCCESS:
            LOG.info(f"oidc-auth-apps status is '{app.status}', skipping redirect URI update")
            return True
    except Exception:
        LOG.info("oidc-auth-apps not installed, skipping redirect URI update")
        return True

    # Determine HTTPS readiness
    https_ready = is_openstack_https_ready()

    # Build the redirect URI
    redirect_uri = get_keystone_websso_redirect_uri(dbapi, https_ready)
    if not redirect_uri:
        LOG.warning("Could not build Keystone WebSSO redirect URI")
        return False

    # Update DEX helm overrides
    if not update_dex_redirect_uri(dbapi, redirect_uri):
        LOG.error("Failed to update DEX redirect URI in helm overrides")
        return False

    # Trigger oidc-auth-apps reapply to activate changes
    if not trigger_oidc_auth_apps_reapply(context, conductor_obj):
        LOG.error("Failed to trigger oidc-auth-apps reapply after updating redirect URI")
        return False

    return True


def get_nova_nfs_share() -> dict:
    """
    This function returns the necessary data to configure the nova nfs shares.

    Returns:
        dict: The resulting configuration dictionary after applying overrides.

    Example:
        nfs_share = {
            'server': '127.0.0.1',
            'path': '/openstack_instances',
            'instances_path': '/var/lib/instances',
        }
    """
    return {
        'server': _get_value_from_application(
            default_value=app_constants.NFS_DEFAULT_SERVER,
            chart_name=app_constants.HELM_CHART_NOVA,
            override_name=app_constants.NFS_SERVER_OVERRIDE),
        'path': _get_value_from_application(
            default_value=app_constants.NFS_DEFAULT_PATH,
            chart_name=app_constants.HELM_CHART_NOVA,
            override_name=app_constants.NFS_PATH_OVERRIDE),
        'instances_path': _get_value_from_application(
            default_value=app_constants.NFS_DEFAULT_MOUNT_POINT,
            chart_name=app_constants.HELM_CHART_NOVA,
            override_name=app_constants.NFS_MOUNT_POINT_OVERRIDE),
        'enabled': _get_value_from_application(
            default_value=app_constants.NFS_DEFAULT_ENABLED,
            chart_name=app_constants.HELM_CHART_NOVA,
            override_name=app_constants.NFS_ENABLED_OVERRIDE),
    }


def get_nova_pvc_instances_path() -> str:
    """Return Nova PVC instances_path from chart overrides."""
    return _get_value_from_application(
        default_value=app_constants.DEFAULT_NOVA_PVC_INSTANCES_PATH,
        chart_name=app_constants.HELM_CHART_NOVA,
        override_name=app_constants.OVERRIDE_NOVA_PVC_INSTANCES_PATH
    )


def get_nova_pvc_name() -> str:
    """Return Nova PVC name from chart overrides."""
    return _get_value_from_application(
        default_value=app_constants.DEFAULT_NOVA_PVC_NAME,
        chart_name=app_constants.HELM_CHART_NOVA,
        override_name=app_constants.OVERRIDE_NOVA_PVC_NAME
    )


def _recover_server(session, nova_url, server_id) -> bool:
    """Recover a single server via reset-state/stop/shelve/unshelve.

    Args:
        session: keystoneauth1 Session.
        nova_url: Nova compute endpoint URL.
        server_id: The server UUID.

    Returns:
        bool: True if all recovery steps succeeded.
    """
    action_url = f"{nova_url}/servers/{server_id}/action"
    retries = (app_constants.NOVA_SERVER_STATUS_TIMEOUT //
               app_constants.NOVA_SERVER_STATUS_INTERVAL)
    steps = [
        ({"os-resetState": {"state": "active"}},
         app_constants.NOVA_SERVER_ACTIVE),
        ({"os-stop": None},
         app_constants.NOVA_SERVER_SHUTOFF),
        ({"shelve": None},
         app_constants.NOVA_SERVER_SHELVED_OFFLOADED),
        ({"unshelve": None},
         app_constants.NOVA_SERVER_ACTIVE),
    ]
    for body, expected in steps:
        action = next(iter(body))
        LOG.info(f"VM recovery [{server_id}]: {action}")
        try:
            session.post(action_url, json=body)
        except Exception as e:
            LOG.error(f"VM recovery [{server_id}]: "
                      f"{action} failed: {e}")
            return False
        status = ""
        for _ in range(retries):
            try:
                resp = session.get(
                    f"{nova_url}/servers/{server_id}")
                status = resp.json().get(
                    'server', {}).get('status', '')
                if status == expected:
                    break
                if (expected == app_constants.NOVA_SERVER_SHUTOFF
                        and status == app_constants.NOVA_SERVER_ACTIVE):
                    LOG.info(f"VM recovery [{server_id}]: "
                             f"recovered (compute auto-resumed)")
                    return True
            except Exception:
                pass
            time.sleep(app_constants.NOVA_SERVER_STATUS_INTERVAL)
        else:
            LOG.error(f"VM recovery [{server_id}]: did not reach "
                      f"{expected} (last: {status})")
            return False
    return True


def is_vm_recovery_enabled() -> bool:
    """Check if automatic VM recovery is enabled via helm override.

    Returns:
        bool: True if vm_recovery.enabled is set to true in nova overrides.
    """
    return _get_value_from_application(
        default_value=False,
        chart_name=app_constants.HELM_CHART_NOVA,
        override_name=app_constants.NOVA_RECOVERY_ENABLED_OVERRIDE)


def is_nova_ephemeral_ceph_enabled() -> bool:
    """Check if Ceph RBD is the effective Nova ephemeral storage backend.

    Reads the Nova storage backend selections and priority list to
    determine whether ceph is the highest-priority enabled backend,
    and verifies that a Ceph storage backend is actually available
    on the system.

    Returns:
        bool: True if ceph is the effective ephemeral backend and
            a Ceph storage backend is available.
    """
    enabled_storage_backends = get_enabled_storage_backends_from_override(
        chart_name=app_constants.HELM_CHART_NOVA,
        override_name=app_constants.OVERRIDE_STORAGE_BACKENDS,
        default_storage_backends=app_constants.DEFAULT_NOVA_STORAGE_BACKEND_SELECT
    )
    storage_backends_priority_list = get_storage_backends_priority_list(
        app_constants.HELM_CHART_NOVA,
        app_constants.OVERRIDE_STORAGE_PRIORITY,
        app_constants.DEFAULT_NOVA_STORAGE_PRIORITY_LIST
    )
    ceph_selected = False
    for backend in storage_backends_priority_list:
        if backend in enabled_storage_backends:
            ceph_selected = (backend == app_constants.NOVA_CEPH_BACKEND_NAME)
            break

    if not ceph_selected:
        return False

    # Verify that a Ceph backend is actually deployed on the system.
    # Host-based Ceph has been removed; only Rook Ceph
    # is supported.
    rook_available, _ = is_ceph_backend_available(
        ceph_type=constants.SB_TYPE_CEPH_ROOK)

    return rook_available


def recover_error_servers(conductor_obj):
    """Recover all servers in ERROR state via reset-state/stop/shelve/unshelve.

    Spawns a background thread to avoid blocking the post_apply hook.
    Only runs if vm_recovery.enabled is set to true in nova helm overrides.

    Args:
        conductor_obj: sysinv ConductorManager instance.
    """
    if not is_vm_recovery_enabled():
        return
    thread = threading.Thread(
        target=_recover_error_servers_worker,
        args=(conductor_obj,),
        daemon=True)
    thread.start()


def _recover_error_servers_worker(conductor_obj):
    """Background worker that detects and recovers VMs in ERROR state."""
    from concurrent.futures import ThreadPoolExecutor

    # Build internal K8s service URLs (same pattern as
    # OpenstackBaseHelm._get_service_default_dns_name).
    keystone_host = "{}.{}.svc.{}".format(
        app_constants.KEYSTONE_API_K8S_SERVICE,
        app_constants.HELM_NS_OPENSTACK,
        constants.DEFAULT_DNS_SERVICE_DOMAIN)
    nova_host = "{}.{}.svc.{}".format(
        app_constants.NOVA_API_K8S_SERVICE,
        app_constants.HELM_NS_OPENSTACK,
        constants.DEFAULT_DNS_SERVICE_DOMAIN)
    keystone_url = "http://{}:{}/v3".format(
        keystone_host, app_constants.KEYSTONE_API_K8S_PORT)
    nova_url = "http://{}:{}/v2.1".format(
        nova_host, app_constants.NOVA_API_K8S_PORT)

    # Create session authenticated directly against the OpenStack Keystone
    # K8s service, bypassing the platform haproxy.
    service_config = 'OPENSTACK_KEYSTONE_AUTHTOKEN'
    try:
        auth = ks_v3.Password(
            auth_url=keystone_url,
            username=cfg.CONF[service_config].username,
            password=conductor_obj._openstack._get_keystone_password(
                service_config),
            user_domain_name=cfg.CONF[service_config].user_domain_name,
            project_name=cfg.CONF[service_config].project_name,
            project_domain_name=cfg.CONF[service_config].
            project_domain_name)
        session = ks_session.Session(auth=auth,
                                     timeout=app_constants.NOVA_SESSION_TIMEOUT)
    except Exception as e:
        LOG.error(f"VM recovery: failed to create session: {e}")
        return

    # Wait for Nova API to become responsive.
    retries = (app_constants.NOVA_SERVER_STATUS_TIMEOUT //
               app_constants.NOVA_SERVER_STATUS_INTERVAL)
    for attempt in range(retries):
        try:
            session.get(f"{nova_url}/servers?limit=1")
            break
        except Exception:
            if attempt < retries - 1:
                time.sleep(app_constants.NOVA_SERVER_STATUS_INTERVAL)
    else:
        LOG.error("VM recovery: Nova endpoint not available, skipping")
        return

    try:
        resp = session.get(
            f"{nova_url}/servers/detail?all_tenants=1"
            f"&status={app_constants.NOVA_SERVER_ERROR}")
        error_servers = resp.json().get('servers', [])
    except Exception as e:
        LOG.error(f"VM recovery: failed to list error servers: {e}")
        return

    if not error_servers:
        LOG.info("No servers in ERROR state, skipping VM recovery")
        return

    LOG.warning(f"Found {len(error_servers)} server(s) in ERROR state")

    def _do_recover(server):
        server_id = server['id']
        try:
            LOG.info(f"Recovering server {server_id}")
            if _recover_server(session, nova_url, server_id):
                LOG.info(f"Server {server_id} recovered successfully")
            else:
                LOG.error(f"Server {server_id} recovery failed")
        except Exception as e:
            LOG.error(f"Unexpected error recovering server "
                      f"{server_id}: {e}")

    max_workers = min(
        _get_value_from_application(
            default_value=app_constants.NOVA_RECOVERY_MAX_WORKERS,
            chart_name=app_constants.HELM_CHART_NOVA,
            override_name=app_constants.NOVA_RECOVERY_MAX_WORKERS_OVERRIDE),
        len(error_servers))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        executor.map(_do_recover, error_servers)


def get_backend_protocol(name: str):
    """Resolve a storage backend name to its storage protocol.

    For strict backends, uses the STRICT_BACKEND_TO_PROTOCOL mapping.
    For ESB backends, looks up the protocol field in backends_conf
    from the Cinder chart overrides.

    Args:
        name: Backend name (e.g., "netapp-iscsi", "dell-powerstore-iscsi")

    Returns:
        Protocol string ("iscsi", "fcp", "nfs", "rbd", "local") or None
        if the backend cannot be resolved.
    """
    protocol = app_constants.STRICT_BACKEND_TO_PROTOCOL.get(name)
    if protocol:
        return protocol

    entry = get_backends_conf().get(name)
    return entry.get("protocol") if entry else None


def is_aodh_rest_notifier_tls_enabled() -> bool:
    """Checks wheter a custom certificate should be used when the Aodh notifier
    performs the host verification of webhook HTTPS endpoints.
    """
    host_cert = _get_value_from_application(
        default_value=app_constants.AODH_REST_NOTIFIER_CA_CERT_DEFAULT_PATH,
        chart_name=app_constants.HELM_CHART_AODH,
        override_name=app_constants.AODH_REST_NOTIFIER_CA_CERT_TLS_OVERRIDE
    )

    kube = kubernetes.KubeOperator()
    secret_name = app_constants.AODH_REST_NOTIFIER_CA_CERT_SECRET_NAME
    namespace = app_constants.HELM_NS_OPENSTACK
    secret_available = False
    try:
        secret_available = bool(
            kube.kube_get_secret(secret_name, namespace))
    except Exception as e:
        LOG.error(
            f"Failed looking up Aodh notifier secret {secret_name} in namespace {namespace}: {e}"
        )

    return (host_cert and os.path.isfile(host_cert)) or secret_available


def create_aodh_rest_notifier_ca_cert_secret(kube):
    """Manages the creation and update of the holder secret of Aodh rest notifier
    certificate used for host verification.
    """
    host_cert = _get_value_from_application(
        default_value=app_constants.AODH_REST_NOTIFIER_CA_CERT_DEFAULT_PATH,
        chart_name=app_constants.HELM_CHART_AODH,
        override_name=app_constants.AODH_REST_NOTIFIER_CA_CERT_TLS_OVERRIDE
    )

    create_host_ca_cert_secret(kube, host_cert,
                               app_constants.AODH_REST_NOTIFIER_CA_CERT_SECRET_NAME,
                               app_constants.AODH_REST_NOTIFIER_CA_CERT_SECRET_KEY)


def delete_aodh_rest_notifier_ca_cert_secret():
    """Will delete the secret holding the custom certificate used by
    Aodh rest notifier for host verification according to app lifecycle.
    """
    namespace = app_constants.HELM_NS_OPENSTACK
    secret_name = app_constants.AODH_REST_NOTIFIER_CA_CERT_SECRET_NAME

    kube = kubernetes.KubeOperator()

    try:
        secret = kube.kube_get_secret(secret_name, namespace)
        if secret:
            kube.kube_delete_secret(secret_name, namespace)
            LOG.info(f"Secret {secret_name} deleted from {namespace} namespace")
        else:
            LOG.info(f"Aodh rest notifier CA certificate secret {secret_name} "
                     f"is not present in {namespace} namespace. "
                     f"Skipping deletion.")
    except Exception as e:
        LOG.error(f"Error deleting rest notifier CA certificate secret: {e}")


def _resolve_glance_pvc_requirement() -> dict:
    """Build the Glance StorageClass resolution requirement, if applicable.

    Glance requires a PVC-backed StorageClass only when its
    volume_storage_class_priority resolves to the ``pvc`` Glance backend (i.e.
    the highest-priority available backend maps to GLANCE_BACKEND_PVC). When
    Glance resolves to ``rbd`` (Ceph) or ``cinder``, no PVC is required.

    The ``pvc`` meta-entry in the priority list triggers a secondary
    resolution via storage_conf.pvc.storage_class_priority (Glance-owned).
    When ``pvc`` is the sole entry and resolution fails, a requirement with
    storage_class=None is returned so that the pre-apply check blocks
    deployment.

    Returns:
        dict|None: A requirement descriptor
            {'chart': <label>, 'pvc_name': <name>,
             'priority_list': [...], 'storage_class': <str|None>}
            or None when Glance does not require a PVC in the current config.
    """
    priority_list = get_storage_backends_priority_list(
        app_constants.HELM_CHART_GLANCE,
        app_constants.OVERRIDE_STORAGE_PRIORITY,
        app_constants.DEFAULT_IMAGE_PRIORITY_LIST,
    )
    available_backends = get_available_volume_backends(
        chart_name=app_constants.HELM_CHART_GLANCE
    )
    available_backends[app_constants.GLANCE_BACKEND_CINDER] = \
        app_constants.GLANCE_BACKEND_CINDER

    for backend in priority_list:
        if backend == app_constants.GLANCE_BACKEND_PVC:
            # Generic PVC meta-entry: resolve via Glance-owned
            # storage_conf.pvc.storage_class_priority.
            pvc_storage_class = _resolve_glance_pvc_storage_class()
            if pvc_storage_class:
                return {
                    'chart': f"{app_constants.HELM_CHART_GLANCE} (PVC image store)",
                    'pvc_name': app_constants.GLANCE_PVC_NAME,
                    'priority_list': priority_list,
                    'storage_class': pvc_storage_class,
                }
            # Resolution failed. If 'pvc' is the only entry, return a
            # requirement with None to trigger the fail-fast check.
            if len(priority_list) == 1:
                pvc_priority = get_storage_backends_priority_list(
                    app_constants.HELM_CHART_GLANCE,
                    app_constants.OVERRIDE_GLANCE_PVC_STORAGE_PRIORITY,
                    app_constants.DEFAULT_GLANCE_PVC_PRIORITY_LIST,
                )
                return {
                    'chart': f"{app_constants.HELM_CHART_GLANCE} (PVC image store)",
                    'pvc_name': app_constants.GLANCE_PVC_NAME,
                    'priority_list': pvc_priority,
                    'storage_class': None,
                }
            # Alternatives follow — fall through to next entry.
            continue

        storage_class = available_backends.get(backend)
        if not storage_class:
            continue
        glance_backend = app_constants.VOLUME_BACKEND_TO_GLANCE_BACKEND.get(backend)
        if glance_backend == app_constants.GLANCE_BACKEND_PVC:
            return {
                'chart': f"{app_constants.HELM_CHART_GLANCE} (PVC image store)",
                'pvc_name': app_constants.GLANCE_PVC_NAME,
                'priority_list': priority_list,
                'storage_class': storage_class,
            }
        # First available backend is not PVC-backed (rbd/cinder): no PVC needed.
        return None
    return None


def _resolve_glance_pvc_storage_class():
    """Resolve the StorageClass for the Glance generic PVC backend.

    Reads storage_conf.pvc.storage_class_priority (Glance-owned list)
    and resolves each entry to its k8s_storage_class via
    get_available_volume_backends(), keyed by backend name. Falls back
    to ESB backends_conf for non-strict entries.

    Returns:
        str | None: The resolved StorageClass name, or None if no backend
            in the priority list resolves.
    """
    pvc_available_backends = get_available_volume_backends(
        chart_name=app_constants.HELM_CHART_GLANCE,
        override_name=app_constants.OVERRIDE_GLANCE_PVC_STORAGE_BACKENDS,
    )
    pvc_priority_list = get_storage_backends_priority_list(
        app_constants.HELM_CHART_GLANCE,
        app_constants.OVERRIDE_GLANCE_PVC_STORAGE_PRIORITY,
        app_constants.DEFAULT_GLANCE_PVC_PRIORITY_LIST,
    )
    cinder_backends_conf = get_backends_conf()

    for priority in pvc_priority_list:
        backend_storage_class = pvc_available_backends.get(priority)
        if not backend_storage_class and not is_strict_backend(priority):
            backend_conf_entry = cinder_backends_conf.get(priority, {})
            k8s_storage_class = backend_conf_entry.get('k8s_storage_class')
            if isinstance(k8s_storage_class, str) \
                    and k8s_storage_class.lower() != 'none':
                backend_storage_class = k8s_storage_class
        if backend_storage_class:
            return backend_storage_class

    return None


def _resolve_nova_pvc_requirement() -> dict:
    """Build the Nova ephemeral StorageClass resolution requirement, if applicable.

    Nova requires a PVC-backed StorageClass only when
    storage_conf.volume_storage_class_priority resolves to the ``pvc`` backend.
    Mirrors OpenstackBaseHelm._resolve_nova_pvc_overrides() selection logic.

    Returns:
        dict|None: A requirement descriptor or None when Nova does not require
            a PVC in the current config.
    """
    enabled_storage_backends = get_enabled_storage_backends_from_override(
        chart_name=app_constants.HELM_CHART_NOVA,
        override_name=app_constants.OVERRIDE_STORAGE_BACKENDS,
        default_storage_backends=app_constants.DEFAULT_NOVA_STORAGE_BACKEND_SELECT,
    )
    storage_backends_priority_list = get_storage_backends_priority_list(
        app_constants.HELM_CHART_NOVA,
        app_constants.OVERRIDE_STORAGE_PRIORITY,
        app_constants.DEFAULT_NOVA_STORAGE_PRIORITY_LIST,
    )
    pvc_backend_selected = False
    for backend in storage_backends_priority_list:
        if backend in enabled_storage_backends:
            pvc_backend_selected = (backend == app_constants.PVC_BACKEND_NAME)
            break

    if not pvc_backend_selected:
        return None

    pvc_available_backend = get_available_volume_backends(
        app_constants.HELM_CHART_NOVA,
        app_constants.OVERRIDE_NOVA_PVC_STORAGE_BACKENDS,
    )
    pvc_priority_list = get_storage_backends_priority_list(
        app_constants.HELM_CHART_NOVA,
        app_constants.OVERRIDE_NOVA_PVC_STORAGE_PRIORITY,
        app_constants.DEFAULT_NOVA_PVC_PRIORITY_LIST,
    )
    return {
        'chart': f"{app_constants.HELM_CHART_NOVA} (ephemeral PVC)",
        'pvc_name': get_nova_pvc_name(),
        'priority_list': pvc_priority_list,
        'storage_class': resolve_backend_storage_class(
            pvc_priority_list, pvc_available_backend),
    }


def _resolve_cinder_backup_requirement() -> dict:
    """Build the Cinder backup StorageClass resolution requirement, if applicable.

    Cinder backup requires a PVC only when the highest-priority available backup
    backend uses the Posix backup driver (protocol iscsi/fcp, including strict
    netapp-iscsi/netapp-fc). NFS backups use a backup_share and Ceph/RBD backups
    use the RBD driver — neither needs a PVC-backed StorageClass.

    Returns:
        dict|None: A requirement descriptor or None when Cinder backup does not
            require a PVC in the current config.
    """
    backup_priority_list = get_storage_backup_priority_list(
        app_constants.HELM_CHART_CINDER)
    available_backends = get_available_volume_backends(
        chart_name=app_constants.HELM_CHART_CINDER)
    backends_conf = get_backends_conf(app_constants.HELM_CHART_CINDER)

    for backend in backup_priority_list:
        if is_strict_backend(backend):
            available = bool(available_backends.get(backend))
        else:
            conf_entry = backends_conf.get(backend)
            available = (
                backend in available_backends
                and bool(conf_entry)
                and conf_entry.get('protocol', '') in app_constants.VALID_ESB_PROTOCOLS
            )
        if not available:
            continue

        protocol = get_backend_protocol(backend)
        if protocol in ('iscsi', 'fcp'):
            # Posix backup driver requires a PVC. For an ESB iscsi/fcp backend
            # with k8s_storage_class: none the StorageClass value is empty, so
            # resolution fails here and apply is blocked with a clear error.
            return {
                'chart': f"{app_constants.HELM_CHART_CINDER} (backup)",
                'pvc_name': app_constants.CINDER_BACKUP_PVC_NAME,
                'priority_list': backup_priority_list,
                'storage_class': available_backends.get(backend) or None,
            }
        # First available backup backend is not PVC-backed: no PVC required.
        return None
    return None


def get_pvc_storageclass_requirements() -> list:
    """Build the list of PVC StorageClass resolution requirements.

    Determines, for the current application configuration, every chart that
    requires a PVC-backed Kubernetes StorageClass and resolves the StorageClass
    from its configured priority list.

    Per-chart PVC-required logic (HLD Section 5.1):
        - MariaDB / RabbitMQ: always.
        - Glance: only when its volume_storage_class_priority resolves to pvc.
        - Nova ephemeral: only when storage_conf.volume_storage_class_priority
          resolves to pvc.
        - Cinder backup: only when the backup priority list resolves to a
          PVC-backed (Posix driver) backend.

    Returns:
        list[dict]: Each entry is
            {'chart': <label>, 'pvc_name': <name>, 'priority_list': [...],
             'storage_class': <str|None>}.
            A ``storage_class`` of None means the priority list did not resolve
            to any available backend.
    """
    requirements = [
        {
            'chart': app_constants.HELM_CHART_MARIADB,
            'pvc_name': app_constants.MARIADB_PVC_NAME,
            'priority_list': get_storage_backends_priority_list(
                app_constants.HELM_CHART_MARIADB),
            'storage_class': None,
        },
        {
            'chart': app_constants.HELM_CHART_RABBITMQ,
            'pvc_name': app_constants.RABBITMQ_PVC_NAME,
            'priority_list': get_storage_backends_priority_list(
                app_constants.HELM_CHART_RABBITMQ),
            'storage_class': None,
        },
    ]
    for req in requirements:
        req['storage_class'] = resolve_backend_storage_class(
            req['priority_list'],
            get_available_volume_backends(chart_name=req['chart']),
        )

    for resolver in (
        _resolve_glance_pvc_requirement,
        _resolve_nova_pvc_requirement,
        _resolve_cinder_backup_requirement,
    ):
        requirement = resolver()
        if requirement is not None:
            requirements.append(requirement)

    return requirements


def get_pvc_storageclass_immutability_requirements() -> list:
    """Return desired StorageClasses for application-managed PVCs."""
    requirements = get_pvc_storageclass_requirements()
    backup_pvc = app_constants.CINDER_BACKUP_PVC_NAME

    if not any(req['pvc_name'] == backup_pvc for req in requirements):
        requirements.append({
            'chart': f"{app_constants.HELM_CHART_CINDER} (backup)",
            'pvc_name': backup_pvc,
            'priority_list': get_storage_backup_priority_list(
                app_constants.HELM_CHART_CINDER),
            'storage_class': None,
        })

    return requirements


def get_platform_app_status(app_name):
    """
    Retrieves the status of a given platform app.

    Params:
        app_name: app name to look up.

    Returns:
        The app status from a known list of states (e.g. `constants.APP_APPLY_IN_PROGRESS`).
        The associated `constants.APP_NOT_PRESENT` value is returned if the app is not found.
        A `None` value is returned when there's any error looking up the given app by name.
    """
    db = dbapi.get_instance()

    app_status = None
    try:
        app = db.kube_app_get(app_name)
        app_status = app.status
    except exception.KubeAppNotFound:
        app_status = constants.APP_NOT_PRESENT
    except Exception as e:
        LOG.error(f'failed to determine status of platform app {app_name}: {e}')
    return app_status


def is_platform_app_available(app_name, available_states=None):
    """
    Verifies that a given platform app is available matching `available_states`.

    Params:
        app_name (str): app name to look up.
        available_states (list): list of app states to consider
        when None these default to: `[
                constants.APP_APPLY_SUCCESS,
                constants.APP_APPLY_IN_PROGRESS,
            ]`

    Returns:
        bool -- Wheter a platform app was found in any of given states.
        The value is False when either the app cannot be found or the
        lookup fails for any other reason.
    """
    if available_states is None:
        available_states = [
            constants.APP_APPLY_SUCCESS,
            constants.APP_APPLY_IN_PROGRESS,
        ]
    return get_platform_app_status(app_name) in available_states


def is_watcher_enabled(app_name=app_constants.HELM_APP_OPENSTACK) -> bool:
    """Decide whether Watcher is deployed on this system.

    This is the single Watcher enablement gate. WatcherHelm returns it
    from _is_enabled to keep or remove the Watcher HelmRelease. NovaHelm
    and CeilometerHelm read it so that the settings they carry only for
    Watcher apply only while Watcher is deployed.

    The checks run in a fixed order and each one can only close the
    gate:

    1. System Controller: always enabled, before anything else, so
       that "application-upload --images" includes the Watcher images
       for subclouds. The application-level flag is not read.
    2. Application-level flag: an operator OFF stops here. An operator
       ON does not override the checks below; the flag cannot
       distinguish an explicit ON from the default.
    3. At least WATCHER_MIN_COMPUTE_HOSTS openstack-compute-node
       labelled hosts, counted with no host-state filter, so locking a
       host for maintenance does not uninstall Watcher.
    4. The platform Prometheus application is available, as it is
       Watcher's only datasource. This is re-evaluated only when the
       application is applied or reapplied.

    Args:
        app_name (str): Name of the application. Any name ending in
            "openstack" resolves to the installed OpenStack application.

    Returns:
        bool: True if Watcher is deployed, False otherwise.
    """
    if is_central_cloud():
        return True

    db = dbapi.get_instance()
    if not cutils.is_chart_enabled(db, app_name,
                                   app_constants.HELM_CHART_WATCHER,
                                   app_constants.HELM_NS_OPENSTACK):
        LOG.info("Watcher is disabled at the application level")
        return False

    num_computes = int(db.count_hosts_by_label(
        helm_common.LABEL_COMPUTE_LABEL))
    if num_computes < app_constants.WATCHER_MIN_COMPUTE_HOSTS:
        LOG.info("Watcher is not deployed: %d host(s) labelled %s, "
                 "at least %d required to rebalance",
                 num_computes, helm_common.LABEL_COMPUTE_LABEL,
                 app_constants.WATCHER_MIN_COMPUTE_HOSTS)
        return False

    if not is_platform_app_available(
            app_constants.PROMETHEUS_PLATFORM_APP_NAME):
        LOG.info("Watcher is not deployed: platform application %s is "
                 "not available; reapply the application after "
                 "applying it",
                 app_constants.PROMETHEUS_PLATFORM_APP_NAME)
        return False

    return True
