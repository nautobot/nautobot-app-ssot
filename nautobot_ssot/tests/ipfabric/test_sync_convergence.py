"""Test that a second sync of unchanged data reports nothing to do.

A sync that keeps reporting the same change every run is as much a defect as one that fails: it
writes to the change log forever, and it hides the changes that matter. Neither adapter's tests can
catch it, because it comes from the two disagreeing about how to describe the same object.

The check is the whole point here: sync once into an empty Nautobot, load Nautobot again, and diff
against the same source. Anything the second diff reports is a disagreement, and the attribute it
names is the one to look at.
"""

import json
import unittest.mock
from collections import defaultdict

from diffsync.enum import DiffSyncFlags
from django.apps import apps as global_apps
from ipfabric.models.device import Device as IPFDevice
from nautobot.apps.testing import TestCase
from nautobot.dcim.models import Device, Interface, Location, LocationType
from nautobot.extras.management import populate_status_choices
from nautobot.extras.models import JobResult, Status, Tag
from nautobot.ipam.choices import PrefixTypeChoices
from nautobot.ipam.models import VLAN, IPAddress, Prefix, get_default_namespace

from nautobot_ssot.integrations.ipfabric.diffsync.adapter_ipfabric import IPFabricDiffSync
from nautobot_ssot.integrations.ipfabric.diffsync.adapter_nautobot import NautobotDiffSync
from nautobot_ssot.integrations.ipfabric.jobs import IpFabricDataSource
from nautobot_ssot.integrations.ipfabric.signals import nautobot_database_ready_callback
from nautobot_ssot.integrations.ipfabric.sync_scope import REGISTRY
from nautobot_ssot.integrations.ipfabric.utilities.utils import job_scoped_cache

FIXTURES = "./nautobot_ssot/tests/ipfabric/fixtures"


def load_json(path):
    """Load a json fixture."""
    with open(path, encoding="utf-8") as file:
        return json.loads(file.read())


class SyncConvergenceTestCase(TestCase):  # pylint: disable=too-many-public-methods
    """Sync the fixtures in twice and require the second run to find nothing to change."""

    databases = ("default", "job_logs")

    def setUp(self):
        populate_status_choices()
        # The integration's own `nautobot_database_ready` signal makes the "Site" LocationType, the
        # SSoT Tags and the custom fields the sync stamps. It runs at migrate time only when the
        # integration is enabled, so a test database built with it disabled has none of them. Run
        # here so that this starts from the state a deployment is in either way.
        nautobot_database_ready_callback(sender=None, apps=global_apps)
        job_scoped_cache.clear_all()
        self.addCleanup(job_scoped_cache.clear_all)
        self.sites = load_json(f"{FIXTURES}/get_sites.json")
        self.devices = load_json(f"{FIXTURES}/get_device_inventory.json")
        self.vlans = load_json(f"{FIXTURES}/get_vlans.json")
        self.interfaces = load_json(f"{FIXTURES}/get_interface_inventory.json")
        self.stacks = load_json(f"{FIXTURES}/get_stack_members.json")
        # The addresses IP Fabric reports for the interfaces above, with the subnet each sits in.
        self.networks = [
            {"net": "10.10.0.0/24", "sn": "a000a02", "ip": "10.10.0.10"},
            {"net": "10.11.0.0/25", "sn": "a000a01", "ip": "10.11.0.10"},
        ]

    def ipf_client(self):
        """Return a mock IPFClient serving the fixtures."""
        client = unittest.mock.MagicMock()
        client.inventory.sites.all.return_value = self.sites
        client.devices.by_site = defaultdict(list)
        for device in self.devices:
            client.devices.by_site[device["siteName"]].append(IPFDevice(**device))  # pylint: disable=no-member
        client.fetch_all = unittest.mock.MagicMock(
            side_effect=(lambda table: self.vlans if table == "tables/vlan/site-summary" else "")
        )
        client.inventory.interfaces.all.return_value = self.interfaces
        client.technology.addressing.managed_ip_ipv4.all.return_value = self.networks
        client.technology.platforms.stacks_members.all.return_value = self.stacks
        client.technology.interfaces.connectivity_matrix.all.return_value = []
        return client

    def job(self):
        """Return a job with a real JobResult, since the adapters log through it."""
        job = IpFabricDataSource()
        job.job_result = JobResult.objects.create(name=job.class_path, task_name="convergence", worker="default")
        job.logger = unittest.mock.MagicMock()
        job.debug = False
        return job

    def source(self, job, scope):
        """Return a loaded IP Fabric adapter."""
        adapter = IPFabricDiffSync(job=job, sync=None, client=self.ipf_client(), location_filter=None, scope=scope)
        adapter.load()
        return adapter

    def destination(self, job, scope, bulk_write_mode=False, source=None):
        """Return a loaded Nautobot adapter.

        Handed what the source recorded while loading, as the job does: what one side reports as
        absent the other has to report as absent too, or the difference is diffed on every run and
        never settles.
        """
        adapter = NautobotDiffSync(
            job=job,
            sync=unittest.mock.MagicMock(),
            sync_ipfabric_tagged_only=False,
            location_filter=None,
            bulk_write_mode=bulk_write_mode,
            scope=scope,
            addresses_without_a_subnet=source.addresses_without_a_subnet if source else None,
            interfaces_without_admin_state=source.interfaces_without_admin_state if source else None,
            devices_without_a_hardware_serial=(source.devices_without_a_hardware_serial if source else None),
            interfaces_without_a_type=source.interfaces_without_a_type if source else None,
        )
        adapter.load()
        return adapter

    def sync_once(self, bulk_write_mode=False):
        """Sync the fixtures into Nautobot, and return the summary of what it did."""
        job = self.job()
        scope = REGISTRY.scope_from_job_kwargs({})
        source = self.source(job, scope)
        destination = self.destination(job, scope, bulk_write_mode=bulk_write_mode, source=source)
        destination.sync_from(source, flags=DiffSyncFlags.CONTINUE_ON_FAILURE)
        return job

    def remaining_diff(self):
        """Return the summary of a diff taken against a freshly loaded Nautobot."""
        job = self.job()
        scope = REGISTRY.scope_from_job_kwargs({})
        source = self.source(job, scope)
        destination = self.destination(job, scope, source=source)
        return destination.diff_from(source)

    def changed_attributes(self, diff):
        """Return the attribute names the diff reports as changing, by model."""
        changed = defaultdict(set)
        for element in diff.get_children():
            self.collect(element, changed)
        return {model: sorted(names) for model, names in changed.items() if names}

    def collect(self, element, changed):
        """Walk a diff element and its children, recording the attributes reported as changed."""
        for attrs in element.get_attrs_diffs().values():
            if isinstance(attrs, dict):
                changed[element.type].update(attrs)
        for child in element.get_children():
            self.collect(child, changed)

    def address_state(self):
        """Return every address on every Interface, as `device:interface -> [address, ...]`."""
        state = defaultdict(list)
        for interface in Interface.objects.all().prefetch_related("ip_addresses"):
            for address in interface.ip_addresses.all():
                state[f"{interface.device.name}:{interface.name}"].append(str(address.address))
        return {key: sorted(value) for key, value in state.items()}

    def test_a_vlan_that_predates_the_group_is_adopted_by_a_real_sync(self):
        """The adoption through the adapters rather than by calling `update` directly.

        A VLAN Nautobot already holds ungrouped is what an estate upgrades into, and the Nautobot
        side has to report it as ungrouped for the diff to carry the adoption at all.
        """
        reported = self.vlans[0]
        location_type = LocationType.objects.get(name="Site")
        location = Location.objects.create(
            name=reported["siteName"], location_type=location_type, status=Status.objects.get(name="Active")
        )
        predating = VLAN.objects.create(
            name=reported["vlanName"], vid=reported["vlanId"], status=Status.objects.get(name="Active")
        )
        predating.locations.add(location)
        self.assertIsNone(predating.vlan_group, "It starts outside any group, as an upgrade finds it.")

        # What the Nautobot side reports before anything is written: ungrouped, so the diff says so.
        loaded = self.destination(self.job(), REGISTRY.scope_from_job_kwargs({})).get(
            "vlan", {"vid": reported["vlanId"], "location": reported["siteName"]}
        )
        self.assertFalse(loaded.in_vlan_group)

        self.sync_once()

        predating.refresh_from_db()
        self.assertIsNotNone(predating.vlan_group, "A real sync has to adopt it, not just `update`.")
        self.assertEqual(predating.vlan_group.name, reported["siteName"])

    def test_adopting_a_vlan_settles_rather_than_diffing_every_run(self):
        """The adoption is only correct if the next run finds nothing left to do."""
        reported = self.vlans[0]
        location_type = LocationType.objects.get(name="Site")
        location = Location.objects.create(
            name=reported["siteName"], location_type=location_type, status=Status.objects.get(name="Active")
        )
        predating = VLAN.objects.create(
            name=reported["vlanName"], vid=reported["vlanId"], status=Status.objects.get(name="Active")
        )
        predating.locations.add(location)

        self.sync_once()
        diff = self.remaining_diff()

        self.assertNotIn(
            "in_vlan_group",
            self.changed_attributes(diff).get("vlan", []),
            f"The adoption is reported again on the next run: {diff.str()}",
        )

    def test_two_vlans_of_one_name_at_a_location_settle_rather_than_diffing_every_run(self):
        """A group holds one VLAN of a name, so the second stays outside it, and that has to settle.

        Both sides have to agree the second cannot be filed, or it is diffed and re-reported on
        every run for as long as the duplicate name exists.
        """
        site = self.vlans[0]["siteName"]
        self.vlans = [
            {"siteName": site, "vlanName": "shared", "vlanId": 101, "dscr": ""},
            {"siteName": site, "vlanName": "shared", "vlanId": 102, "dscr": ""},
        ]

        self.sync_once()
        diff = self.remaining_diff()

        filed = {vlan.vid: vlan.vlan_group for vlan in VLAN.objects.filter(vid__in=(101, 102))}
        self.assertEqual(len(filed), 2, "Both VLANs are synced; the name clash is not a reason to drop one.")
        self.assertEqual(
            sorted(group is None for group in filed.values()),
            [False, True],
            f"Exactly one of the pair can be filed under the group: {filed}",
        )
        self.assertNotIn(
            "in_vlan_group",
            self.changed_attributes(diff).get("vlan", []),
            f"The pair is re-diffed on every run: {diff.str()}",
        )

    def test_a_second_sync_of_unchanged_data_reports_nothing(self):
        """Anything reported here is the two adapters describing one object differently."""
        self.sync_once()

        diff = self.remaining_diff()

        self.assertEqual(
            self.changed_attributes(diff),
            {},
            f"Second sync still reports changes: {diff.str()}",
        )

    def test_a_second_sync_reports_nothing_in_bulk_write_mode_either(self):
        """The batched path has to land the same values the per-object one does."""
        self.sync_once(bulk_write_mode=True)

        diff = self.remaining_diff()

        self.assertEqual(
            self.changed_attributes(diff),
            {},
            f"Second sync after a bulk write still reports changes: {diff.str()}",
        )

    def test_a_second_sync_reports_nothing_when_nautobot_held_another_mask(self):
        """The situation a real estate is in: the address exists, under a mask of its own.

        IP Fabric reports the subnet an address sits in, and Nautobot reports the mask on the address
        row, so the two disagree until one of them is written.
        """
        prefix, _ = Prefix.objects.get_or_create(
            prefix="10.10.0.0/16",
            namespace=get_default_namespace(),
            defaults={"status": Status.objects.get(name="Active"), "type": PrefixTypeChoices.TYPE_NETWORK},
        )
        held = IPAddress(address="10.10.0.10/16", parent=prefix, status=Status.objects.get(name="Active"))
        held.validated_save()

        self.sync_once()
        diff = self.remaining_diff()

        self.assertEqual(
            self.changed_attributes(diff),
            {},
            f"Second sync still reports changes: {diff.str()}",
        )

    def test_an_interface_reports_one_address_after_a_sync(self):
        """Nautobot reports whichever address comes back first, so a second one makes the diff flap."""
        self.sync_once()

        addressed = {key: value for key, value in self.address_state().items() if value}

        self.assertTrue(addressed, "Expected the fixtures to put an address on at least one Interface.")
        for interface, addresses in addressed.items():
            self.assertEqual(len(addresses), 1, f"{interface} holds {addresses}")

    def login_on(self, hostname, address):
        """Point a Device's login address at `address`, as IP Fabric would report it."""
        for device in self.devices:
            if device["hostname"] == hostname:
                device["loginIpv4"] = address

    def test_a_primary_that_moves_to_another_address_settles(self):
        """The demotion and the promotion are separate models, and DiffSync orders neither.

        Cleared outright, the demotion could undo the promotion and leave the Device with no
        primary at all; not cleared at all, the Device would keep pointing at the old one.
        """
        # Two addresses on one Interface, the first of them logged in on.
        self.networks = [
            {"net": "10.10.0.0/24", "sn": "a000a02", "ip": "10.10.0.10", "intName": "Gi4"},
            {"net": "10.10.0.0/24", "sn": "a000a02", "ip": "10.10.0.20", "intName": "Gi4"},
        ]
        self.login_on("jcy-rtr-02", "10.10.0.10")
        self.sync_once()
        device = Device.objects.get(name="jcy-rtr-02")
        self.assertEqual(str(device.primary_ip4.host), "10.10.0.10")

        # IP Fabric now logs in on the other address of the same Interface.
        self.login_on("jcy-rtr-02", "10.10.0.20")

        self.sync_once()

        device.refresh_from_db()
        self.assertEqual(str(device.primary_ip4.host), "10.10.0.20")
        self.assertEqual(self.changed_attributes(self.remaining_diff()), {}, "The moved primary did not settle.")

    def test_a_primary_that_stops_being_reported_is_cleared(self):
        """IP Fabric no longer logs in on it, so Nautobot must stop calling it the primary."""
        self.networks = [{"net": "10.10.0.0/24", "sn": "a000a02", "ip": "10.10.0.10", "intName": "Gi4"}]
        self.login_on("jcy-rtr-02", "10.10.0.10")
        self.sync_once()
        self.assertIsNotNone(Device.objects.get(name="jcy-rtr-02").primary_ip4)

        # A Device IP Fabric reports no login address for at all.
        self.login_on("jcy-rtr-02", None)

        self.sync_once()

        device = Device.objects.get(name="jcy-rtr-02")
        self.assertIsNone(device.primary_ip4, "The Device still points at an address it no longer logs in on.")
        self.assertEqual(self.changed_attributes(self.remaining_diff()), {}, "The cleared primary did not settle.")

    def test_a_changed_subnet_mask_is_applied_and_then_settles(self):
        """The reported case: the Interface exists and only the subnet mask disagrees.

        IP Fabric reports the mask of the subnet an address sits in, so a subnet re-described in IP
        Fabric changes that mask while the address in Nautobot keeps the old one. The run that sees
        the difference has to apply it, or every later run reports it again.
        """
        self.sync_once()
        # IP Fabric now describes the same address as sitting in a narrower subnet.
        self.networks = [
            dict(entry, net="10.10.0.0/25") if entry["ip"] == "10.10.0.10" else entry for entry in self.networks
        ]

        first = self.remaining_diff()
        self.assertEqual(
            self.changed_attributes(first),
            {"interface_address": ["mask_length"]},
            "Expected the narrower subnet to be reported, on the address rather than the Interface.",
        )

        self.sync_once()
        second = self.remaining_diff()

        self.assertEqual(
            self.changed_attributes(second),
            {},
            f"Applied once, the mask still differs: {second.str()}",
        )

    def test_a_change_is_applied_to_a_device_this_integration_did_not_tag(self):
        """With Sync Tagged Only off, Nautobot loads untagged Devices, so writes must reach them.

        Resolving the Device for a write matched on the Tag whatever the option said, and a miss is
        reported as a warning rather than an error, so the change was reported on every run and
        quietly never applied.
        """
        self.sync_once()
        device = Device.objects.get(name="jcy-rtr-02")
        device.tags.remove(Tag.objects.get(name="SSoT Synced from IPFabric"))
        self.networks = [
            dict(entry, net="10.10.0.0/25") if entry["ip"] == "10.10.0.10" else entry for entry in self.networks
        ]

        self.sync_once()
        diff = self.remaining_diff()

        self.assertEqual(
            self.changed_attributes(diff),
            {},
            f"An untagged Device never has the change applied: {diff.str()}",
        )

    def test_one_address_reported_with_two_subnets_does_not_oscillate(self):
        """IP Fabric describes a subnet per device, so a shared address can be given two of them.

        `managed_ip_ipv4` is indexed by serial number, so the same address carries whatever subnet
        each device reports for it. Nautobot holds one mask per address, so two Interfaces sharing
        that address cannot both have the mask they were reported with, and each run rewrites what
        the last one wrote.
        """
        shared = "10.10.0.10"
        self.interfaces = self.interfaces + [
            {
                "id": "99999999",
                "hostname": "jcy-rtr-01",
                "sn": "a000a01",
                "intName": "Gi9",
                "dscr": None,
                "mac": "5254.0090.4b0b",
                "duplex": "full",
                "speed": 1000000000,
                "media": None,
                "mtu": 1500,
                "primaryIp": shared,
            }
        ]
        # The same address, in a different subnet according to each device.
        self.networks = [
            {"net": "10.10.0.0/24", "sn": "a000a02", "ip": shared},
            {"net": "10.10.0.0/25", "sn": "a000a01", "ip": shared},
        ]

        self.sync_once()
        self.sync_once()
        diff = self.remaining_diff()

        self.assertEqual(
            self.changed_attributes(diff),
            {},
            f"One address reported with two subnets never settles: {diff.str()}",
        )
