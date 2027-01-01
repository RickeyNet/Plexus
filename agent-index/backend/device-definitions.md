# Add a built-in SNMP device definition

For administrator definitions, see `netcontrol/routes/device_definitions.py`
and `netcontrol/device_definitions/catalogue.py`. Custom YAML is stored in
`device_definitions`, never in this folder. Central refreshes the active
snapshot on startup, after writes and before discovery or OID resolution
when the five-minute cache expires. The read-only preview uses
`netcontrol/device_definitions/preview.py` rather than running a poll.

A device of unknown type gets a support file from its page
(`POST /api/device-definitions/support-file`,
`netcontrol/device_definitions/support_file.py`): a limited walk, private
values replaced, in the walk fixture layout. It is answered, never stored or
sent. A new kind of private value gets a rule there and a row in `PRIVATE` in
`tests/test_device_definitions.py`. A built-in walk is still written by hand.

Use the [FortiGate definition](../../netcontrol/device_definitions/fortinet_fortigate.yaml)
and its [invented walk](../../tests/device_walks/fortinet_fortigate.json) as a pair.
For a kind Plexus did not read before, see `dell_os10.yaml`, `extreme_exos.yaml`
and `hp_comware.yaml` beside it: add its type to `NEW_KINDS` in the test file, a
platform in `netcontrol/integrations/software/versions.py`, and a label in the
frontend `src/lib/deviceTypes.ts`. `ubiquiti_edgeswitch.yaml` is matched by an
object it answers (no documented sysObjectID); `huawei_vrp.yaml` needs row
rules in `netcontrol/cpu_memory.py` (a row per physical entity);
`mikrotik_routeros.yaml` reads a single object as a one-row table.
`eaton_ups.yaml`, `vertiv_ups.yaml`, `raritan_pdu.yaml` and
`servertech_pdu.yaml` give the type and identity of a UPS or power strip;
its power state is read by `netcontrol/power_units.py` (one reader per MIB,
keyed by device type) into the APC UPS state, metrics and alerts, and the
walk's `expected` holds it whole under `ups`. A maker that documents no
sysObjectID is matched by its enterprise prefix, cited as
`IANA enterprise number <n>, <name>: 1.3.6.1.4.1.<n>`, plus an `answers`
object. Columns indexed by two or three numbers go in `_INDEX_ARCS`.
`checkpoint_gaia.yaml` uses `prefer: true` for appliance identity. Only a
certain built-in that sets the type can prefer those sources in discovery;
preview tries every declared source in order. Keep serials and other private
objects covered by `support_file.py`.
`supermicro_bmc.yaml` (a server's management controller) is matched by one
`answers` object alone, because its MIB names no sysObjectID. Such an object
also goes in `_IDENTITY_OIDS` of `netcontrol/routes/snmp.py`, so no device
gets a second request to find out that it is not one. Its version is three
numbers in the MIB: an identity source's `join` lists up to three more
instances whose text follows the first, a dot between each; a missing part
gives no value. The walk's `identity` holds the first instance's answer.
`truenas.yaml` and `netapp_ontap.yaml` give the type and name of a storage
system; its pools, volumes, drives and space are read by
`netcontrol/storage_units.py` (one reader per source, keyed by device type)
into the Synology NAS state, metrics and alerts, and the walk's `expected`
holds it whole under `nas`. A key the source has no object for is None or
empty there, so it raises and clears nothing. `qnap_nas.yaml` has no reader:
its maker's MIB was not reviewed. A storage type whose page shows the NAS
card goes in `NAS_TYPES` of the frontend `src/lib/deviceTypes.ts`.
`ruckus_smartzone.yaml`, `extreme_wireless.yaml` and `ubiquiti_unifi_ap.yaml`
give the type and identity of a wireless controller or access point; its
access points are read by `netcontrol/wireless_health.py` (one
`VendorTables` per maker, chosen by device type in `TYPE_VENDORS`) into the
wireless views and alerts, and tested in `tests/test_wireless_health.py`
with invented rows, not in the walk: an AP table indexed by a MAC address
has more index parts than a walk allows. A table whose rows are indexed by
a text (the SmartZone node table, by serial number) cannot be an identity
source: state it as a gap.
`printer.yaml` is matched by one `answers` instance of the standard
Printer MIB (device 1 of its table), which is also in `_IDENTITY_OIDS`.
Its supplies, trays and alerts are table readings only, so a low supply
raises nothing; the tables are indexed by the device and a row number
(`_INDEX_ARCS`). `apc_netbotz.yaml` declares the sensors' alarm state as
a temperature table with the device's severities and reads doors and
leak inputs as readings: no check kind exists for a contact input.
`geist_watchdog.yaml` has no reading: its maker's MIB was not reviewed.
None of the three has a category (no printer or sensor category exists).

1. Add `netcontrol/device_definitions/<key>.yaml`. Use schema 1, a unique key
   matching the filename, revision 1 (increase on edits), title, vendor, device
   type and a specific match. Prefer the vendor's sysObjectID prefix. Check
   `parse_definition` for the fields and limits. Reuse a health reader by
   `use` where possible. Keep existing types' OID maps and plans equivalent.
2. Look up each number, unit, index and state in the published MIB. In a
   literal `notes: |` block (at most 4000 characters) give one source per line, for example
   `SNMPv2-MIB::sysUpTime 1.3.6.1.2.1.1.3`. Use the module, object and
   numeric **base** (no instance). Include the match prefix and objects
   exercised through named readers. CI checks citation coverage; review the
   numbers against the MIB itself.
3. Add `tests/device_walks/<key>.json` by hand from that layout. Never copy
   a capture or derive the walk or expectations from Plexus constants.
   - `walk`: full instance OID to raw answer, for both GET and walk. Use
     `.0` for scalars and the same integer index across a row's columns.
     Include discovery answers, identity instances, uptime (to enable health
     polling), CPU, memory, health states and special readings as applicable.
     Only integers, cited sysObjectIDs and reviewed synthetic text are allowed.
     A table indexed by two numbers needs its column in `_TWO_PART_INDEX`.
     Use names like device-1.example.com and serials like EXAMPLE0001. Add
     fixed model or sensor literals to `_WALK_TEXT` after review. Address
      strings and unreviewed multi-part indexes are rejected. `_column`
      permits two fixed documentation addresses for Check Point's tunnelState column.
   - `identity`: each field's raw answers in source order, or `{}`.
   - `expected`: calculate the first poll's readings independently. Include
     all returned CPU, memory and uptime values in poll units, nonempty health
     checks by index as `[class, name]`, and any `custom_metrics` and
      `custom_values`. Include `interfaces` by index for IF-MIB status rows.
      For example 372345 hundredths of a second gives 3723
     whole seconds. A peer needing confirmation can still be transitional.
4. CI's backend shards collect `tests/test_device_definitions.py` on either
   file change. `test_shipped_definition_against_its_walk` discovers YAML
   files, checks recognition against the whole set, and polls a fake agent.
   A refused file, missing or orphan walk, uncited object, unapproved text
   or different result fails the suite. Update the vendor guide and
   [coverage matrix](../../docs/vendor-monitoring-coverage.md) for new coverage.
5. Run `python tools/device_definitions_guide.py` after adding or changing a
   YAML file. It rewrites the list of makes in the
   [user guide](../../docs/device-definitions.md) from the files; never edit
   that section by hand. CI runs it with `--check` and fails when a file
   does not load or the list differs. A new health kind gets its words in
   `KIND_LABELS` there; a new reader keyed by device type, a row in
   `TYPE_READERS`.
