#
# Copyright (c) 2019-2026 Wind River Systems, Inc.
#
# SPDX-License-Identifier: Apache-2.0
#

import enum

from sysinv.common import constants


HELM_APP_OPENSTACK = constants.HELM_APP_OPENSTACK
HELM_NS_OPENSTACK = 'openstack'

HELM_OVERRIDE_GROUP_SYSTEM = 'system_overrides'
HELM_OVERRIDE_GROUP_USER = 'user_overrides'

# Helm: Supported charts:
# These values match the names in the chart package's Chart.yaml
HELM_CHART_AODH = 'aodh'
HELM_CHART_BARBICAN = 'barbican'
HELM_CHART_CEILOMETER = 'ceilometer'
HELM_CHART_CINDER = 'cinder'
HELM_CHART_CLIENTS = 'clients'
HELM_CHART_FM_REST_API = 'fm-rest-api'
HELM_CHART_GARBD = 'garbd'
HELM_CHART_GLANCE = 'glance'
HELM_CHART_GNOCCHI = 'gnocchi'
HELM_CHART_HEAT = 'heat'
HELM_CHART_HELM_TOOLKIT = 'openstack-helm-toolkit'
HELM_CHART_HORIZON = 'horizon'
HELM_CHART_INGRESS = 'ingress-nginx-openstack'
HELM_CHART_IRONIC = 'ironic'
HELM_CHART_KEYSTONE = 'keystone'
HELM_CHART_KEYSTONE_API_PROXY = 'keystone-api-proxy'
HELM_CHART_LIBVIRT = 'libvirt'
HELM_CHART_MAGNUM = 'magnum'
HELM_CHART_MARIADB = 'mariadb'
HELM_CHART_MASAKARI = 'masakari'
HELM_CHART_MEMCACHED = 'memcached'
HELM_CHART_NEUTRON = 'neutron'
HELM_CHART_NGINX_PORTS_CONTROL = "nginx-ports-control"
HELM_CHART_NOVA = 'nova'
HELM_CHART_NOVA_API_PROXY = 'nova-api-proxy'
HELM_CHART_PCI_IRQ_AFFINITY_AGENT = 'pci-irq-affinity-agent'
HELM_CHART_PROMETHEUS_OPENSTACK_EXPORTER = 'prometheus-openstack-exporter'
HELM_CHART_OPENVSWITCH = 'openvswitch'
HELM_CHART_PLACEMENT = 'placement'
HELM_CHART_RABBITMQ = 'rabbitmq'
HELM_CHART_SWIFT = 'ceph-rgw'
HELM_CHART_WATCHER = 'watcher'
HELM_CHART_DCDBSYNC = 'dcdbsync'

# Helm Release constants
FLUXCD_HELMRELEASE_AODH = 'aodh'
FLUXCD_HELMRELEASE_BARBICAN = 'barbican'
FLUXCD_HELMRELEASE_CEILOMETER = 'ceilometer'
FLUXCD_HELMRELEASE_CINDER = 'cinder'
FLUXCD_HELMRELEASE_CLIENTS = 'clients'
FLUXCD_HELMRELEASE_FM_REST_API = 'fm-rest-api'
FLUXCD_HELMRELEASE_GARBD = 'garbd'
FLUXCD_HELMRELEASE_GLANCE = 'glance'
FLUXCD_HELMRELEASE_GNOCCHI = 'gnocchi'
FLUXCD_HELMRELEASE_HEAT = 'heat'
FLUXCD_HELMRELEASE_HELM_TOOLKIT = 'openstack-helm-toolkit'
FLUXCD_HELMRELEASE_HORIZON = 'horizon'
FLUXCD_HELMRELEASE_INGRESS = 'ingress-nginx-openstack'
FLUXCD_HELMRELEASE_IRONIC = 'ironic'
FLUXCD_HELMRELEASE_KEYSTONE = 'keystone'
FLUXCD_HELMRELEASE_KEYSTONE_API_PROXY = 'keystone-api-proxy'
FLUXCD_HELMRELEASE_LIBVIRT = 'libvirt'
FLUXCD_HELMRELEASE_MAGNUM = 'magnum'
FLUXCD_HELMRELEASE_MARIADB = 'mariadb'
FLUXCD_HELMRELEASE_MASAKARI = 'masakari'
FLUXCD_HELMRELEASE_MEMCACHED = 'memcached'
FLUXCD_HELMRELEASE_NEUTRON = 'neutron'
FLUXCD_HELMRELEASE_NGINX_PORTS_CONTROL = "nginx-ports-control"
FLUXCD_HELMRELEASE_NOVA = 'nova'
FLUXCD_HELMRELEASE_NOVA_API_PROXY = 'nova-api-proxy'
FLUXCD_HELMRELEASE_PCI_IRQ_AFFINITY_AGENT = 'pci-irq-affinity-agent'
FLUXCD_HELMRELEASE_PROMETHEUS_OPENSTACK_EXPORTER = 'prometheus-openstack-exporter'
FLUXCD_HELMRELEASE_OPENVSWITCH = 'openvswitch'
FLUXCD_HELMRELEASE_PLACEMENT = 'placement'
FLUXCD_HELMRELEASE_RABBITMQ = 'rabbitmq'
FLUXCD_HELMRELEASE_SWIFT = 'ceph-rgw'
FLUXCD_HELMRELEASE_WATCHER = 'watcher'
FLUXCD_HELMRELEASE_DCDBSYNC = 'dcdbsync'

# Nova PCI Alias types and names
# NOTE: Generic GPU and QAT definitions reside in sysinv/common/constants.py
# and are required by sysinv-agent and puppet for PCI devices inventory.
NOVA_PCI_ALIAS_DEVICE_TYPE_PCI = "type-PCI"
NOVA_PCI_ALIAS_DEVICE_TYPE_PF = "type-PF"
NOVA_PCI_ALIAS_DEVICE_TYPE_VF = "type-VF"
NOVA_PCI_ALIAS_GPU_MATROX_VENDOR = "102b"
NOVA_PCI_ALIAS_GPU_MATROX_G200E_DEVICE = "0522"
NOVA_PCI_ALIAS_GPU_MATROX_G200E_NAME = "matrox-g200e"
NOVA_PCI_ALIAS_GPU_NVIDIA_VENDOR = "10de"
NOVA_PCI_ALIAS_GPU_NVIDIA_TESLA_M60_DEVICE = "13f2"
NOVA_PCI_ALIAS_GPU_NVIDIA_TESLA_M60_NAME = "nvidia-tesla-m60"
NOVA_PCI_ALIAS_GPU_NVIDIA_TESLA_P40_DEVICE = "1b38"
NOVA_PCI_ALIAS_GPU_NVIDIA_TESLA_P40_NAME = "nvidia-tesla-p40"
NOVA_PCI_ALIAS_GPU_NVIDIA_TESLA_T4_PF_DEVICE = "1eb8"
NOVA_PCI_ALIAS_GPU_NVIDIA_TESLA_T4_PF_NAME = "nvidia-tesla-t4-pf"

# Ceph constants
HELM_APP_ROOK_CEPH = constants.HELM_APP_ROOK_CEPH
HELM_NS_ROOK_CEPH = 'rook-ceph'

CEPH_BACKEND_NAME = constants.SB_TYPE_CEPH

CEPH_ROOK_BACKEND_NAME = constants.SB_DEFAULT_NAMES[constants.SB_TYPE_CEPH_ROOK]
CEPH_ROOK_MANAGER_APP = 'rook-ceph-mgr'
CEPH_ROOK_POLL_CRUSH_RULE = 'kube-rbd'
CEPH_ROOK_RBD_SECRET_NAME = 'rook-csi-rbd-provisioner'
CEPH_ROOK_RBD_DRIVER = 'rook-ceph.rbd.csi.ceph.com'

CEPH_RBD_SNAPSHOT_PREFIX = 'rbd-snap-'

CEPH_RBD_POOL_USER_CINDER = "cinder"
CEPH_RBD_POOL_USER_GLANCE = 'images'

CEPH_POOL_IMAGES_NAME = constants.CEPH_POOL_IMAGES_NAME
CEPH_POOL_IMAGES_CHUNK_SIZE = 256

CEPH_POOL_EPHEMERAL_NAME = constants.CEPH_POOL_EPHEMERAL_NAME
CEPH_POOL_EPHEMERAL_CHUNK_SIZE = 0

CEPH_POOL_VOLUMES_NAME = constants.CEPH_POOL_VOLUMES_NAME
CEPH_POOL_VOLUMES_APP_NAME = 'cinder-volumes'
CEPH_POOL_VOLUMES_CHUNK_SIZE = 512

CEPH_POOL_BACKUP_NAME = 'backup'
CEPH_POOL_BACKUP_APP_NAME = 'cinder-backup'
CEPH_POOL_BACKUP_CHUNK_SIZE = 256

# Rook ceph constants
ROOK_CEPH_POOL_CINDER_VOLUME_CHUNK_SIZE = 0
ROOK_CEPH_POOL_CINDER_BACKUP_CHUNK_SIZE = 0
ROOK_CEPH_POOL_GLANCE_CHUNK_SIZE = 0
ROOK_CEPH_POOL_NOVA_RBD_CHUNK_SIZE = 0

# Keystone version used as the default value when getting service name and type
KEYSTONE_CURRENT_VERSION = 'v3'

# Cinder definitions
CINDER_STATE_PATH = "/var/lib/cinder"
OVERRIDE_CINDER_STATE_PATH = "cinder.DEFAULT.state_path"
# Cinder version used as the default value when getting service name and type
CINDER_CURRENT_VERSION = 'v3'

CLIENTS_VOLUME_NAME = "clients-working-directory"
CLIENTS_WORKING_DIR = "/var/opt/openstack"
CLIENTS_WORKING_DIR_GROUP = "openstack"
CLIENTS_WORKING_DIR_USER = "sysadmin"

# NetApp definitions
NETAPP_CONTROLLER_LABEL = "controller.csi.trident.netapp.io"
NETAPP_MAIN_CONTAINER_NAME = "trident-main"
NETAPP_STORAGECLASS_PROVISIONER = "csi.trident.netapp.io"
NETAPP_NFS_BACKEND_NAME = 'netapp-nfs'
NETAPP_ISCSI_BACKEND_NAME = 'netapp-iscsi'
NETAPP_FC_BACKEND_NAME = 'netapp-fc'
BACKEND_DEFAULT_BACKEND_NAME = "ceph"
BACKEND_TYPE_NETAPP_NFS = "ontap-nas"
BACKEND_TYPE_NETAPP_ISCSI = "ontap-san"
BACKEND_TYPE_NETAPP_FC = "ontap-san"
NFS_NAS_TYPE = "nfs"
NETAPP_ISCSI_SAN_TYPE = "iscsi"
NETAPP_FC_SAN_TYPE = "fcp"
NFS_OPENSTACK_PROTOCOL = "nfs"
NETAPP_ISCSI_OPENSTACK_PROTOCOL = "iscsi"
NETAPP_FC_OPENSTACK_PROTOCOL = "fc"
NETAPP_SAN_POOL_PATTERN = ".*_openstack_volumes$"
NETAPP_SUPPORTED_BACKENDS = [
    NETAPP_NFS_BACKEND_NAME,
    NETAPP_ISCSI_BACKEND_NAME,
    NETAPP_FC_BACKEND_NAME
]

# Reserved storage class names that cannot be used by user-defined (ESB)
# backends in storage_conf.backends_conf. The set may grow over time.
RESERVED_STORAGE_CLASS_NAMES = frozenset([
    NETAPP_NFS_BACKEND_NAME,
    NETAPP_ISCSI_BACKEND_NAME,
    NETAPP_FC_BACKEND_NAME,
])

# Strict (or "native") backend names
# These are the backends with built-in discovery and configuration logic.
# Any backend name NOT in this set is considered an Extended Storage Backend (ESB).
STRICT_BACKEND_NAMES = {
    CEPH_BACKEND_NAME,
    NETAPP_NFS_BACKEND_NAME,
    NETAPP_ISCSI_BACKEND_NAME,
    NETAPP_FC_BACKEND_NAME,
}

NETAPP_BACKEND_TO_OPENSTACK_PROTOCOL = {
    NETAPP_NFS_BACKEND_NAME: NFS_OPENSTACK_PROTOCOL,
    NETAPP_ISCSI_BACKEND_NAME: NETAPP_ISCSI_OPENSTACK_PROTOCOL,
    NETAPP_FC_BACKEND_NAME: NETAPP_FC_OPENSTACK_PROTOCOL,
}

# Strict-backend → storage protocol mapping.
# Used by _get_protocol_pod_config() to resolve strict backend names
# to their underlying storage protocol for pod security context decisions.
STRICT_BACKEND_TO_PROTOCOL = {
    CEPH_BACKEND_NAME: "rbd",
    NETAPP_NFS_BACKEND_NAME: "nfs",
    NETAPP_ISCSI_BACKEND_NAME: "iscsi",
    NETAPP_FC_BACKEND_NAME: "fcp",
}

NETAPP_BACKEND_TO_TYPE = {
    NETAPP_NFS_BACKEND_NAME: BACKEND_TYPE_NETAPP_NFS,
    NETAPP_ISCSI_BACKEND_NAME: BACKEND_TYPE_NETAPP_ISCSI,
    NETAPP_FC_BACKEND_NAME: BACKEND_TYPE_NETAPP_FC,
}
NETAPP_BACKEND_TO_SAN_TYPE = {
    NETAPP_ISCSI_BACKEND_NAME: NETAPP_ISCSI_SAN_TYPE,
    NETAPP_FC_BACKEND_NAME: NETAPP_FC_SAN_TYPE,
}
NFS_DEFAULT_SERVER = "127.0.0.1"
NFS_SERVER_OVERRIDE = "storage_conf.nfs_shares.server"
NFS_DEFAULT_PATH = "/openstack_instances"
NFS_PATH_OVERRIDE = "storage_conf.nfs_shares.path"
NFS_DEFAULT_MOUNT_POINT = "/var/lib/instances"
NFS_MOUNT_POINT_OVERRIDE = "conf.nova.DEFAULT.instances_path"
NFS_DEFAULT_ENABLED = False
NFS_ENABLED_OVERRIDE = "storage_conf.nfs_shares.enabled"
NFS_BACKEND_NAME = "nfs"
HOST_PATH_BACKEND_NAME = "host-path"
PVC_BACKEND_NAME = "pvc"
NOVA_CEPH_BACKEND_NAME = "ceph"

# PVC Names for StorageClass validation
MARIADB_PVC_NAME = "mysql-data-mariadb-server-0"
RABBITMQ_PVC_NAME = "rabbitmq-data-osh-openstack-rabbitmq-rabbitmq-0"
GLANCE_PVC_NAME = "glance-images"
CINDER_BACKUP_PVC_NAME = "cinder-backup"

# RabbitMQ broker pod selection (feature-flag enable runs against a broker).
RABBITMQ_SERVER_LABEL = "application=rabbitmq,component=server"
RABBITMQ_CONTAINER = "rabbitmq"

# NetApp Default and Placeholder Values
NETAPP_CINDER_VOLUME_DRIVER = "cinder.volume.drivers.netapp.common.NetAppDriver"
NETAPP_STORAGE_FAMILY = "ontap_cluster"
NETAPP_DEFAULT_SERVER_HOSTNAME = "127.0.0.1"
NETAPP_DEFAULT_SERVER_PORT = 443
NETAPP_DEFAULT_SERVER_TRANSPORT_TYPE = "https"
NETAPP_DEFAULT_LOGIN = "netapp-login"
NETAPP_DEFAULT_PASSWORD = "netapp-password"
NETAPP_DEFAULT_VSERVER = "netapp-vserver"
NETAPP_DEFAULT_NFS_SHARES = """127.0.0.1:/nfs_volume\n"""
NFS_SHARES_CONFIG = "/etc/cinder/nfs.shares"

ESB_NFS_SHARES_CONFIG_TEMPLATE = "/etc/cinder/nfs.shares_{}"
NFS_MOUNT_OPTIONS = "nolock"

# Storage TLS CA Certificate Configuration
STORAGE_TLS_DEFAULT_HOST_CERT = '/var/opt/openstack/certs/storage.pem'
STORAGE_TLS_DEFAULT_CONTAINER_CERT = ['/usr/lib/ssl/cert.pem']

OVERRIDE_STORAGE_TLS_HOST_CERT = 'storage_conf.tls.host_cert'
OVERRIDE_STORAGE_TLS_CONTAINER_CERT = 'storage_conf.tls.container_cert'
# Legacy NetApp override names are retained for deprecated storage_conf.netapp_tls fallback.
OVERRIDE_NETAPP_TLS_HOST_CERT = 'storage_conf.netapp_tls.host_cert'
OVERRIDE_NETAPP_TLS_CONTAINER_CERT = 'storage_conf.netapp_tls.container_cert'

# Storage CA Certificate Kubernetes Secret
STORAGE_CA_CERT_SECRET_NAME = "storage-ca-cert"
# Legacy NetApp secret names are retained for upgrade migration/removal compatibility.
NETAPP_CA_CERT_SECRET_NAME = "netapp-ca-cert"
STORAGE_CA_CERT_SECRET_KEY = "ca.crt"
NETAPP_CA_CERT_SECRET_KEY = STORAGE_CA_CERT_SECRET_KEY

# Backup drivers
CEPH_BACKUP_DRIVER = "cinder.backup.drivers.ceph.CephBackupDriver"
NFS_BACKUP_DRIVER = "cinder.backup.drivers.nfs.NFSBackupDriver"
NETAPP_ISCSI_BACKUP_DRIVER = "cinder.backup.drivers.posix.PosixBackupDriver"
NETAPP_FC_BACKUP_DRIVER = "cinder.backup.drivers.posix.PosixBackupDriver"

# Default mount point base used by file-based backup drivers (NFS, Posix)
# to mount the backup share. The cinder-backup container needs a writable
# volume here because it runs with a read-only root filesystem. This default
# is also set in cinder-static-overrides.yaml so the chart config and the
# emptyDir mount agree; the operator can override it via the Helm override
# key below.
CINDER_BACKUP_MOUNT_POINT_BASE = "/var/lib/cinder/backup_mount"
OVERRIDE_BACKUP_MOUNT_POINT_BASE = "conf.cinder.DEFAULT.backup_mount_point_base"

# Masakari Definitions
# The app owns one failover segment, stx-compute; the operator owns the rest
# and makes them with the openstack CLI. In the masakari user overrides only
# these two stx_compute keys are supported.
MASAKARI_SEGMENT_KEY = 'stx_compute'
MASAKARI_SEGMENT_USER_KEYS = ('enabled', 'exclude_hosts')
OVERRIDE_MASAKARI_EXCLUDE_HOSTS = \
    'bootstrap.structured.segments.stx_compute.exclude_hosts'

# Glance Definitions
GLANCE_BACKEND_RBD = 'rbd'
GLANCE_BACKEND_PVC = 'pvc'
GLANCE_BACKEND_CINDER = 'cinder'
GLANCE_DEFAULT_BACKEND = GLANCE_BACKEND_CINDER
GLANCE_IMAGE_STORE_RBD = 'rbd'
GLANCE_IMAGE_STORE_FILE = 'file'
GLANCE_IMAGE_STORE_CINDER = 'cinder'

VOLUME_BACKEND_TO_GLANCE_BACKEND = {
    CEPH_BACKEND_NAME: GLANCE_BACKEND_RBD,
    NETAPP_NFS_BACKEND_NAME: GLANCE_BACKEND_PVC,
    NETAPP_ISCSI_BACKEND_NAME: GLANCE_BACKEND_PVC,
    NETAPP_FC_BACKEND_NAME: GLANCE_BACKEND_PVC,
    GLANCE_BACKEND_CINDER: GLANCE_BACKEND_CINDER,
    GLANCE_BACKEND_PVC: GLANCE_BACKEND_PVC,
}

GLANCE_BACKEND_TO_IMAGE_STORE = {
    GLANCE_BACKEND_RBD: GLANCE_IMAGE_STORE_RBD,
    GLANCE_BACKEND_PVC: GLANCE_IMAGE_STORE_FILE,
    GLANCE_BACKEND_CINDER: GLANCE_IMAGE_STORE_CINDER,
}

# VM recovery
NOVA_SERVER_ACTIVE = "ACTIVE"
NOVA_SERVER_SHUTOFF = "SHUTOFF"
NOVA_SERVER_ERROR = "ERROR"
NOVA_SERVER_SHELVED_OFFLOADED = "SHELVED_OFFLOADED"
NOVA_SERVER_STATUS_TIMEOUT = 120
NOVA_SERVER_STATUS_INTERVAL = 5
NOVA_SESSION_TIMEOUT = 10
NOVA_RECOVERY_MAX_WORKERS = 4
NOVA_RECOVERY_ENABLED_OVERRIDE = "conf.vm_recovery.enabled"
NOVA_RECOVERY_MAX_WORKERS_OVERRIDE = "conf.vm_recovery.max_workers"
NOVA_API_K8S_SERVICE = "nova-api"
NOVA_API_K8S_PORT = 8774
KEYSTONE_API_K8S_SERVICE = "keystone-api"
KEYSTONE_API_K8S_PORT = 5000

# Storage backends overrides
OVERRIDE_STORAGE_BACKENDS = "storage_conf.storage_backends"
OVERRIDE_BACKENDS_CONF = "storage_conf.backends_conf"

# Extra mounts overrides
OVERRIDE_EXTRA_MOUNTS_VOLUME = "storage_conf.extra_mounts.cinder_volume"
OVERRIDE_EXTRA_MOUNTS_BACKUP = "storage_conf.extra_mounts.cinder_backup"

# Artifact delivery overrides
OVERRIDE_ARTIFACTS = "storage_conf.artifacts"

# Target components (fixed order: used in the identity hash)
ARTIFACT_COMPONENT_VOLUME = "volume"
ARTIFACT_COMPONENT_BACKUP = "backup"
ARTIFACT_COMPONENTS = (ARTIFACT_COMPONENT_VOLUME, ARTIFACT_COMPONENT_BACKUP)

# Allowed keys per level (any other key is rejected)
ARTIFACT_ALLOWED_KEYS = frozenset(
    ("name", "source", "targets", "pythonPaths", "mounts"))
ARTIFACT_SOURCE_ALLOWED_KEYS = frozenset(("image",))
ARTIFACT_MOUNT_ALLOWED_KEYS = frozenset(("mountPath",))

# Image-only default: Python search at the image root
ARTIFACT_DEFAULT_PYTHON_PATHS = (".",)

# Generated name/path prefixes
ARTIFACT_MOUNT_ROOT_PREFIX = "/opt/artifacts/"
ARTIFACT_RESOURCE_NAME_PREFIX = "artifact-"
# Pull policy for generated Image Volumes
ARTIFACT_IMAGE_PULL_POLICY = "IfNotPresent"

# Consumption record kinds
ARTIFACT_KIND_PYTHON = "python"
ARTIFACT_KIND_MOUNTS = "mounts"

# Short id length in hex chars
ARTIFACT_ID_LENGTH = 16

# Image Volume subPath is a deferred capability and is always rejected
ARTIFACT_SUBPATH_KEY = "subPath"

# Consumer -> key of its values in the Cinder chart (pod.mounts, pod.env, ...)
ARTIFACT_COMPONENT_POD_KEYS = {
    ARTIFACT_COMPONENT_VOLUME: "cinder_volume",
    ARTIFACT_COMPONENT_BACKUP: "cinder_backup",
}

# Destinations the chart mounts itself (cinder.utils.chart_mount_paths)
CINDER_CHART_MOUNT_PATHS = (
    "/tmp", "/dev", "/sys", "/run/lock", "/var/lock", "/run/cryptsetup",
    "/mnt/host-rootfs", "/usr/local/sbin", "/etc/ceph", "/etc/cinder",
    "/etc/iscsi", "/etc/multipath", "/etc/sudoers.d",
    "/etc/ssl/certs/openstack-helm.crt", "/var/lib/cinder",
)
# Config values the chart also mounts, with their static default (a test
# compares them). A user override replaces the default.
CINDER_CONF_MOUNT_DEFAULTS = (
    ("conf.cinder.oslo_concurrency.lock_path", "/var/lib/oslo-lock"),
    ("conf.cinder.DEFAULT.state_path", "/var/lib/cinder"),
    ("conf.cinder.DEFAULT.log_config_append", "/etc/cinder/logging.conf"),
    ("conf.cinder.DEFAULT.backup_posix_path", "/var/lib/cinder/backup"),
)
# A file:// coordination backend is mounted at its path; the default is not one
OVERRIDE_COORDINATION_BACKEND_URL = "conf.cinder.coordination.backend_url"

# Volume priority
OVERRIDE_STORAGE_PRIORITY = "storage_conf.volume_storage_class_priority"
DEFAULT_VOLUME_PRIORITY_LIST = [
    CEPH_BACKEND_NAME,
    NETAPP_NFS_BACKEND_NAME,
    NETAPP_ISCSI_BACKEND_NAME,
    NETAPP_FC_BACKEND_NAME
]
DEFAULT_IMAGE_PRIORITY_LIST = [
    CEPH_BACKEND_NAME,
    GLANCE_BACKEND_PVC,
    GLANCE_BACKEND_CINDER
]

# Backup priority
OVERRIDE_BACKUP_PRIORITY = "storage_conf.backup_storage_class_priority"
DEFAULT_BACKUP_PRIORITY_LIST = [
    CEPH_BACKEND_NAME,
    NETAPP_NFS_BACKEND_NAME,
    NETAPP_ISCSI_BACKEND_NAME,
    NETAPP_FC_BACKEND_NAME
]

# Nova storage overrides
DEFAULT_NOVA_STORAGE_BACKEND_SELECT = [
    {"name": HOST_PATH_BACKEND_NAME, "enabled": True},
    {"name": NFS_BACKEND_NAME, "enabled": True},
    {"name": PVC_BACKEND_NAME, "enabled": True},
    {"name": NOVA_CEPH_BACKEND_NAME, "enabled": True},
]
DEFAULT_NOVA_STORAGE_PRIORITY_LIST = [
    HOST_PATH_BACKEND_NAME,
    NFS_BACKEND_NAME,
    PVC_BACKEND_NAME,
    NOVA_CEPH_BACKEND_NAME,
]
OVERRIDE_NOVA_PVC_INSTANCES_PATH = "storage_conf.pvc.instances_path"
DEFAULT_NOVA_PVC_INSTANCES_PATH = "/var/lib/instances"
OVERRIDE_NOVA_PVC_NAME = "storage_conf.pvc.name"
DEFAULT_NOVA_PVC_NAME = "nova-instances"
OVERRIDE_NOVA_PVC_STORAGE_BACKENDS = "storage_conf.pvc.storage_backends"
OVERRIDE_NOVA_PVC_STORAGE_PRIORITY = "storage_conf.pvc.storage_class_priority"
DEFAULT_NOVA_PVC_PRIORITY_LIST = [
    NETAPP_NFS_BACKEND_NAME,
]

# Legacy Glance netapp-* entries in volume_storage_class_priority.
# Used by _migrate_legacy_priority_list() for runtime schema migration.
# Deprecated in 26.09. Planned removal in 27.03.
GLANCE_LEGACY_NETAPP_BACKENDS = frozenset([
    NETAPP_NFS_BACKEND_NAME,
    NETAPP_ISCSI_BACKEND_NAME,
    NETAPP_FC_BACKEND_NAME,
])

# Glance PVC overrides
OVERRIDE_GLANCE_PVC_STORAGE_BACKENDS = "storage_conf.pvc.storage_backends"
OVERRIDE_GLANCE_PVC_STORAGE_PRIORITY = "storage_conf.pvc.storage_class_priority"
DEFAULT_GLANCE_PVC_PRIORITY_LIST = [
    NETAPP_NFS_BACKEND_NAME,
    NETAPP_ISCSI_BACKEND_NAME,
    NETAPP_FC_BACKEND_NAME,
]
OVERRIDE_GLANCE_PVC_VOLUME_SIZE = "storage_conf.pvc.volume.size"
DEFAULT_GLANCE_PVC_VOLUME_SIZE = "2Gi"
OVERRIDE_GLANCE_PVC_VOLUME_ACCESS_MODES = "storage_conf.pvc.volume.access_modes"
DEFAULT_GLANCE_PVC_VOLUME_ACCESS_MODES = ["ReadWriteOnce"]

# Valid ESB protocol values that operators can declare in backends_conf.
# rbd is excluded — it is internal-only, representing the ceph strict
# backend's contribution to active_protocols.
VALID_ESB_PROTOCOLS = frozenset(['iscsi', 'fcp', 'nfs', 'local'])

# Protocols that require multipath I/O (iSCSI and Fibre Channel).
MULTIPATH_PROTOCOLS = frozenset(['iscsi', 'fcp'])

# Map backend -> driver
BACKUP_DEFAULT_DRIVER = CEPH_BACKUP_DRIVER
BACKUP_BACKEND_DRIVER_MAP = {
    CEPH_BACKEND_NAME: CEPH_BACKUP_DRIVER,
    NETAPP_NFS_BACKEND_NAME: NFS_BACKUP_DRIVER,
    NETAPP_ISCSI_BACKEND_NAME: NETAPP_ISCSI_BACKUP_DRIVER,
    NETAPP_FC_BACKEND_NAME: NETAPP_FC_BACKUP_DRIVER
}

# Storage backends default option
DEFAULT_STORAGE_BACKEND_SELECT = [{"name": BACKEND_DEFAULT_BACKEND_NAME,
                                   "enabled": True}]

# STX-Openstack configuration values
OPENSTACK_CERT = "openstack-cert"
OPENSTACK_CERT_KEY = "openstack-cert-key"
OPENSTACK_CERT_CA = "openstack-cert-ca"
FORCE_READ_CERT_FILES = False
# Default certificate file locations, used when the clients chart sets
# no path override. Keep in sync with openstackCertificateFile,
# openstackCertificateKeyFile and openstackCertificateCAFile in the clients
# chart values.yaml; a unit test checks that they match.
OPENSTACK_CERT_FILE_DEFAULT = "/etc/ssl/private/openstack/cert.pem"
OPENSTACK_CERT_KEY_FILE_DEFAULT = "/etc/ssl/private/openstack/key.pem"
OPENSTACK_CERT_CA_FILE_DEFAULT = "/etc/ssl/private/openstack/ca-cert.pem"
SERVICES_FQDN_PATTERN = "{service_name}.{endpoint_domain}"
OPENSTACK_NETAPP_NAMESPACE = "trident"

# Kubernetes
POD_SELECTOR_RUNNING = "status.phase==Running"
# Extra seconds the plugin gives a "kubectl wait --timeout=N" or
# "kubectl delete --timeout=N" process before killing it (subprocess
# timeout N + margin). kubectl normally ends by itself within N seconds and
# reports why; the margin only matters when kubectl hangs (e.g. on an
# unresponsive API server).
KUBECTL_WAIT_TIMEOUT_MARGIN = 30

# Vswitch type node labels
OPENVSWITCH_LABEL = "openvswitch=enabled"
DPDK_LABEL = "dpdk=enabled"

# Placeholder label when none is found
VSWITCH_LABEL_NONE = "none"

# List of allowed vswitch label combinations
VSWITCH_ALLOWED_COMBINATIONS = [
    # OVS only
    {OPENVSWITCH_LABEL},
    # OVS-DPDK
    {OPENVSWITCH_LABEL, DPDK_LABEL},
]

# OVS bridge naming.  Reproduces the platform's naming for the bridges of the
# data interfaces (see get_host_bridge_map in utils.py).
OVS_BRIDGE_NAME_DATA = 'br-phy%d'

# OVS bridge naming for SR-IOV data interfaces.  Unlike the data (br-phy)
# bridges, the platform does not create these; the OVS agent does, via
# auto_bridge_add.  A distinct name is used so they never collide with the
# platform-owned br-phy bridges (see get_host_sriov_bridge_map in utils.py).
OVS_BRIDGE_NAME_SRIOV = 'br-sriov%d'

# Return messages from ceph configmap creation
CEPH_BACKEND_NOT_CONFIGURED = "Not configured"
DB_API_NOT_AVAILABLE = "Database API is not available"

# StarlingX applications:
OIDC_AUTH_APP = constants.HELM_APP_OIDC_AUTH

# Dex health check expectations
DEX_HEALTHY_STATUS_CODE = 200
DEX_HEALTH_CHECK_DEFAULT_VERIFY = False
DEX_HEALTH_CHECK_DEFAULT_RETRIES = 3
DEX_HEALTH_CHECK_DEFAULT_TIMEOUT = 10
DEX_HEALTH_CHECK_DEFAULT_ENDPOINT = "/healthz"

# Dex credentials secret name
DEX_SECRET_NAME = "openstack-dex-credentials"

# Dex chart configuration for oidc-auth-apps
DEX_HELM_RELEASE_NAME = "oidc-dex"
DEX_HELM_CHART_NAME = "dex"
DEX_CHART_NAMESPACE = "kube-system"
DEX_CLIENT_ID_DEFAULT = "stx-oidc-client-app"
# Dummy secret from https://docs.starlingx.io/r/stx.5.0/security/kubernetes/configure-oidc-auth-applications.html
DEX_CLIENT_SECRET_DEFAULT = "St8rlingX"

# Keystone WebSSO redirect URI path for DEX federation
KEYSTONE_WEBSSO_REDIRECT_PATH = "/v3/auth/OS-FEDERATION/identity_providers/dex/protocols/openid/websso/redirect"

# Keystone federation OIDC client ID override
KEYSTONE_OIDC_CLIENT_ID_OVERRIDE = "conf.federation.wsgi.OIDCClientID"

# Dex IDP chart
DEX_IDP_OVERRIDE = "conf.federation.dex_idp.enabled"
DEX_DEFAULT_IDP_OVERRIDE = False

# Aodh notifier certificates overrides
AODH_REST_NOTIFIER_CA_CERT_TLS_OVERRIDE = 'aodh_notifier.tls.host_cert'
AODH_REST_NOTIFIER_CA_CERT_SECRET_NAME = 'aodh-rest-notifier-ca-cert'
AODH_REST_NOTIFIER_CA_CERT_SECRET_KEY = 'ca.crt'
AODH_REST_NOTIFIER_CA_CERT_DEFAULT_PATH = '/var/opt/openstack/certs/aodh-rest-notifier.pem'
AODH_REST_NOTIFIER_CA_CERT_MOUNT_PATH = '/var/lib/openstack/certs/aodh-rest-notifier-ca.crt'

# Watcher service-to-service client credentials
WATCHER_CLIENTS_AUTH_TYPE = 'password'
WATCHER_CLIENTS_AUTH_PROJECT_NAME = 'service'
WATCHER_CLIENTS_AUTH_USER_DOMAIN_NAME = 'service'
WATCHER_CLIENTS_AUTH_PROJECT_DOMAIN_NAME = 'service'

# Watcher deployment requires at least two nodes with openstack compute nodes
WATCHER_MIN_COMPUTE_HOSTS = 2

# Ceilometer settings required to support Watcher deployments
CEILOMETER_WATCHER_INSTANCE_DISCOVERY_METHOD = 'libvirt_metadata'
CEILOMETER_COMPUTE_POLLING_SOURCE = 'openstack_compute'
CEILOMETER_WATCHER_COMPUTE_POLLING_INTERVAL = 120
# Copy of conf.polling.sources in ceilometer-static-overrides.yaml to support
# Ceilometer config updates when Watcher is deployed.
CEILOMETER_POLLING_SOURCES = [
    {
        'name': 'openstack_compute',
        'interval': 600,
        'meters': [
            'memory',
            'memory.usage',
            'memory.resident',
            'cpu',
            'vcpus',
            'disk.device.read.requests',
            'disk.device.write.requests',
            'disk.device.read.bytes',
            'disk.device.write.bytes',
            'disk.root.size',
            'disk.ephemeral.size',
            'disk.device.capacity',
            'disk.device.allocation',
            'disk.device.usage',
            'network.incoming.bytes',
            'network.outgoing.bytes',
            'network.incoming.bytes.rate',
            'network.outgoing.bytes.rate',
            'network.incoming.bytes.delta',
            'network.outgoing.bytes.delta',
            'network.incoming.packets',
            'network.outgoing.packets',
            'perf.cpu.cycles',
            'perf.instructions',
            'perf.cache.references',
            'perf.cache.misses',
            'network.incoming.packets.drop',
            'network.outgoing.packets.drop',
            'network.incoming.packets.error',
            'network.outgoing.packets.error',
            'memory.swap.in',
            'memory.swap.out',
            'disk.device.read.latency',
            'disk.device.write.latency',
            'power.state',
            'memory.available',
        ],
    },
    {
        'name': 'openstack_image_service',
        'interval': 600,
        'meters': [
            'image.size',
        ],
    },
    {
        'name': 'openstack_block_storage',
        'interval': 600,
        'meters': [
            'volume.size',
            'volume.snapshot.size',
            'volume.backup.size',
            'volume.provider.pool.capacity.total',
            'volume.provider.pool.capacity.free',
            'volume.provider.pool.capacity.allocated',
            'volume.provider.pool.capacity.provisioned',
            'volume.provider.pool.capacity.virtual_free',
        ],
    },
    {
        'name': 'openstack_networking',
        'interval': 600,
        'meters': [
            'ip.floating',
        ],
    },
]

# Keystone's built-in default auth method set. It already includes
# "mapped", so when DEX is enabled only "openid" needs to be appended.
KEYSTONE_DEFAULT_AUTH_METHODS = (
    "external,password,token,oauth1,mapped,application_credential"
)
# Auth methods that DEX requires beyond the default set.
DEX_AUTH_METHODS = ("openid",)

# Prometheus platform app name identifier
PROMETHEUS_PLATFORM_APP_NAME = 'prometheus'

# Application-owned ansible playbook delivery
# Source under the extracted tarball (relative to app.inst_path)
ANSIBLE_TARBALL_SUBDIR = "ansible"
# DRBD-replicated deploy root managed by the lifecycle hook
ANSIBLE_DEPLOY_BASE = "/opt/platform/ansible"
# Stable symlink name within the per-app directory
ANSIBLE_CURRENT_LINK = "current"
# Single retained prior generation, kept only as the rollback target for a
# failed application-update. Retention is capped here: the deploy hook prunes
# anything older.
ANSIBLE_PREVIOUS_LINK = "previous"

# nfv-vim runtime config, read to detect a VIM left with its compute plugin off
VIM_CONFIG_FILE = "/etc/nfv/vim/config.ini"
VIM_CONFIG_NFVI_SECTION = "nfvi"
VIM_CONFIG_COMPUTE_PLUGIN_DISABLED = "compute_plugin_disabled"

# Nova AIO-SX graceful shutdown timeout (seconds).
# Reduced from the upstream default (160s) to fit within sysinv's
# hardcoded 150s kubectl drain timeout on AIO-SX.
AIO_SX_NOVA_MANAGER_SHUTDOWN_TIMEOUT = 60

# Nova [notifications] notification_format values
NOVA_NOTIFICATION_FORMAT_BOTH = 'both'
NOVA_NOTIFICATION_FORMAT_UNVERSIONED = 'unversioned'


class RestoreResult(enum.Enum):
    """Outcome of restore_pvc_snapshot, so the caller can distinguish a
    no-op from a partial failure that left the StatefulSet scaled down.

    NOT_FOUND: No snapshot taken by the update being recovered existed (none
               at all, or one without its update-app-id annotation). The
               StatefulSet was NOT scaled down and must be left untouched.
    RESTORED:  The PVC was restored from its snapshot successfully.
    FAILED_AFTER_SCALEDOWN: A snapshot existed and the StatefulSet was scaled
               to 0, but the restore failed afterwards. The StatefulSet is
               left at 0 and MUST be scaled back up so MariaDB is not stranded
               at zero replicas.
    """
    NOT_FOUND = "not_found"
    RESTORED = "restored"
    FAILED_AFTER_SCALEDOWN = "failed_after_scaledown"


# MariaDB pre-update PVC snapshots. Each snapshot is annotated with the sysinv
# app id (and version) of the update that took it, so a recovery only restores
# the snapshots of the update it recovers from: every upload gets a new app id
# and recovery destroys that app.
MARIADB_SNAPSHOT_UPDATE_APP_ID_ANNOTATION = \
    'stx-openstack.starlingx.io/update-app-id'
MARIADB_SNAPSHOT_UPDATE_APP_VERSION_ANNOTATION = \
    'stx-openstack.starlingx.io/update-app-version'
# Seconds all pre-update snapshots of an update may take to become
# readyToUse; 0 skips the wait. The same value also limits each delete of a
# MariaDB snapshot (with 0, the deletes use this default, since they must
# wait for the old snapshot to be gone). The operator can change it with
# the mariadb user override below. The same default is written in
# mariadb-static-overrides.yaml for reference only: the plugin does not read
# static overrides.
MARIADB_SNAPSHOT_READY_TIMEOUT = 300
OVERRIDE_MARIADB_SNAPSHOT_READY_TIMEOUT = \
    "storage_conf.pre_update_snapshot.ready_timeout"
