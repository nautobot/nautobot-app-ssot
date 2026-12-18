"""Tests for IP addresses that Proxmox VE no longer reports, which the sync deletes or retires."""

from diffsync.enum import DiffSyncFlags
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import Device, Interface
from nautobot.extras.models import CustomField, Note, Relationship, RelationshipAssociation, Role, Status, Tag
from nautobot.ipam.choices import IPAddressTypeChoices
from nautobot.ipam.models import IPAddress, Namespace
from nautobot.tenancy.models import Tenant
from nautobot.virtualization.models import Cluster, ClusterType, VirtualMachine, VMInterface

from nautobot_ssot.integrations.proxmox.diffsync.models.proxmox import config_vm_filter, has_data_added_in_nautobot

from .proxmox_fixtures import (
    ProxmoxSyncTestMixin,
    _get_device_interface_dict,
    _get_node_device_dict,
    _get_virtual_machine_dict,
    _get_vm_interface_dict,
    _test_vm_key,
    create_default_proxmox_config,
)


class RollbackCase(Exception):
    """Raised to roll back the transaction of one subTest case."""


class VMSyncMixin(ProxmoxSyncTestMixin):
    """Sync VM `web01` with chosen IP addresses on its interface `net0`."""

    def _sync_vm(self, hosts, config=None, flags=DiffSyncFlags.NONE, **nb_kwargs):
        """Sync VM `web01` with interface `net0` holding the given IP addresses.

        Args:
            hosts (list[str]): IP addresses on `net0`. An empty list syncs the VM without IP addresses.
            config (Optional[SSOTProxmoxConfig]): The config to sync. Defaults to the test config.
            flags (DiffSyncFlags): Flags for the sync.
            **nb_kwargs: Extra arguments for the Nautobot adapter, such as `unread_ip_vmids`.
        """
        config = config or self.config
        source = self._source(config)
        self._seed_cluster(source)
        tenant_name = config.default_tenant.name if config.default_tenant else None
        vm = source.virtual_machine(
            **_get_virtual_machine_dict(
                {"name": "web01", "vmid": 100, "proxmox_config__name": config.name, "tenant__name": tenant_name}
            )
        )
        interface = source.interface(**_get_vm_interface_dict({"name": "net0", "vm_key": _test_vm_key("web01")}))
        source.add(vm)
        source.add(interface)
        vm.add_child(interface)
        if hosts:
            source.add(
                source.prefix(
                    network="10.0.10.0",
                    prefix_length=24,
                    namespace__name="Global",
                    status__name="Active",
                    type="network",
                )
            )
        for host in hosts:
            source.add(
                source.ip_address(
                    host=host,
                    mask_length=24,
                    namespace__name="Global",
                    status__name="Active",
                    vm_interfaces=[{"name": "net0", "vm_key": _test_vm_key("web01")}],
                    interfaces=[],
                )
            )
        source.sync_to(self._nb_adapter(config=config, **nb_kwargs), flags=flags)

    @staticmethod
    def _net0_hosts():
        """Return the IP addresses on `web01`'s `net0`.

        Returns:
            list[str]: The hosts, sorted.
        """
        return sorted(
            IPAddress.objects.filter(
                vm_interfaces__virtual_machine__name="web01", vm_interfaces__name="net0"
            ).values_list("host", flat=True)
        )


class TestProxmoxIPRetirement(VMSyncMixin, TestCase):  # pylint: disable=too-many-ancestors
    """VM `web01` has `10.0.10.50` on `net0`; later syncs report other addresses."""

    def setUp(self):
        """Sync `web01` with `10.0.10.50`."""
        super().setUp()
        self._sync_vm(["10.0.10.50"])

    def test_ip_without_added_data_deleted(self):
        """An IP address with only synced data is deleted when Proxmox VE stops reporting it."""
        self._sync_vm(["10.0.10.60"])

        self.assertFalse(IPAddress.objects.filter(host="10.0.10.50").exists())
        self.assertEqual(self._net0_hosts(), ["10.0.10.60"])

    def test_ip_with_added_data_retired(self):
        """An IP address with a DNS name is kept, removed from the interface, and marked Deprecated."""
        IPAddress.objects.filter(host="10.0.10.50").update(dns_name="web01.example.com")

        self._sync_vm(["10.0.10.60"])

        retired = IPAddress.objects.get(host="10.0.10.50")
        self.assertEqual(retired.status.name, "Deprecated")
        self.assertEqual(retired.dns_name, "web01.example.com")
        self.assertFalse(retired.vm_interfaces.exists())
        self.assertEqual(self._net0_hosts(), ["10.0.10.60"])

    def test_retired_ip_reported_again_reactivated(self):
        """A retired IP address that Proxmox VE reports again is reassigned and gets its status back."""
        original = IPAddress.objects.get(host="10.0.10.50")
        IPAddress.objects.filter(pk=original.pk).update(dns_name="web01.example.com")
        self._sync_vm(["10.0.10.60"])

        self._sync_vm(["10.0.10.50"])

        reactivated = IPAddress.objects.get(host="10.0.10.50")
        self.assertEqual(reactivated.pk, original.pk)
        self.assertEqual(reactivated.status.name, "Active")
        self.assertEqual(reactivated.dns_name, "web01.example.com")
        self.assertEqual(self._net0_hosts(), ["10.0.10.50"])

    def test_missing_removed_status_fails_only_that_ip(self):
        """Without a `REMOVED` status, the IP address is left unchanged and the sync continues with other objects."""
        IPAddress.objects.filter(host="10.0.10.50").update(dns_name="web01.example.com")
        type(self.config).objects.filter(pk=self.config.pk).update(default_ip_status_map={"PREFERRED": "Active"})
        self.config.refresh_from_db()

        self._sync_vm(["10.0.10.60"], flags=DiffSyncFlags.CONTINUE_ON_FAILURE)

        kept = IPAddress.objects.get(host="10.0.10.50")
        self.assertEqual(kept.status.name, "Active")
        self.assertEqual(self._net0_hosts(), ["10.0.10.50", "10.0.10.60"])

    def test_added_data_detected(self):
        """Each kind of data added in Nautobot makes `has_data_added_in_nautobot` return `True`."""
        ip_ct = ContentType.objects.get_for_model(IPAddress)
        active = Status.objects.get(name="Active")

        def set_field(name, value):
            return lambda ip: IPAddress.objects.filter(pk=ip.pk).update(**{name: value})

        def add_tag(ip):
            tag = Tag.objects.create(name="Engineer tag")
            tag.content_types.add(ip_ct)
            ip.tags.add(tag)

        def set_role(ip):
            role = Role.objects.create(name="Proxmox test IP role")
            role.content_types.add(ip_ct)
            IPAddress.objects.filter(pk=ip.pk).update(role=role)

        def set_custom_field(ip):
            field = CustomField.objects.create(key="owner", label="Owner", type="text")
            field.content_types.add(ip_ct)
            ip.refresh_from_db()
            ip.cf["owner"] = "network team"
            ip.save()

        def add_relationship(ip):
            relationship = Relationship.objects.create(
                label="IP owner",
                key="ip_owner",
                source_type=ip_ct,
                destination_type=ContentType.objects.get_for_model(Tenant),
                type="one-to-many",
            )
            RelationshipAssociation.objects.create(
                relationship=relationship, source=ip, destination=Tenant.objects.create(name="Owner")
            )

        def add_unmanaged_interface(ip):
            vm = VirtualMachine.objects.get(name="web01")
            VMInterface.objects.create(virtual_machine=vm, name="eth9", status=active).add_ip_addresses(ip)

        def set_unmanaged_primary(ip):
            vm = VirtualMachine.objects.create(name="hand-made", cluster=Cluster.objects.first(), status=active)
            VirtualMachine.objects.filter(pk=vm.pk).update(primary_ip4=ip)

        def set_nat_inside(ip):
            inside = IPAddress.objects.create(address="10.0.10.99/24", status=active, namespace=ip.parent.namespace)
            IPAddress.objects.filter(pk=ip.pk).update(nat_inside=inside)

        cases = {
            "DNS name": set_field("dns_name", "web01.example.com"),
            "description": set_field("description", "Load balancer VIP"),
            "tenant": lambda ip: IPAddress.objects.filter(pk=ip.pk).update(tenant=Tenant.objects.create(name="T1")),
            "role": set_role,
            "NAT inside": set_nat_inside,
            "type": set_field("type", IPAddressTypeChoices.TYPE_DHCP),
            "tag": add_tag,
            "custom field": set_custom_field,
            "relationship": add_relationship,
            "note": lambda ip: Note.objects.create(assigned_object=ip, note="Reserved for the VIP"),
            "unmanaged interface": add_unmanaged_interface,
            "unmanaged primary IP": set_unmanaged_primary,
        }
        self.assertFalse(has_data_added_in_nautobot(IPAddress.objects.get(host="10.0.10.50"), self.config))
        for name, add_data in cases.items():
            with self.subTest(name):
                try:
                    # Each case runs in its own transaction, which is rolled back so the next case starts clean.
                    with transaction.atomic():
                        add_data(IPAddress.objects.get(host="10.0.10.50"))
                        ip_address = IPAddress.objects.get(host="10.0.10.50")
                        self.assertTrue(has_data_added_in_nautobot(ip_address, self.config))
                        raise RollbackCase
                except RollbackCase:
                    pass

    def test_vm_with_unread_ips_keeps_ips(self):
        """A VM whose guest agent did not answer keeps its IP addresses."""
        self._sync_vm([], unread_ip_vmids={100})

        self.assertEqual(self._net0_hosts(), ["10.0.10.50"])

    def test_primary_ip_kept_only_when_ips_unread(self):
        """A VM whose IP addresses were not read keeps its primary IP; otherwise the primary IP comes from Proxmox."""
        ip_address = IPAddress.objects.get(host="10.0.10.50")
        for unread_ip_vmids, expected in (({100}, ip_address), (set(), None)):
            with self.subTest(unread_ip_vmids=unread_ip_vmids):
                VirtualMachine.objects.filter(name="web01").update(primary_ip4=ip_address)

                self._sync_vm(["10.0.10.50"], unread_ip_vmids=unread_ip_vmids)

                self.assertEqual(VirtualMachine.objects.get(name="web01").primary_ip4, expected)

    def test_cluster_filtered_run_keeps_ips_of_other_clusters(self):
        """A run filtered to another cluster does not touch the IP addresses of VMs outside the filter."""
        other_cluster = Cluster.objects.create(name="OtherCluster", cluster_type=ClusterType.objects.first())
        source = self._source()
        self._seed_cluster(source)
        # The source adapter sets `vms_in_scope=False` when its cluster is not in the filter, and the job passes that
        # value to the Nautobot adapter.
        source.sync_to(
            self._nb_adapter(cluster_filters=Cluster.objects.filter(pk=other_cluster.pk), vms_in_scope=False)
        )

        self.assertEqual(self._net0_hosts(), ["10.0.10.50"])

    def test_other_config_ips_kept(self):
        """A config that shares the namespace does not delete another config's IP addresses."""
        other_config = create_default_proxmox_config(name="OtherConfig")
        source = self._source(other_config)
        self._seed_cluster(source)
        source.sync_to(self._nb_adapter(config=other_config))

        self.assertEqual(self._net0_hosts(), ["10.0.10.50"])

    @staticmethod
    def _other_config():
        """Create a second config whose VMs get their own tenant, so its `web01` can share the test cluster.

        Returns:
            SSOTProxmoxConfig: The second config.
        """
        other_config = create_default_proxmox_config(name="OtherConfig")
        other_config.default_tenant = Tenant.objects.create(name="Other team")
        other_config.validated_save()
        return other_config

    def test_ip_linked_to_own_config_vm_with_same_name(self):
        """Two configs with a VM `web01` and interface `net0` each link their IP address to their own VM."""
        other_config = self._other_config()
        self._sync_vm(["10.0.10.50"])
        self._sync_vm(["10.0.10.60"], config=other_config)

        for config, host in ((self.config, "10.0.10.50"), (other_config, "10.0.10.60")):
            with self.subTest(config=config.name):
                vm = VirtualMachine.objects.get(**config_vm_filter(config))
                self.assertEqual(
                    list(IPAddress.objects.filter(vm_interfaces__virtual_machine=vm).values_list("host", flat=True)),
                    [host],
                )

    def test_ip_shared_by_two_configs(self):
        """An IP address that two configs report is linked to both, and kept while one of them still reports it."""
        other_config = self._other_config()
        own_vm = VirtualMachine.objects.get(**config_vm_filter(self.config))
        self._sync_vm(["10.0.10.50"], config=other_config)
        other_vm = VirtualMachine.objects.get(**config_vm_filter(other_config))
        self._sync_vm(["10.0.10.50"])

        ip_address = IPAddress.objects.get(host="10.0.10.50")
        linked_vms = set(ip_address.vm_interfaces.values_list("virtual_machine", flat=True))
        self.assertEqual(linked_vms, {own_vm.pk, other_vm.pk})

        self._sync_vm([])

        ip_address.refresh_from_db()
        self.assertEqual(set(ip_address.vm_interfaces.values_list("virtual_machine", flat=True)), {other_vm.pk})
        self.assertEqual(ip_address.status.name, "Active")

    def test_ips_on_node_not_loaded_by_source_kept(self):
        """IP addresses of a node the source adapter did not load, for example an offline node, are kept."""
        source = self._source()
        self._seed_cluster(source)
        device = source.device(**_get_node_device_dict({"name": "pve1"}))
        interface = source.device_interface(**_get_device_interface_dict({"name": "vmbr0", "device__name": "pve1"}))
        source.add(device)
        source.add(interface)
        device.add_child(interface)
        source.add(
            source.ip_address(
                host="10.0.10.1",
                mask_length=24,
                namespace__name="Global",
                status__name="Active",
                vm_interfaces=[],
                interfaces=[{"name": "vmbr0", "device__name": "pve1"}],
            )
        )
        source.sync_to(self._nb_adapter())

        offline_source = self._source()
        self._seed_cluster(offline_source)
        offline_source.sync_to(self._nb_adapter(synced_node_names=[]))

        node = Device.objects.get(name="pve1")
        self.assertTrue(IPAddress.objects.filter(host="10.0.10.1", interfaces__device=node).exists())


class TestProxmoxIPLinksToOtherInterfaces(VMSyncMixin, TestCase):  # pylint: disable=too-many-ancestors
    """VM `web01` runs a virtual appliance that Device Onboarding also added as Device `fw01`."""

    def setUp(self):
        """Add the onboarded Device `fw01` with `10.0.10.70` on `port1` as its primary IP."""
        super().setUp()
        active = Status.objects.get(name="Active")
        self.device = Device.objects.create(
            name="fw01",
            device_type=self.config.default_device_type,
            role=self.config.default_device_role,
            location=self.config.default_location,
            status=active,
        )
        self.port1 = Interface.objects.create(device=self.device, name="port1", type="virtual", status=active)
        self._sync_vm(["10.0.10.50"])
        self.ip_address = IPAddress(
            address="10.0.10.70/24", status=active, namespace=Namespace.objects.get(name="Global")
        )
        self.ip_address.validated_save()
        self.port1.add_ip_addresses(self.ip_address)
        self.device.primary_ip4 = self.ip_address
        self.device.validated_save()

    def test_adopted_ip_keeps_link_to_onboarded_interface(self):
        """Updating the appliance's hand-made IP address links it to `net0` and keeps `port1` and the primary IP."""
        for _ in range(2):
            self._sync_vm(["10.0.10.50", "10.0.10.70"])

        self.ip_address.refresh_from_db()
        self.assertEqual(list(self.ip_address.interfaces.all()), [self.port1])
        self.assertEqual(list(self.ip_address.vm_interfaces.values_list("name", flat=True)), ["net0"])
        self.device.refresh_from_db()
        self.assertEqual(self.device.primary_ip4, self.ip_address)
        self.device.validated_save()

    def test_retired_ip_keeps_link_to_onboarded_interface(self):
        """An IP address linked to an onboarded interface is retired, not deleted, and keeps that link."""
        self._sync_vm(["10.0.10.50", "10.0.10.70"])

        self._sync_vm(["10.0.10.50"])

        self.ip_address.refresh_from_db()
        self.assertEqual(self.ip_address.status.name, "Deprecated")
        self.assertEqual(list(self.ip_address.interfaces.all()), [self.port1])
        self.assertFalse(self.ip_address.vm_interfaces.exists())
