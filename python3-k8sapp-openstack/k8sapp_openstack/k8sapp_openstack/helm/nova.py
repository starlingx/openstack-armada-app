#
# Copyright (c) 2019-2026 Wind River Systems, Inc.
#
# SPDX-License-Identifier: Apache-2.0
#

import collections
import copy
import os

from oslo_log import log as logging
from sysinv.common import constants
from sysinv.common import exception
from sysinv.common import interface
from sysinv.common import utils
from sysinv.common.storage_backend_conf import StorageBackendConfig
from sysinv.helm import common

from k8sapp_openstack.common import constants as app_constants
from k8sapp_openstack.helm import openstack
from k8sapp_openstack.utils import check_netapp_backends
from k8sapp_openstack.utils import find_openstack_app
from k8sapp_openstack.utils import get_backends_conf
from k8sapp_openstack.utils import get_ceph_fsid
from k8sapp_openstack.utils import get_hosts_uuids
from k8sapp_openstack.utils import get_services_fqdn_pattern
from k8sapp_openstack.utils import is_ceph_backend_available
from k8sapp_openstack.utils import is_nova_ephemeral_ceph_enabled
from k8sapp_openstack.utils import is_watcher_enabled

LOG = logging.getLogger(__name__)


class NovaHelm(openstack.OpenstackBaseHelm):
    """Class to encapsulate helm operations for the nova chart"""

    CHART = app_constants.HELM_CHART_NOVA
    HELM_RELEASE = app_constants.FLUXCD_HELMRELEASE_NOVA

    # (lcavalca): 'nova' is used as ingress fqdn by nova-api-proxy
    SERVICE_FQDN = 'nova-api-internal'
    SERVICE_NAME = app_constants.HELM_CHART_NOVA
    AUTH_USERS = ['nova']
    SERVICE_USERS = ['neutron', 'ironic', 'placement', 'cinder', 'service']
    NOVNCPROXY_SERVICE_NAME = 'novncproxy'
    NOVNCPROXY_TLS_NAME = 'nova-novncproxy'
    NOVNCPROXY_NODE_PORT = '30680'

    def __init__(self, operator):
        super(NovaHelm, self).__init__(operator)
        self.labels_by_hostid = {}
        self.cpus_by_hostid = {}
        self.interfaces_by_hostid = {}
        self.cluster_host_network = None
        self.addresses_by_hostid = {}
        self.memory_by_hostid = {}
        self.ethernet_ports_by_hostid = {}
        self.ifdatanets_by_ifaceid = {}
        self.datanets_by_netuuid = {}
        self.rbd_config = {}
        self.nova_ephemeral_ceph_enabled = False

    def get_overrides(self, namespace=None):
        pvc_resolution = self._resolve_nova_pvc_overrides()
        self.nova_ephemeral_ceph_enabled = is_nova_ephemeral_ceph_enabled()

        cinder_backends = self._get_cinder_volumes_backends()
        self._ceph_enabled = app_constants.CEPH_BACKEND_NAME in cinder_backends
        self._rook_ceph = False
        if self._ceph_enabled:
            self._rook_ceph, _ = is_ceph_backend_available(
                ceph_type=constants.SB_TYPE_CEPH_ROOK)

        self.labels_by_hostid = self._get_host_labels()
        self.cpus_by_hostid = self._get_host_cpus()
        self.interfaces_by_hostid = self._get_host_interfaces()
        self.cluster_host_network = self.dbapi.network_get_by_type(
            constants.NETWORK_TYPE_CLUSTER_HOST)
        self.addresses_by_hostid = self._get_host_addresses()
        self.memory_by_hostid = self._get_host_imemory()
        self.ethernet_ports_by_hostid = self._get_host_ethernet_ports()
        self.ifdatanets_by_ifaceid = self._get_interface_datanets()
        self.datanets_by_netuuid = self._get_datanetworks()
        self.rbd_config = self._get_storage_ceph_config()
        cluster_host_subnets = self._get_cluster_host_subnets()
        cluster_host_subnet = (
            cluster_host_subnets[0] if cluster_host_subnets else None)
        nfs_shares = self._get_instances_nfs_shares_config()
        ssh_privatekey, ssh_publickey = \
            self._get_or_generate_ssh_keys(
                namespace=common.HELM_NS_OPENSTACK,
                secret_name="nova-ssh")

        overrides = {
            common.HELM_NS_OPENSTACK: {
                'manifests': {
                    **self._get_compute_ironic_manifests(),
                    'daemonset_multipath_conf': self._enable_multipath(),
                },
                'pod': {
                    'mounts': {
                        'nova_compute': {
                            'nova_compute': self._get_mount_overrides()
                        }
                    },
                    'replicas': {
                        'api_metadata': self._num_provisioned_controllers(),
                        'placement': self._num_provisioned_controllers(),
                        'osapi': self._num_provisioned_controllers(),
                        'conductor': self._num_provisioned_controllers(),
                        'consoleauth': self._num_provisioned_controllers(),
                        'scheduler': self._num_provisioned_controllers(),
                        'novncproxy': self._num_provisioned_controllers()
                    }
                },
                'conf': self._get_conf_overrides(
                    cluster_host_subnet, cluster_host_subnets),
                'endpoints': self._get_endpoints_overrides(),
                'network': {
                    'ssh': {
                        'enabled': 'true',
                        'private_key': ssh_privatekey,
                        'public_key': ssh_publickey,
                        'from_subnet': cluster_host_subnet,
                    },
                    'novncproxy': {
                        'node_port': {
                            'enabled': self._get_network_node_port_overrides()
                        }
                    }
                },
                'ceph_client': self._get_ceph_client_overrides(),
                'hosts_uuids': get_hosts_uuids(),
            }
        }

        if pvc_resolution:
            if not pvc_resolution.get('storage_class'):
                LOG.error(
                    f"The {app_constants.HELM_CHART_NOVA} ephemeral PVC backend "
                    f"is selected but no Kubernetes StorageClass could be "
                    f"resolved. Update storage_conf.pvc.storage_class_priority "
                    f"to reference a backend with a valid k8s_storage_class."
                )
            pvc_instances_path = pvc_resolution.get(
                'instances_path',
                app_constants.DEFAULT_NOVA_PVC_INSTANCES_PATH
            )
            overrides[common.HELM_NS_OPENSTACK] = self._update_overrides(
                overrides[common.HELM_NS_OPENSTACK],
                {
                    'conf': {
                        'nova': {
                            'DEFAULT': {
                                'instances_path': pvc_instances_path,
                            }
                        }
                    },
                    'storage_conf': {
                        'pvc': {
                            'enabled': pvc_resolution.get('enabled', False),
                            'name': pvc_resolution.get('name', app_constants.DEFAULT_NOVA_PVC_NAME),
                            'volume': {
                                'class_name': pvc_resolution.get('storage_class'),
                            }
                        }
                    }
                }
            )

        if self.nova_ephemeral_ceph_enabled:
            overrides[common.HELM_NS_OPENSTACK] = self._update_overrides(
                overrides[common.HELM_NS_OPENSTACK],
                self._get_nova_ephemeral_ceph_overrides()
            )

        # https://bugs.launchpad.net/starlingx/+bug/1956229
        # The volume/volumeMount below are needed if we want to use the root user to ssh to the destiny host during a
        # migration operation
        overrides[common.HELM_NS_OPENSTACK]["pod"]["mounts"]["nova_compute"]["nova_compute"]["volumeMounts"].append({
            "name": "userhome",
            "mountPath": "/root",
        })
        overrides[common.HELM_NS_OPENSTACK]["pod"]["mounts"]["nova_compute"]["nova_compute"]["volumes"].append({
            "name": "userhome",
            "hostPath": {
                "path": "/var/lib/nova-user-home"
            }
        })

        if self._is_openstack_https_ready(self.SERVICE_NAME):
            overrides[common.HELM_NS_OPENSTACK] = self._update_overrides(
                overrides[common.HELM_NS_OPENSTACK],
                {'secrets': self._get_secrets_overrides()}
            )

            overrides[common.HELM_NS_OPENSTACK] = \
                self._enable_certificates(overrides[common.HELM_NS_OPENSTACK])

        if nfs_shares.get('enabled', False):
            overrides[common.HELM_NS_OPENSTACK]["conf"]["nova"].update({
                "DEFAULT": {
                    "instances_path": nfs_shares["instances_path"],
                },
            })
            overrides[common.HELM_NS_OPENSTACK].update({
                "storage_conf": {
                    "nfs_shares": {
                        "server": nfs_shares["server"],
                        "path": nfs_shares["path"],
                        "enabled": nfs_shares["enabled"],
                    }
                }
            })
        if namespace in self.SUPPORTED_NAMESPACES:
            return overrides[namespace]
        elif namespace:
            raise exception.InvalidHelmNamespace(chart=self.CHART,
                                                 namespace=namespace)
        else:
            return overrides

    def _get_mount_overrides(self):
        return self._get_mount_uefi_overrides()

    def _get_compute_ironic_manifests(self):
        ironic_operator = self._get_chart_operator(app_constants.HELM_CHART_IRONIC)
        openstack_app = find_openstack_app(self.dbapi)
        enabled = ironic_operator._is_enabled(
            openstack_app.name,
            app_constants.HELM_CHART_IRONIC,
            common.HELM_NS_OPENSTACK
        )
        return {
            'statefulset_compute_ironic': enabled
        }

    def _get_notification_format(self):
        if is_watcher_enabled():
            return app_constants.NOVA_NOTIFICATION_FORMAT_BOTH
        return app_constants.NOVA_NOTIFICATION_FORMAT_UNVERSIONED

    def _get_endpoints_overrides(self):
        overrides = {
            'identity': {
                'name': 'keystone',
                'auth': self._get_endpoints_identity_overrides(
                    self.SERVICE_NAME, self.AUTH_USERS, self.SERVICE_USERS),
            },
            'compute': {
                'host_fqdn_override':
                    self._get_endpoints_host_fqdn_overrides(
                        self.SERVICE_FQDN, self.SERVICE_NAME),

                'port': self._get_endpoints_port_api_public_overrides(),
                'scheme': self._get_endpoints_scheme_public_overrides(),
            },
            'compute_novnc_proxy': {
                'host_fqdn_override':
                    self._get_endpoints_host_fqdn_overrides(
                        self.NOVNCPROXY_SERVICE_NAME, self.NOVNCPROXY_TLS_NAME),
                'port': self._get_endpoints_port_api_public_overrides(),
                'scheme': self._get_endpoints_scheme_public_overrides(),
            },
            'oslo_cache': {
                'auth': {
                    'memcache_secret_key':
                        self._get_common_password('auth_memcache_key')
                }
            },
            'oslo_messaging': {
                'auth': self._get_endpoints_oslo_messaging_overrides(
                    self.SERVICE_NAME, [self.SERVICE_NAME])
            },
        }

        db_passwords = {'auth': self._get_endpoints_oslo_db_overrides(
            self.SERVICE_NAME, [self.SERVICE_NAME])}
        overrides.update({
            'oslo_db': db_passwords,
            'oslo_db_api': copy.deepcopy(db_passwords),
            'oslo_db_cell0': copy.deepcopy(db_passwords),
        })

        return overrides

    def _get_novncproxy_base_url(self):
        # Get the openstack endpoint public domain name
        endpoint_domain = self._get_service_parameter(
            constants.SERVICE_TYPE_OPENSTACK,
            constants.SERVICE_PARAM_SECTION_OPENSTACK_HELM,
            constants.SERVICE_PARAM_NAME_ENDPOINT_DOMAIN)
        if endpoint_domain is not None:
            fqdn_pattern = get_services_fqdn_pattern()
            location = fqdn_pattern.format(
                    service_name=self.NOVNCPROXY_SERVICE_NAME,
                    endpoint_domain=str(endpoint_domain.value),
            ).lower()
        else:
            if self._is_ipv6_cluster_service():
                location = "[%s]:%s" % (self._get_oam_address(),
                                        self.NOVNCPROXY_NODE_PORT)
            else:
                location = "%s:%s" % (self._get_oam_address(),
                                        self.NOVNCPROXY_NODE_PORT)
        url = "%s://%s/vnc_auto.html" % (self._get_public_protocol(),
                                         location)
        return url

    def _get_virt_type(self):
        if utils.is_virtual():
            return 'qemu'
        else:
            return 'kvm'

    def _update_host_cpu_maps(self, host, compute_config):
        host_cpus = self._get_host_cpu_list(host, threads=True)
        if host_cpus:
            # "Applicaton" CPUs on the platform are used for regular Openstack
            # VMs
            vm_cpus = self._get_host_cpu_list(
                host, function=constants.APPLICATION_FUNCTION, threads=True)
            vm_cpu_list = [c.cpu for c in vm_cpus]
            vm_cpu_fmt = "\"%s\"" % utils.format_range_set(vm_cpu_list)
            compute_config.update({'cpu_shared_set': vm_cpu_fmt})

            # "Application-isolated" CPUs are completely isolated from the host
            # process scheduler and are used on Openstack VMs that require
            # dedicated CPUs
            isol_cpus = self._get_host_cpu_list(
                host, function=constants.ISOLATED_FUNCTION, threads=True)
            isol_cpu_list = [c.cpu for c in isol_cpus]
            isol_cpu_fmt = "\"%s\"" % utils.format_range_set(isol_cpu_list)
            compute_config.update({'cpu_dedicated_set': isol_cpu_fmt})

    def _get_pci_pt_whitelist(self, host, iface_context):
        # Process all configured PCI passthrough interfaces and add them to
        # the list of devices to whitelist
        devices = []
        for iface in iface_context['interfaces'].values():
            if iface['ifclass'] in [constants.INTERFACE_CLASS_PCI_PASSTHROUGH]:
                port = interface.get_interface_port(iface_context, iface)
                dnames = interface._get_datanetwork_names(iface_context, iface)
                device = {
                    'address': port['pciaddr'],
                    'physical_network': dnames,
                }
                LOG.debug('_get_pci_pt_whitelist '
                          'host=%s, device=%s', host.hostname, device)
                devices.append(device)

        # Process all enabled PCI devices configured for PT and SRIOV and
        # add them to the list of devices to whitelist.
        # Since we are now properly initializing the qat driver and
        # restarting sysinv, we need to add VF devices to the regular
        # whitelist instead of the sriov whitelist
        pci_devices = self.dbapi.pci_device_get_by_host(host.id)
        for pci_device in pci_devices:
            if pci_device.enabled:
                device = {
                    'address': pci_device.pciaddr,
                }
                LOG.debug('_get_pci_pt_whitelist '
                          'host=%s, device=%s', host.hostname, device)
                devices.append(device)

        return devices

    def _get_pci_sriov_whitelist(self, host, iface_context):
        # Process all configured SRIOV interfaces and add each VF
        # to the list of devices to whitelist
        devices = []
        for iface in iface_context['interfaces'].values():
            if iface['ifclass'] in [constants.INTERFACE_CLASS_PCI_SRIOV]:
                port = interface.get_sriov_interface_port(iface_context, iface)
                dnames = interface._get_datanetwork_names(iface_context, iface)
                vf_addrs = port['sriov_vfs_pci_address'].split(",")
                vf_addrs = interface.get_sriov_interface_vf_addrs(iface_context, iface, vf_addrs)
                if vf_addrs:
                    for vf_addr in vf_addrs:
                        device = {
                            'address': vf_addr,
                            'physical_network': dnames,
                        }
                        LOG.debug('_get_pci_sriov_whitelist '
                                  'host=%s, device=%s', host.hostname, device)
                        devices.append(device)

        return devices

    def _get_port_interface_id_index(self, host):
        """
        Builds a dictionary of ports for a supplied host indexed by interface id.

        A duplicate of _get_port_interface_id_index() from config/.../sysinv/common/interface.py
        with modification to use cached data instead of querying the DB.
        """
        ports = {}
        for port in self.ethernet_ports_by_hostid.get(host.id, []):
            ports[port.interface_id] = port
        return ports

    def _get_interface_name_index(self, host):
        """
        Builds a dictionary of interfaces for a supplied host indexed by interface name.

        A duplicate of _get_interface_name_index() from config/.../sysinv/common/interface.py
        with modification to use cached data instead of querying the DB.
        """
        interfaces = {}
        for iface in self.interfaces_by_hostid.get(host.id, []):
            interfaces[iface.ifname] = iface
        return interfaces

    def _get_interface_name_datanets(self, host):
        """
        Builds a dictionary of datanets for a supplied host indexed by interface name.

        A duplicate of _get_interface_name_datanets() from config/.../sysinv/common/interface.py
        with modification to use cached data instead of querying the DB.
        """
        datanets = {}
        for iface in self.interfaces_by_hostid.get(host.id, []):

            datanetworks = []
            for ifdatanet in self.ifdatanets_by_ifaceid.get(iface.id, []):
                datanetworks.append(ifdatanet.datanetwork_uuid)

            datanetworks_list = []
            for datanetwork in datanetworks:
                dn = self.datanets_by_netuuid.get(datanetwork)
                if not dn:
                    raise exception.DataNetworkNotFound(
                        datanetwork_uuid=datanetwork)
                datanetwork_dict = \
                    {'name': dn.name,
                     'uuid': dn.uuid,
                     'network_type': dn.network_type,
                     'mtu': dn.mtu}
                if dn.network_type == constants.DATANETWORK_TYPE_VXLAN:
                    datanetwork_dict.update(
                        {'multicast_group': dn.multicast_group,
                         'port_num': dn.port_num,
                         'ttl': dn.ttl,
                         'mode': dn.mode})
                datanetworks_list.append(datanetwork_dict)
            datanets[iface.ifname] = datanetworks_list

        LOG.debug('_get_interface_name_datanets '
                  'host=%s, datanets=%s', host.hostname, datanets)

        return datanets

    def _get_address_interface_name_index(self, host):
        """
        Builds a dictionary of address lists for a supplied host indexed by interface name.

        A duplicate of _get_address_interface_name_index() from config/.../sysinv/common/interface.py
        with modification to use cached data instead of querying the DB.
        """
        addresses = collections.defaultdict(list)
        for address in self.addresses_by_hostid.get(host.id, []):
            addresses[address.ifname].append(address)
        return addresses

    def _update_host_pci_whitelist(self, host, pci_config):
        """
        Generate multistring values containing PCI passthrough
        and SR-IOV devices.

        The multistring type with list of JSON string values is used
        to generate one-line-per-entry pretty formatting.
        """
        # obtain interface information specific to this host
        iface_context = {
            'ports': self._get_port_interface_id_index(host),
            'interfaces': self._get_interface_name_index(host),
            'interfaces_datanets': self._get_interface_name_datanets(host),
            'addresses': self._get_address_interface_name_index(host)
        }

        # This host's list of PCI passthrough and SR-IOV device dictionaries
        devices = []
        devices.extend(self._get_pci_pt_whitelist(host, iface_context))
        devices.extend(self._get_pci_sriov_whitelist(host, iface_context))
        if not devices:
            return

        # Convert device list into passthrough_whitelist multistring
        multistring = self._oslo_multistring_override(
            name='passthrough_whitelist', values=devices)
        if multistring is not None:
            pci_config.update(multistring)

    def _get_nova_ephemeral_ceph_overrides(self):
        """Compute Nova overrides for Ceph RBD ephemeral storage.

        Returns a dict of overrides to merge into the Nova chart when
        ceph is the effective ephemeral storage backend.

        Returns:
            dict: Overrides including conf.nova.libvirt RBD settings
                and rbd_pool parameters. Empty dict if ephemeral
                storage config is unavailable.
        """
        ephemeral_storage = self._get_rbd_ephemeral_storage()
        if not ephemeral_storage:
            return {}

        rbd_pool = ephemeral_storage.get('rbd_pools', [{}])[0]
        return {
            'conf': {
                'nova': {
                    'libvirt': {
                        'images_type': 'rbd',
                        'images_rbd_pool':
                            rbd_pool.get('rbd_pool_name',
                                         app_constants.CEPH_POOL_EPHEMERAL_NAME),
                        'images_rbd_ceph_conf':
                            self.rbd_config.get('rbd_ceph_conf',
                                               '/etc/ceph/ceph.conf'),
                        'rbd_user':
                            rbd_pool.get('rbd_user',
                                         app_constants.CEPH_RBD_POOL_USER_CINDER),
                    }
                }
            },
            'rbd_pool': {
                'replication': rbd_pool.get('rbd_replication', 2),
                'crush_rule': rbd_pool.get('rbd_crush_rule',
                                           'replicated_rule'),
                'chunk_size': rbd_pool.get('rbd_chunk_size',
                                           app_constants.CEPH_POOL_EPHEMERAL_CHUNK_SIZE),
                'app_name': app_constants.CEPH_POOL_EPHEMERAL_NAME,
            }
        }

    def _update_host_storage(self, host, default_config, libvirt_config):
        if self.nova_ephemeral_ceph_enabled:
            libvirt_config.update({'images_type': 'rbd',
                                   'images_rbd_pool': self.rbd_config.get('rbd_pool'),
                                   'images_rbd_ceph_conf': self.rbd_config.get('rbd_ceph_conf')})
            return

        remote_storage = False
        for label in self.labels_by_hostid.get(host.id, []):
            if (label.label_key == common.LABEL_REMOTE_STORAGE and
                    label.label_value == common.LABEL_VALUE_ENABLED):
                remote_storage = True
                break

        if remote_storage:
            libvirt_config.update({'images_type': 'rbd',
                                   'images_rbd_pool': self.rbd_config.get('rbd_pool'),
                                   'images_rbd_ceph_conf': self.rbd_config.get('rbd_ceph_conf')})
        else:
            libvirt_config.update({'images_type': 'default'})

    def _is_numa_aware_vswitch_enabled(self, host):
        label_key = getattr(common, 'LABEL_NUMA_AWARE_VSWITCH', None)
        if label_key is None:
            return False

        for label in self.labels_by_hostid.get(host.id, []):
            if (label.label_key == label_key and
                    label.label_value == common.LABEL_VALUE_ENABLED):
                return True
        return False

    def _get_cluster_host_subnets(self):
        return self._get_network_subnets(self.cluster_host_network)

    def _update_reserved_memory(self, host, default_config):
        reserved_pages = []
        reserved_host_memory = 0
        for cell in self.memory_by_hostid.get(host.id, []):
            reserved_4K_pages = 'node:%d,size:4,count:%d' % (
                                cell.numa_node,
                                cell.platform_reserved_mib * constants.NUM_4K_PER_MiB)
            reserved_pages.append(reserved_4K_pages)
            # vswitch pages will be either 2M or 1G
            if cell.vswitch_hugepages_nr:
                reserved_vswitch_pages = 'node:%d,size:%d,count:%d' % (
                    cell.numa_node,
                    cell.vswitch_hugepages_size_mib * constants.Ki,
                    cell.vswitch_hugepages_nr)
                reserved_pages.append(reserved_vswitch_pages)
                reserved_host_memory += (cell.vswitch_hugepages_size_mib *
                                         cell.vswitch_hugepages_nr)
            reserved_host_memory += cell.platform_reserved_mib

        multistring = self._oslo_multistring_override(
            name='reserved_huge_pages', values=reserved_pages)
        if multistring is not None:
            default_config.update(multistring)
        default_config.update({'reserved_host_memory_mb': reserved_host_memory})

    def _get_interface_numa_nodes(self, context):
        # Process all ethernet interfaces with physical port and add each port numa_node to
        # the dict of interface_numa_nodes
        interface_numa_nodes = {}

        # Update the numa_node of this interface and its all used_by interfaces
        def update_iface_numa_node(iface, numa_node):
            if iface['ifname'] in interface_numa_nodes:
                interface_numa_nodes[iface['ifname']].add(numa_node)
            else:
                interface_numa_nodes[iface['ifname']] = set([numa_node])
            upper_ifnames = iface['used_by'] or []
            for upper_ifname in upper_ifnames:
                upper_iface = context['interfaces'][upper_ifname]
                update_iface_numa_node(upper_iface, numa_node)

        for iface in context['interfaces'].values():
            if iface['iftype'] == constants.INTERFACE_TYPE_ETHERNET:
                port = context['ports'].get(iface['id'])
                if port and port.numa_node is not None and port.numa_node >= 0:
                    update_iface_numa_node(iface, port.numa_node)

        return interface_numa_nodes

    def _update_host_neutron_physnet(self, host, neutron_config, per_physnet_numa_config):
        '''
        Generate physnets configuration option and dynamically-generate
        configuration groups to enable nova feature numa-aware-vswitches.
        '''
        # obtain interface information specific to this host
        iface_context = {
            'ports': self._get_port_interface_id_index(host),
            'interfaces': self._get_interface_name_index(host),
            'interfaces_datanets': self._get_interface_name_datanets(host),
        }

        # find out the numa_nodes of ports which the physnet(datanetwork) is bound with
        physnet_numa_nodes = {}
        tunneled_net_numa_nodes = set()
        interface_numa_nodes = self._get_interface_numa_nodes(iface_context)
        for iface in iface_context['interfaces'].values():
            if iface['ifname'] not in interface_numa_nodes:
                continue
            # Only the physnets with valid numa_node can be insert into physnet_numa_nodes
            # or tunneled_net_numa_nodes
            if_numa_nodes = interface_numa_nodes[iface['ifname']]
            for datanet in interface.get_interface_datanets(iface_context, iface):
                if datanet['network_type'] in [constants.DATANETWORK_TYPE_FLAT,
                                                constants.DATANETWORK_TYPE_VLAN]:
                    dname = str(datanet['name'])
                    if dname in physnet_numa_nodes:
                        physnet_numa_nodes[dname] = if_numa_nodes | physnet_numa_nodes[dname]
                    else:
                        physnet_numa_nodes[dname] = if_numa_nodes
                elif datanet['network_type'] in [constants.DATANETWORK_TYPE_VXLAN]:
                    tunneled_net_numa_nodes = if_numa_nodes | tunneled_net_numa_nodes

        if physnet_numa_nodes:
            physnet_names = ','.join(physnet_numa_nodes.keys())
            neutron_config.update({'physnets': physnet_names})
            # For L2-type networks, configuration group name must be set with 'neutron_physnet_{datanet.name}'
            # For L3-type networks, configuration group name must be set with 'neutron_tunnel'
            for dname in physnet_numa_nodes.keys():
                group_name = 'neutron_physnet_' + dname
                numa_nodes = ','.join('%s' % n for n in physnet_numa_nodes[dname])
                per_physnet_numa_config.update({group_name: {'numa_nodes': numa_nodes}})
        if tunneled_net_numa_nodes:
            numa_nodes = ','.join('%s' % n for n in tunneled_net_numa_nodes)
            per_physnet_numa_config.update({'neutron_tunnel': {'numa_nodes': numa_nodes}})

    def _get_host_ethernet_ports(self):
        """
        Builds a dictionary of ethernet ports indexed by host id
        """
        ethernet_ports = {}
        db_ethernet_ports = self.dbapi.ethernet_port_get_list()
        for port in db_ethernet_ports:
            ethernet_ports.setdefault(port.host_id, []).append(port)
        return ethernet_ports

    def _get_host_imemory(self):
        """
        Builds a dictionary of memory indexed by host id
        """
        memory = {}
        db_memory = self.dbapi.imemory_get_list()
        for m in db_memory:
            memory.setdefault(m.forihostid, []).append(m)
        return memory

    def _get_host_cpus(self):
        """
        Builds a dictionary of cpus indexed by host id
        """
        cpus = {}
        db_cpus = self.dbapi.icpu_get_list()
        for cpu in db_cpus:
            cpus.setdefault(cpu.forihostid, []).append(cpu)
        return cpus

    def _get_host_cpu_list(self, host, function=None, threads=False):
        """
        Retrieve a list of CPUs for the host, filtered by function and thread
        siblings (if supplied)
        """
        cpus = []
        for c in self.cpus_by_hostid.get(host.id, []):
            if c.thread != 0 and not threads:
                continue
            if c.allocated_function == function or not function:
                cpus.append(c)
        return cpus

    def _get_storage_ceph_config(self):
        rbd_pool = app_constants.CEPH_POOL_EPHEMERAL_NAME
        rbd_ceph_conf = os.path.join(constants.CEPH_CONF_PATH,
                                     constants.SB_TYPE_CEPH_CONF_FILENAME)

        # If NOVA is a service on a ceph-external backend, use the ephemeral_pool
        # and ceph_conf file that are stored in that DB entry.
        # If NOVA is not on any ceph-external backend, it must be on the internal
        # ceph backend with default "ephemeral" pool and default "/etc/ceph/ceph.conf"
        # config file
        sb_list = self.dbapi.storage_backend_get_list_by_type(
            backend_type=constants.SB_TYPE_CEPH_EXTERNAL)
        if sb_list:
            for sb in sb_list:
                if constants.SB_SVC_NOVA in sb.services:
                    ceph_ext_obj = self.dbapi.storage_ceph_external_get(sb.id)
                    rbd_pool = sb.capabilities.get('ephemeral_pool')
                    rbd_ceph_conf = \
                        constants.CEPH_CONF_PATH + os.path.basename(ceph_ext_obj.ceph_conf)

        rbd_config = {
            'rbd_pool': rbd_pool,
            'rbd_ceph_conf': rbd_ceph_conf
        }
        return rbd_config

    def _get_datanetworks(self):
        """
        Builds a dictionary of datanetworks indexed by datanetwork uuid
        """
        datanets = {}
        db_datanets = self.dbapi.datanetworks_get_all()
        for datanet in db_datanets:
            datanets.update({datanet.uuid: datanet})
        return datanets

    def _get_per_host_overrides(self):
        host_list = []
        config_map = []
        hosts = self.dbapi.ihost_get_list()

        for host in hosts:
            host_labels = self.labels_by_hostid.get(host.id, [])
            if (host.invprovision in [constants.PROVISIONED,
                                      constants.PROVISIONING] or
                    host.ihost_action in [constants.UNLOCK_ACTION,
                                          constants.FORCE_UNLOCK_ACTION]):
                if (constants.WORKER in utils.get_personalities(host) and
                        utils.has_openstack_compute(host_labels)):

                    hostname = str(host.hostname)
                    default_config = {}
                    compute_config = {}
                    libvirt_config = {}
                    pci_config = {}
                    self._update_host_cpu_maps(host, compute_config)
                    self._update_host_storage(host, default_config, libvirt_config)
                    self._update_host_pci_whitelist(host, pci_config)
                    self._update_reserved_memory(host, default_config)
                    nova_conf = {
                        'DEFAULT': default_config,
                        'compute': compute_config if compute_config else None,
                        'libvirt': libvirt_config,
                        'pci': pci_config if pci_config else None,
                    }

                    # numa-aware-vswitches, enabled per-host by label,
                    # default off. When off the host entry is unchanged.
                    if self._is_numa_aware_vswitch_enabled(host):
                        neutron_config = {}
                        per_physnet_numa_config = {}
                        self._update_host_neutron_physnet(
                            host, neutron_config, per_physnet_numa_config)
                        if neutron_config:
                            nova_conf['neutron'] = neutron_config
                            nova_conf.update(per_physnet_numa_config)
                        else:
                            LOG.info(
                                "numa-aware-vswitch enabled on %s but no "
                                "physnet resolved a NUMA node.", hostname)

                    host_nova = {
                        'name': hostname,
                        'conf': {
                            'nova': nova_conf
                        }
                    }
                    # add first host to config_map
                    if not config_map:
                        config_map.append({
                            'conf': host_nova['conf'],
                            'name': [hostname]
                        })
                    else:
                        # check if an identical configuration already exists in the config_map
                        for config in config_map:
                            if config['conf'] == host_nova['conf']:
                                config['name'].append(hostname)
                                break
                        else:
                            # add new config to config_map
                            config_map.append({
                                'conf': host_nova['conf'],
                                'name': [hostname]
                            })
        host_list.extend(config_map)
        return host_list

    def get_region_name(self):
        return self._get_service_region_name(self.SERVICE_NAME)

    def _get_rbd_ephemeral_storage(self):
        ephemeral_storage_conf = {}
        ephemeral_pools = []

        target = constants.SB_TYPE_CEPH_ROOK if self._rook_ceph\
            else constants.SB_TYPE_CEPH
        backend = StorageBackendConfig.get_configured_backend(self.dbapi,
                                                              target)
        if not backend:
            LOG.error("No storage backend configured")
            return {}
        replication, _ = StorageBackendConfig.get_ceph_pool_replication(
            api=self.dbapi,
            ceph_backend=backend)

        # For now, the ephemeral pool will only be on the primary Ceph tier
        ceph_rule_name = "{0}{1}{2}".format(
            constants.SB_TIER_DEFAULT_NAMES[
                constants.SB_TIER_TYPE_CEPH],
            constants.CEPH_CRUSH_TIER_SUFFIX,
            "-ruleset").replace('-', '_')
        rook_ceph_rule_name = app_constants.CEPH_ROOK_POLL_CRUSH_RULE
        rule_name = rook_ceph_rule_name if self._rook_ceph else ceph_rule_name

        if self._rook_ceph:
            chunk_size = app_constants.ROOK_CEPH_POOL_NOVA_RBD_CHUNK_SIZE
        else:
            chunk_size = self._estimate_ceph_pool_pg_num(self.dbapi.istor_get_all())

        # Form the dictionary with the info for the ephemeral pool.
        # If needed, multiple pools can be specified.
        ephemeral_pool = {
            'rbd_pool_name': app_constants.CEPH_POOL_EPHEMERAL_NAME,
            # Align ephemeral rbd_user with the cinder rbd_user so that the same
            # libvirt secret can be used for accessing both pools. This also
            # aligns with the behavior defined in
            # nova/virt/libvirt/volume/net.py:_set_auth_config_rbd()
            'rbd_user': app_constants.CEPH_RBD_POOL_USER_CINDER,
            'rbd_crush_rule': rule_name,
            'rbd_replication': replication,
            'rbd_chunk_size': min(chunk_size,
                                  app_constants.CEPH_POOL_EPHEMERAL_CHUNK_SIZE)
        }
        ephemeral_pools.append(ephemeral_pool)

        ephemeral_storage_conf = {
            'type': 'rbd',
            'rbd_pools': ephemeral_pools
        }

        return ephemeral_storage_conf

    def _get_network_node_port_overrides(self):
        # If openstack endpoint FQDN is configured, disable node_port 30680
        # which will enable the Ingress for the novncproxy service
        endpoint_fqdn = self._get_service_parameter(
            constants.SERVICE_TYPE_OPENSTACK,
            constants.SERVICE_PARAM_SECTION_OPENSTACK_HELM,
            constants.SERVICE_PARAM_NAME_ENDPOINT_DOMAIN)
        if endpoint_fqdn:
            return False
        else:
            return True

    def _get_conf_overrides(self, cluster_host_subnet,
                            cluster_host_subnets=None):
        cinder_overrides = {}

        admin_keyring = 'null'
        if self._ceph_enabled:
            if self._rook_ceph:
                admin_keyring = self._get_rook_ceph_admin_keyring()
        else:
            cinder_overrides['keyring'] = 'null'
            cinder_overrides['secret_uuid'] = 'null'
            cinder_overrides['user'] = 'null'

        overrides = {
            'address_selection': {
                'node_network_cidrs': cluster_host_subnets or [],
            },
            'enable_iscsi': self._enable_multipath(),
            'ceph': {
                'enabled': self._ceph_enabled,
                'ephemeral_storage': self._get_rbd_ephemeral_storage(),
                'admin_keyring': admin_keyring,
                'cinder': cinder_overrides,
            },
            # NOTE(tcervi): Nova config options reference:
            # https://docs.openstack.org/nova/latest/configuration/sample-config.html
            # https://docs.openstack.org/nova/latest/configuration/config.html
            'nova': {
                'libvirt': {
                    'virt_type': self._get_virt_type(),
                },
                # NOTE(tcervi): Workaround needed since OpenStack 2023.1
                # Can be removed once nova/+bug/2023035 and
                # nova/+bug/2039803 are fixed.
                'workarounds': {
                    'skip_cpu_compare_on_dest': True,
                },
                'vnc': {
                    'novncproxy_base_url': self._get_novncproxy_base_url(),
                },
                'oslo_messaging_notifications': {
                    'transport_url':
                        self._get_rabbit_notification_url('/nova')
                },
                'notifications': {
                    'notification_format': self._get_notification_format(),
                },
            },
            'overrides': {
                'nova_compute': {
                    'hosts': self._get_per_host_overrides()
                }
            },
        }

        if cluster_host_subnet:
            overrides.update({
                'libvirt': {
                    'live_migration_network_cidr': cluster_host_subnet,
                },
                'hypervisor': {
                    'host_network_cidr': cluster_host_subnet,
                },
            })
        else:
            LOG.warning(
                "Could not determine the cluster-host subnet. Leaving Nova "
                "network CIDRs at chart defaults."
            )

        if self._ceph_enabled:
            ceph_uuid = get_ceph_fsid()
            if ceph_uuid:
                overrides['ceph']['cinder'] = {
                    'secret_uuid': ceph_uuid,
                }
                overrides['nova']['libvirt'] = {
                    'rbd_secret_uuid': ceph_uuid,
                }

        # Add the multipath config to nova.conf libvirt section
        overrides['nova']['libvirt']['volume_use_multipath'] = self._enable_multipath()

        if self._is_openstack_https_ready(self.SERVICE_NAME):
            overrides = self._update_overrides(overrides, {
                'nova': {
                    'keystone_authtoken': {
                        'cafile': self.get_ca_file(),
                    },
                    'cinder': {
                        'cafile': self.get_ca_file(),
                    },
                    'glance': {
                        'cafile': self.get_ca_file(),
                    },
                    'keystone': {
                        'cafile': self.get_ca_file(),
                    },
                    'neutron': {
                        'cafile': self.get_ca_file(),
                    },
                    'placement': {
                        'cafile': self.get_ca_file(),
                    },
                    'ironic': {
                        'cafile': self.get_ca_file(),
                    },
                }
            })

        # On AIO-SX the global K8s drain budget is consumed by other pods
        # before nova-compute receives SIGTERM, leaving the Nova manager's
        # default 160s sleep exceeding sysinv's hardcoded 150s drain timeout.
        # Set manager_shutdown_timeout to 60s so Nova exits cleanly within
        # the remaining budget. Not applied on other topologies where the
        # drain path is not used.
        if utils.is_aio_simplex_system(self.dbapi):
            overrides = self._update_overrides(overrides, {
                'nova': {
                    'DEFAULT': {
                        'manager_shutdown_timeout': app_constants.AIO_SX_NOVA_MANAGER_SHUTDOWN_TIMEOUT,
                    },
                }
            })

        return overrides

    def _get_secrets_overrides(self):
        return {
            'tls': {
                'compute_metadata': {
                    'metadata': {
                        'public': 'nova-tls-public'
                    }
                }
            }
        }

    def _enable_multipath(self):
        """
        Check whether multipath should be enabled.

        This method verifies whether iSCSI and/or Fibre Channel (FC)
        storage backends are available and enabled. ESB backends are
        checked first; if any active ESB entry declares protocol: iscsi
        or protocol: fcp, multipath is enabled immediately. Otherwise
        falls back to checking the strict NetApp iSCSI/FC backends.

        Returns:
            bool: True if at least one iSCSI or FC backend is active.
                  False if no compatible backend is found.
        """
        # Check ESB backends first
        backends_conf = get_backends_conf()
        for entry in backends_conf.values():
            if entry.get('protocol', '') in app_constants.MULTIPATH_PROTOCOLS:
                return True

        # Fall back to strict NetApp backends
        backends = check_netapp_backends()
        self._iscsi_enabled = backends.get("netapp-iscsi", False)
        self._fc_enabled = backends.get("netapp-fc", False)

        return self._iscsi_enabled or self._fc_enabled
