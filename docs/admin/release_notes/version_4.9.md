# v4.9 Release Notes

This document describes all new features and changes in the release. The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/) and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Release Overview

This release fixes three security advisories. Upgrading is recommended for all users, and for users of the ServiceNow or Itential integrations in particular.

**Some existing setups behave differently after the upgrade:**

- The ServiceNow integration now picks its authentication method from the credentials it is given. A Secrets Group that holds a REST Token, Key or Secret now uses API key or OAuth authentication instead of a username and password.
- The CloudVision custom fields have moved to the Advanced tab of the Device detail page. A CloudVision panel shows them on Devices that have the CloudVision Platform.
- Code that imported the sync scope helpers from `nautobot_ssot.integrations.ipfabric.sync_scope` needs to use `nautobot_ssot.utils.sync_scope` instead.
- On Python 3.10, the locked `pillow`, `dnspython` and `social-auth-core` versions stay at their previous versions, because the fixed versions need Python 3.11 or later.

**Highlights:**

- Any sync job can now offer a toggle on its form for each object type, using `nautobot_ssot.utils.sync_scope`.
- Jobs can set `save_diff = False` to skip storing the diff on the Sync record of a real sync. The Diff tab on the Sync detail page has collapse and expand controls.
- The ServiceNow integration adds API key and OAuth 2.0 authentication, an optional External Integration on the Job, and support for instances outside the service-now.com domain. Records that ServiceNow refuses to create, update or delete are now logged and no longer stop the sync.
- The Infoblox integration can delete Prefixes that were removed from Infoblox (opt-in). It now loads every page of network containers and networks, and no longer deletes IP Addresses under a filter entry that Infoblox returned no prefixes for.
- New filters choose what gets synced: Devices by hostname in Arista CloudVision, Virtual Machines by name in vSphere, and Devices by device group in LibreNMS.
- The DNA Center job has a Location Override that assigns every imported Device to one Location.
- Bootstrap YAML files can be split into one file per top-level key, and Bootstrap Secrets accept any secrets provider installed in Nautobot.
- The documentation screenshots now show the Nautobot 3.x UI, and the developer docs have new pages on creating an app, best practices and testing.

<!-- towncrier release notes start -->

## [v4.9.0 (2026-12-15)](https://github.com/nautobot/nautobot-app-ssot/releases/tag/v4.9.0)

### Security

- [GHSA-hj4j-82pf-5v8p](https://github.com/nautobot/nautobot-app-ssot/security/advisories/GHSA-hj4j-82pf-5v8p) - Fixed several Sync views showing related objects outside the user's view permissions.
- [GHSA-x947-gvrp-qmr3](https://github.com/nautobot/nautobot-app-ssot/security/advisories/GHSA-x947-gvrp-qmr3) - Fixed the ServiceNow configuration view ignoring object permission constraints and accepting Secrets Groups the user is not permitted to view.
- [GHSA-x8gm-77h7-pr8c](https://github.com/nautobot/nautobot-app-ssot/security/advisories/GHSA-x8gm-77h7-pr8c) - Fixed the Itential integration storing device and Automation Gateway credentials in Sync and Sync log entry diffs.
- [#1498](https://github.com/nautobot/nautobot-app-ssot/issues/1498) - Updated the locked `nautobot`, `django`, `djangorestframework`, `pillow`, `dnspython`, `oauthlib`, `social-auth-core` and `opentelemetry-*` package versions to mitigate security advisories.
- [#1498](https://github.com/nautobot/nautobot-app-ssot/issues/1498) - On Python 3.10, `pillow`, `dnspython` and `social-auth-core` stay on their previous versions, because the fixed versions require Python 3.11 or later.

### Added

- [#35](https://github.com/nautobot/nautobot-app-ssot/issues/35) - Added `nautobot_ssot.utils.sync_scope`, which lets any sync job offer a toggle per object type on its form, with dependencies between types, settings for their defaults and an administrator deny list.
- [#53](https://github.com/nautobot/nautobot-app-ssot/issues/53) - Added collapse and expand controls for each model type and object in the Sync detail Diff tab.
- [#144](https://github.com/nautobot/nautobot-app-ssot/issues/144) - Added the `save_diff` Job attribute to let SSoT jobs skip storing the consolidated diff on the Sync record of a real sync.
- [#209](https://github.com/nautobot/nautobot-app-ssot/issues/209) - Added the `Include Devices` and `Exclude Devices` options to the Arista CloudVision jobs to choose which devices are synced by hostname.
- [#244](https://github.com/nautobot/nautobot-app-ssot/issues/244) - Added the `aristacv_platform_name` setting to choose the Platform assigned to devices synced by the Arista CloudVision integration.
- [#544](https://github.com/nautobot/nautobot-app-ssot/issues/544) - Added the `aci_site_tag_prefix` setting to add a prefix to the site Tag that the Cisco ACI integration applies to synced objects.
- [#673](https://github.com/nautobot/nautobot-app-ssot/issues/673) - Added SNMP settings from config context and poller group support when adding devices to LibreNMS.
- [#676](https://github.com/nautobot/nautobot-app-ssot/issues/676) - Added a Device Group option to the LibreNMS to Nautobot job that loads only the Devices in one LibreNMS device group.
- [#712](https://github.com/nautobot/nautobot-app-ssot/issues/712) - Added a Location Override option to the DNA Center job that assigns every imported Device to one Nautobot Location.
- [#733](https://github.com/nautobot/nautobot-app-ssot/issues/733) - Added support for ServiceNow instances outside the service-now.com domain by setting the instance to its full host name.
- [#747](https://github.com/nautobot/nautobot-app-ssot/issues/747) - Added ServiceNow REST API key authentication, sent in the `x-sn-apikey` header.
- [#757](https://github.com/nautobot/nautobot-app-ssot/issues/757) - Added a `split_yaml` script that splits an existing Bootstrap YAML file into per-key files while keeping its comments.
- [#757](https://github.com/nautobot/nautobot-app-ssot/issues/757) - Added support for splitting the Bootstrap `global_settings.yml` and environment files into a directory with one file per top-level key.
- [#976](https://github.com/nautobot/nautobot-app-ssot/issues/976) - Added support for any secrets provider installed in Nautobot, including providers from other apps, to Bootstrap Secrets.
- [#992](https://github.com/nautobot/nautobot-app-ssot/issues/992) - Added an optional External Integration field to the ServiceNow Job, which supplies the instance, credentials and TLS settings instead of the ServiceNow app configuration.
- [#1243](https://github.com/nautobot/nautobot-app-ssot/issues/1243) - Added the `Include Virtual Machines` and `Exclude Virtual Machines` options to the vSphere job to choose which Virtual Machines are synced by name.
- [#1306](https://github.com/nautobot/nautobot-app-ssot/issues/1306) - Added Interface description synchronization for Meraki MS switchports, sourced from the Meraki switchport name.
- [#1424](https://github.com/nautobot/nautobot-app-ssot/issues/1424) - Added Prefix to the Infoblox Nautobot deletable models, so a sync from Infoblox can delete Prefixes that were removed from Infoblox.
- [#1443](https://github.com/nautobot/nautobot-app-ssot/issues/1443) - Added shared helpers for marking Tags managed by an integration with object metadata.
- [#1454](https://github.com/nautobot/nautobot-app-ssot/issues/1454) - Added OAuth 2.0 authentication (password and client credentials grants) to the ServiceNow integration, with credentials from `PLUGINS_CONFIG` or a Secrets Group.

### Changed

- [#270](https://github.com/nautobot/nautobot-app-ssot/issues/270) - Moved the CloudVision custom fields to the Advanced tab of the Device detail page and added a CloudVision panel that shows them on Devices with the CloudVision Platform.
- [#356](https://github.com/nautobot/nautobot-app-ssot/issues/356) - Changed the load, diff and sync times recorded on each Sync to be measured with `time.perf_counter()` instead of `datetime.now()`, so changes to the system clock during a run no longer skew them.
- [#1454](https://github.com/nautobot/nautobot-app-ssot/issues/1454) - Changed the ServiceNow integration to choose its authentication method from the credentials present; a Secrets Group that holds a REST Token, Key or Secret now selects API key or OAuth authentication instead of username and password.

### Removed

- [#35](https://github.com/nautobot/nautobot-app-ssot/issues/35) - Removed the module-level `form_fields()`, `selectable_objects()`, `disabled_keys()`, `is_registered()`, `scope_field_order()` and `validate_registry()` helpers, the `SyncScope` class, and the `setting_name`, `default_selection()` and `form_field()` members of `SyncableObject` from `nautobot_ssot.integrations.ipfabric.sync_scope`; use `nautobot_ssot.integrations.ipfabric.sync_scope.REGISTRY` and `nautobot_ssot.utils.sync_scope` instead.

### Fixed

- [#185](https://github.com/nautobot/nautobot-app-ssot/issues/185) - Fixed APIC-SERVER-L2 controllers getting no mgmt0 interface, and interfaces from ACI device type files always getting the type "other".
- [#244](https://github.com/nautobot/nautobot-app-ssot/issues/244) - Stopped the CloudVision integration from overwriting the manufacturer and drivers on an existing Platform.
- [#244](https://github.com/nautobot/nautobot-app-ssot/issues/244) - Fixed the CloudVision sync failing when the Platform set in `aristacv_platform_name` or the CloudVision controller Platform does not exist.
- [#425](https://github.com/nautobot/nautobot-app-ssot/issues/425) - Fixed Infoblox Prefix updates so that VLAN associations are added, replaced or removed and the Prefix VLAN is updated or cleared to match Infoblox.
- [#447](https://github.com/nautobot/nautobot-app-ssot/issues/447) - Fixed the diff summary logged by sync jobs being a Python dict instead of JSON that log tooling can parse.
- [#513](https://github.com/nautobot/nautobot-app-ssot/issues/513) - Fixed ServiceNow records queued for deletion by a failed sync being deleted by the next sync in the same worker.
- [#556](https://github.com/nautobot/nautobot-app-ssot/issues/556) - Fixed enabled integrations whose dependencies are not installed being skipped with only a debug message. A warning that names the missing package is now logged.
- [#664](https://github.com/nautobot/nautobot-app-ssot/issues/664) - Fixed the Meraki integration creating Locations for networks that have no Devices. Locations already created for such networks are kept.
- [#685](https://github.com/nautobot/nautobot-app-ssot/issues/685) - Fixed ACI integration attempting to delete Device Types that are still in use by Devices from other ACI fabrics.
- [#748](https://github.com/nautobot/nautobot-app-ssot/issues/748) - Fixed Bootstrap integration failing to load Tags and Roles without a color and Locations without a time zone or other optional keys.
- [#748](https://github.com/nautobot/nautobot-app-ssot/issues/748) - Fixed Bootstrap `if not None` ternary expressions that never applied their fallback values.
- [#748](https://github.com/nautobot/nautobot-app-ssot/issues/748) - Fixed Bootstrap default Tag and Role color to be a valid value (`9e9e9e`).
- [#976](https://github.com/nautobot/nautobot-app-ssot/issues/976) - Fixed Bootstrap saving text-file Secrets with a "variable" parameter instead of "path".
- [#988](https://github.com/nautobot/nautobot-app-ssot/issues/988) - Fixed the ServiceNow sync stopping when ServiceNow refuses to create, update or delete a record; the record is now logged with ServiceNow's reason and the sync continues.
- [#988](https://github.com/nautobot/nautobot-app-ssot/issues/988) - Fixed the ServiceNow sync stopping when a record to update or delete is no longer in ServiceNow, or when ServiceNow's response to a write is missing a written column.
- [#988](https://github.com/nautobot/nautobot-app-ssot/issues/988) - Fixed records that ServiceNow refused to delete not being reported as still in ServiceNow; they are now listed in one error after the deletions.
- [#988](https://github.com/nautobot/nautobot-app-ssot/issues/988) - Fixed the ServiceNow sync deleting a record by a name query, which a name containing `^` could redirect; it now deletes by the record's `sys_id`.
- [#988](https://github.com/nautobot/nautobot-app-ssot/issues/988) - Fixed the ServiceNow sync trying to create a company that already exists in ServiceNow but was not loaded, such as one not flagged as a manufacturer; the existing record is now reported instead.
- [#988](https://github.com/nautobot/nautobot-app-ssot/issues/988) - Fixed boolean `table_query` values being sent to ServiceNow as `True`/`False` instead of `true`/`false`.
- [#1041](https://github.com/nautobot/nautobot-app-ssot/issues/1041) - Fixed collapsing the Diff panel on the Sync detail view hiding the whole Diff tab.
- [#1098](https://github.com/nautobot/nautobot-app-ssot/issues/1098) - Fixed the Device42 sync failing with an invalid UUID error when loading the Nautobot Locations of the selected Building LocationType.
- [#1102](https://github.com/nautobot/nautobot-app-ssot/issues/1102) - Fixed Meraki integration failing when both Parent Location and Location Mapping are defined, or when only Location Mapping is used, so mapped Networks use their mapped parent and all others fall back to the Parent Location.
- [#1110](https://github.com/nautobot/nautobot-app-ssot/issues/1110) - Fixed vSphere integration deleting pre-existing Nautobot Tags that do not exist in vSphere, including when vSphere tag sync is disabled.
- [#1142](https://github.com/nautobot/nautobot-app-ssot/issues/1142) - Fixed DNA Center (and other integrations using the shared metadata utilities) failing with "Date values must be in the format YYYY-MM-DD." when the "Last Sync from" MetadataType was created with the `date` data type by an older release.
- [#1306](https://github.com/nautobot/nautobot-app-ssot/issues/1306) - Fixed blank Interface descriptions when syncing SVIs from Meraki MX/MG/Z devices by sourcing the description from the Meraki VLAN name.
- [#1306](https://github.com/nautobot/nautobot-app-ssot/issues/1306) - Fixed the Meraki Port model silently discarding the description attribute by adding it to the model's tracked attributes.
- [#1359](https://github.com/nautobot/nautobot-app-ssot/issues/1359) - Fixed the Cisco ACI sync trying to create a Device again after the Device was moved to another Location under its site, such as to place it in a Rack.
- [#1424](https://github.com/nautobot/nautobot-app-ssot/issues/1424) - Fixed the Infoblox sync deleting IP Addresses, and clearing their DNS records, under a sync filter entry or network view that Infoblox returned no prefixes for.
- [#1424](https://github.com/nautobot/nautobot-app-ssot/issues/1424) - Fixed the Infoblox sync loading only the first page of network containers and of networks inside a container.
- [#1430](https://github.com/nautobot/nautobot-app-ssot/issues/1430) - Fixed the Infoblox integration never assigning a VRF to Prefixes from the `VRF` Extensibility Attribute. The VRF is now matched by name within the Prefix's Namespace.
- [#1438](https://github.com/nautobot/nautobot-app-ssot/issues/1438) - Fixed LibreNMS integration creating Locations that fail Nautobot model validation, and creating Locations at all when sync_locations is disabled.
- [#1442](https://github.com/nautobot/nautobot-app-ssot/issues/1442) - Fixed `DataSyncBaseJob.execute_sync()` recomputing the diff during sync instead of reusing the diff already calculated by `calculate_diff()`.
- [#1442](https://github.com/nautobot/nautobot-app-ssot/issues/1442) - Fixed the IP Fabric job recalculating the diff during sync instead of reusing the diff it already calculated.
- [#1443](https://github.com/nautobot/nautobot-app-ssot/issues/1443) - Fixed the vSphere sync removing tags that were added to Virtual Machines in Nautobot.
- [#1444](https://github.com/nautobot/nautobot-app-ssot/issues/1444) - Fixed the Bootstrap Location update writing the contact phone and email into the contact name.
- [#1444](https://github.com/nautobot/nautobot-app-ssot/issues/1444) - Fixed Bootstrap failing to create Providers, Provider Networks, Circuits and Circuit Terminations that have Tags.
- [#1444](https://github.com/nautobot/nautobot-app-ssot/issues/1444) - Fixed Bootstrap failing to create Circuit Terminations that have no Tags.
- [#1444](https://github.com/nautobot/nautobot-app-ssot/issues/1444) - Fixed Bootstrap failing to update Location Tags.
- [#1455](https://github.com/nautobot/nautobot-app-ssot/issues/1455) - Fixed the Device42 Nautobot adapter reusing lookup maps from earlier syncs in the same worker.
- [#1455](https://github.com/nautobot/nautobot-app-ssot/issues/1455) - Fixed the Catalyst Center Nautobot adapter reusing lookup maps from earlier syncs in the same worker.
- [#1466](https://github.com/nautobot/nautobot-app-ssot/issues/1466) - Fixed Bootstrap failing with `UnboundLocalError` when a Circuit Termination references a Provider, Circuit, Provider Network or Location that does not exist in Nautobot. The Circuit Termination is now skipped with a warning.
- [#1476](https://github.com/nautobot/nautobot-app-ssot/issues/1476) - Fixed `NautobotAdapter` raising a TypeError when a `cache` was passed in.
- [#1487](https://github.com/nautobot/nautobot-app-ssot/issues/1487) - Fixed the vSphere job running the sync twice.
- [#1494](https://github.com/nautobot/nautobot-app-ssot/issues/1494) - Fixed the Diff tab of a LibreNMS Platform Consolidation Sync failing with a server error when a plan was refused.
- [#1501](https://github.com/nautobot/nautobot-app-ssot/issues/1501) - Fixed the LibreNMS Platform Consolidation Manufacturer repair failing with a KeyError on MySQL when a correctly named vendor, such as `APC` or `Linux`, existed.

### Documentation

- [#24](https://github.com/nautobot/nautobot-app-ssot/issues/24) - Added a best practices page for developing SSoT integrations.
- [#96](https://github.com/nautobot/nautobot-app-ssot/issues/96) - Documented that contrib models enforce Data Validation Engine rules when saving objects.
- [#121](https://github.com/nautobot/nautobot-app-ssot/issues/121) - Documented using `ORMCache` to cache repeated database lookups in jobs.
- [#163](https://github.com/nautobot/nautobot-app-ssot/issues/163) - Documented the format of the ServiceNow `mappings.yaml` file.
- [#211](https://github.com/nautobot/nautobot-app-ssot/issues/211) - Added a table showing which integrations sync into Nautobot and which sync out of it.
- [#272](https://github.com/nautobot/nautobot-app-ssot/issues/272) - Documented importing the Job class under `TYPE_CHECKING` for type hints in adapters.
- [#277](https://github.com/nautobot/nautobot-app-ssot/issues/277) - Changed the modeling guide to list model fields with `_meta.get_fields()` instead of `dir()`.
- [#297](https://github.com/nautobot/nautobot-app-ssot/issues/297) - Documented the client libraries, version pins and remote APIs used by each integration.
- [#499](https://github.com/nautobot/nautobot-app-ssot/issues/499) - Added a page on creating a new SSoT app from the cookiecutter-nautobot-app `nautobot-app-ssot` template.
- [#535](https://github.com/nautobot/nautobot-app-ssot/issues/535) - Added a page on testing integrations with fixtures and mocked API clients.
- [#557](https://github.com/nautobot/nautobot-app-ssot/issues/557) - Added steps for creating the Secrets Group, External Integration and Controller used by the Cisco ACI integration.
- [#690](https://github.com/nautobot/nautobot-app-ssot/issues/690) - Updated the documentation screenshots to the Nautobot 3.x UI, in light and dark versions at the Nautobot docs media standard widths, and updated the menu paths and page names in the text.
- [#922](https://github.com/nautobot/nautobot-app-ssot/issues/922) - Documented how DNS records removed from Infoblox are deleted from Nautobot.

### Housekeeping

- [#35](https://github.com/nautobot/nautobot-app-ssot/issues/35) - Moved the IP Fabric integration's per object type toggles onto the framework's `nautobot_ssot.utils.sync_scope`, with no change to its job form, settings or behaviour.
- [#690](https://github.com/nautobot/nautobot-app-ssot/issues/690) - Added the `compress-images` invoke task to check and optimize the documentation PNG images.
- [#1151](https://github.com/nautobot/nautobot-app-ssot/issues/1151) - Removed the unused `software_version` and `software_image_file` keys from the Bootstrap `bootstrap_models_to_sync` settings in the development environment.
- [#1441](https://github.com/nautobot/nautobot-app-ssot/issues/1441) - Updating CODEOWNERS
