# Ready-made device definitions

Status: design (calls made by the assistant under the "fewer questions, just
build" rule; not yet reviewed by the owner). Built so far: the format, the
loader and validator, the poll's use of a definition on central and on
remote pollers, and the Fortinet FortiGate file with today's numbers only
(`netcontrol/device_definitions/`). Three points differ from the text
below, each for a reason found while building:

- The module and the files share one package folder
  (`netcontrol/device_definitions/__init__.py`), since a module and a folder
  of one name cannot both exist.
- The work's `health_tables` key carries a definition's whole `health` list
  (readers by name and declared tables), not the declared tables alone, so
  a poller reads central's plan and never a mix of two versions.
- A declared table must be the only source of each of its kinds on a
  device: a check's alerts are keyed by the row index alone, so two tables
  of one kind would close each other's alerts. A `use` item may also give
  `kinds`, which the Cisco plans need (the sensor threshold table read for
  its optics only).

Also built: recognition at discovery, at the SNMP test and when a device is
added (`netcontrol/device_recognition.py`, `hosts.type_recognition`,
`POST /api/hosts/{host_id}/type-suggestion`). Two points differ from
[Recognition](#recognition) and [Conflicts](#conflicts-between-two-definitions):

- A match on words of `sysDescr` alone is **uncertain** and is never
  applied, not even to a new device: it is kept as a suggestion. Only a
  match by `sys_object_id` or `answers` types a new device.
- A definition that fits for certain while the built-in rules name another
  type is shown as a conflict the person may settle; the built-in type
  stands until then. A type a person accepted is not changed back by a
  later discovery.

Also built: administrator definitions, custom-first resolution and
**Monitoring > Configure > Device definitions**. Preview shows raw counters
and skips readers that depend on poll state. Changes including activation
carry the editor's `updated_at`. Imports use the same numeric OIDs as
built-in definitions.

Not built yet: identity at discovery and the notices on the device and
poller pages.

## Scope

Today, teaching Plexus a new kind of SNMP device means editing Python in
several places. A **device definition** is one data file per kind of device
that says how to recognise it and which SNMP objects give its name, model,
serial, software version, CPU, memory, sensors, power supplies, fans and
special readings. Plexus ships a set of them; an administrator can add their
own.

This design covers the file format, how a definition is turned into the
structures the poll already uses, versions, an administrator's own
definitions, load limits, a wrong definition, and conflicts between two.

Out of scope: SSH and API collection (drivers, vendor integrations), traps
and syslog, routing, HA, spanning tree, PoE, IP SLA and QoS tables (they
keep their Python readers; a definition may switch the existing ones on by
name, see [Health tables](#health-tables-sensors-power-fans)), interface
tables (IF-MIB, the same for every device), and downloading definitions from
the internet.

## What exists today

Each row is the present code a definition has to work with. Nothing in this
column is removed by the first four steps of the [plan](#steps).

| Subject | Where | How it is chosen |
|---------|-------|------------------|
| Recognition (vendor, device type, OS) | `netcontrol/routes/snmp.py` `_infer_vendor_os_from_text`, `_aruba_device_type`, `_netgear_device_type`, `_apc_device_type`, the Synology model OID | Words in `sysDescr`; a Synology NAS by its own model object. `sysObjectID` is not read. |
| Name, model, serial, version at discovery | `snmp.py` `_IDENTITY_OIDS`, `_snmp_get`, `_parse_model_and_version` | One GET: `sysDescr`, `sysName`, `entPhysicalModelName.1`, `entPhysicalSerialNum.1` and the three Synology objects; APC in a second GET. Model and version otherwise parsed from `sysDescr`. |
| Category (switch, firewall ...) | `snmp.py` `_infer_device_category`, `netcontrol/device_categories.py` | Device type, then patterns on the model and `sysDescr`. |
| CPU, memory, uptime OIDs (the **OID map**) | `netcontrol/routes/metrics_engine.py` `VENDOR_OID_DEFAULTS`, `resolve_oids_for_device`; table `vendor_oid_registry` | An administrator's vendor OID entry whose device type is contained in the host's (longest wins), else the built-in entry the same way, else `_fallback` (HOST-RESOURCES-MIB). Cached 300 s per device type. |
| How those walks become percentages and sizes | `netcontrol/cpu_memory.py` | By the OIDs themselves (`hrStorage`, `jnxOperating`, `fgSysMem`, used and free, used and total, used alone). |
| Power, fan, temperature, optics, module, HA, routing, layer 2 state | `netcontrol/health_checks.py` `DEVICE_PLANS`, `plan_for_device`, `NOT_READ`; sources in `environment_health.py`, `module_health.py`, `ha_health.py` and others, each a `snmp_health.TableSource` or a class with the same `read` | Exact device type; a type with no plan reads `STANDARD`. |
| Sensor readings as series | `netcontrol/measured_values.py` `sensor_tables` | Cisco: CISCO-ENTITY-SENSOR-MIB then ENTITY-SENSOR-MIB; every other type ENTITY-SENSOR-MIB. |
| Hardware components with serials | `netcontrol/hardware_components.py` `readers_for` | Junos: JUNIPER-MIB then ENTITY-MIB; every other type ENTITY-MIB. |
| Extra objects an administrator picks (**custom OID profiles**) | `netcontrol/custom_oids.py`, table `custom_oid_profiles` | By assigned hosts or groups, device type (contained in the host's), or the vendor of the host's OID map. At most 100 entries and 10 tables a host. |
| Vendor readers with their own state | `integrations/apc/snmp.py`, `integrations/synology/snmp.py`, Cato (`_VENDOR_ALERTS`, `_VENDOR_STATES` in `routes/monitoring.py`) | Exact device type. |
| **Remote pollers** | `netcontrol/routes/remote_pollers.py` (work), `netcontrol/remote_poller.py` (agent) | The work carries `oid_maps` (one per device type, resolved centrally) and, per host, `custom_oids` (the entries that apply). The agent runs the same `_poll_host_monitoring`, so health tables and sensor readings come from **the agent's own code**, by device type. Hardware components, wireless and QoS are not read by a poller. |

Two facts shape the design:

- The OID map and the custom OID entries already travel to a remote poller
  as data. Health tables do not.
- `cpu_memory` tells the arithmetic from the OID, so an OID map that names
  an unknown pair is read by the generic rules ("used and total: bytes",
  "used alone: a percent").

## The rule: nothing read today changes

A definition is **additive** until the step that makes the files the source
of the built-in maps, and that step is gated by an equality test.

1. For a host whose device type has an entry in `VENDOR_OID_DEFAULTS` or
   `DEVICE_PLANS` today, the OID map and the plan the poll uses are
   byte-for-byte what they are now. The built-in definition of such a type is
   written to say the same thing, and a test compares the two (step 3).
2. A definition never changes the device type, vendor, model, serial or
   version of a host already in the inventory. It only fills a field
   that is empty, at discovery or at a later identity read, and
   only suggests a device type (see [Recognition](#recognition)).
3. An administrator's vendor OID entry (`vendor_oid_registry`) still wins
   over any definition for CPU, memory and uptime, as it wins over the
   built-in map today.
4. An administrator's custom OID profile entries are chosen before a
   definition's special readings, so no entry read today is pushed out by
   the per-host limits.
5. The one new request to a device that had none: `sysObjectID.0` joins the
   discovery GET (`_IDENTITY_OIDS`). It is a mandatory MIB-II object, it is
   in the GET already sent, and a device that does not answer it leaves the
   rest of the GET standing as the Synology objects do.

## The file

One YAML file per kind of device, in `netcontrol/device_definitions/`, named
by its key: `fortinet_fortigate.yaml`. YAML because the repository already
depends on PyYAML and the files need comments (the MIB object name beside
each number). Loaded with `yaml.safe_load` only.

Top level, every key listed here and no other (an unknown key is an error,
so a typo never passes for an option):

| Key | Required | Meaning |
|-----|----------|---------|
| `schema` | yes | Format version, an integer. This document describes `1`. |
| `key` | yes | Identity of the definition: `[a-z][a-z0-9_]{1,47}`, equal to the file name. |
| `revision` | yes | Integer, raised each time the content changes. |
| `title` | yes | What a person reads: "Fortinet FortiGate". |
| `vendor` | yes | The vendor name as the OID map has it ("Fortinet"): custom OID profiles match on it. |
| `device_type` | yes | The device type hosts of this kind have (`fortinet`). |
| `also_device_types` | no | Other device types the same definition serves (`hp_procurve`, `aruba_procurve` beside `aruba_osswitch`). |
| `os`, `category` | no | The OS name and device category discovery records (`fortios`, `firewall`); category is one of `device_categories.DEVICE_CATEGORIES`. |
| `match` | yes | How to recognise the device. |
| `identity` | no | Name, model, serial, version. |
| `cpu`, `memory`, `uptime` | no | The OID map. |
| `health` | no | Sensors, power supplies and fans as state tables. |
| `readings` | no | Special readings. |
| `notes` | no | Free text: the MIB modules and where each number was checked. |

OIDs are numeric, without a leading dot, checked by the pattern custom OID
profiles use (`custom_oids._OID_RE`). MIB names are not accepted in a built-in
file (a name depends on which MIBs are uploaded); an administrator's upload
may use names, resolved to numbers once at save by `custom_oids.resolve_names`.

**No regular expressions anywhere in the format.** A pattern an
administrator writes runs on the server against text a device sends, and
Python's `re` has no time limit. Matching uses prefixes and words; text is
cut with the fixed steps below.

### Recognition

```yaml
match:
  sys_object_id: ["1.3.6.1.4.1.12356.101.1"]   # prefixes, on a component boundary
  sys_descr_any: ["fortigate", "fortios"]       # any of these words, case-insensitive
  sys_descr_all: []                             # and all of these
  sys_descr_none: ["fortiswitch"]               # and none of these
  answers: []                                   # OIDs that must return a value (at most 2)
```

At least one of `sys_object_id`, `sys_descr_any`, `sys_descr_all` or
`answers` must be present. Inside one definition the present parts are all
required (AND); list entries inside `sys_object_id` and `sys_descr_any` are
alternatives (OR). `answers` exists for a device like a Synology NAS, whose
`sysDescr` and `sysObjectID` name only Linux; those OIDs are asked in a
second GET, only when the first parts of the definition matched or it has no
other part, and at most 8 such OIDs are asked of one device in one discovery
(definitions in specificity order; the rest are not tried).

Where recognition applies:

- **Discovery and the SNMP test** (`_snmp_get`): today's code runs first.
  When it returns a device type other than `unknown`, that type stands, and
  the definition found for that type (by `device_type`) supplies identity
  only. When it returns `unknown`, the best matching definition supplies the
  vendor, device type, OS and category.
- **A host already in the inventory**: never retyped. When a definition
  matches a host whose type is `unknown`, empty or a type with no
  definition, the device page offers "Looks like *title*: set device type",
  which an operator with the right to edit the host confirms. Nothing is
  suggested for `icmp_only` or for a host a vendor source owns.

Looking a definition up for a **poll** uses the device type alone (the
host's device type equals `device_type` or one of `also_device_types`),
never a match against live values, so a poll costs no extra request and a
remote poller needs no recognition logic.

### Identity

```yaml
identity:
  name:    [{oid: "1.3.6.1.2.1.1.5.0"}]
  model:   [{oid: "1.3.6.1.2.1.47.1.1.1.1.13.1"}]
  serial:  [{oid: "1.3.6.1.4.1.12356.100.1.1.1.0"}]
  version: [{oid: "1.3.6.1.4.1.12356.101.4.1.1.0", after: "v", until: ","}]
```

Each field is a list of sources tried in order; the first that gives usable
text wins. A source is a scalar instance (`oid` ending in an instance) with
optional cutting steps, applied in this order: `after` (keep what follows
the first occurrence of the text), `until` (keep what precedes the first
occurrence), `word` (keep the n-th whitespace-separated word, from 1),
`strip` (characters removed from both ends). A step whose text is not found
makes that source unusable, so a changed format falls through to the next
source and then to today's value, and never stores half a string.

A source may also carry `join`: up to three more scalar instances whose
text follows the first, a dot between each, for a version its MIB gives as
separate numbers. The steps then apply to the joined text, and a missing
part makes the source unusable. The joined instances count towards the
limit of the identity GET below.

Usable means: not an SNMP "no such" answer, not empty after the steps, at
most 255 characters, and, for a serial, passing `real_serial` (the existing
placeholder filter), for a name, `configured_device_name`.

Precedence for each field: a value today's code produced (ENTITY-MIB, the
`sysDescr` parse, the APC and Synology reads) stands when it is not empty;
the definition fills what is empty. The exception is a field the definition
marks `prefer: true` on its source, for the device kinds where today's
value is known to be the wrong thing (an image name for a model). `prefer`
is not allowed in a built-in definition of a device type whose identity
today's code already fills; the equality test of step 3 holds that line.

The identity OIDs of a definition are asked in **one** extra GET of at most
`snmp_health.OIDS_PER_GET` objects (so at most 20 sources across the four
fields), sent only after the definition is chosen, and never to a device
that matched none.

### CPU, memory, uptime

```yaml
cpu:    {oid: "1.3.6.1.4.1.12356.101.4.1.3.0", walk: false}
memory: {used: "1.3.6.1.4.1.12356.101.4.1.4.0", total: "1.3.6.1.4.1.12356.101.4.1.5.0", free: ""}
uptime: {oid: "1.3.6.1.2.1.1.3"}
```

This section **is** an OID map entry, key for key: `cpu.oid` is `cpu_oid`,
`cpu.walk` is `cpu_walk`, `memory.used` / `free` / `total` are
`mem_used_oid` / `mem_free_oid` / `mem_total_oid`, `uptime.oid` is
`uptime_oid`. Nothing new is invented, so everything downstream
(`cpu_memory`, the remote poller's `oid_maps`, the vendor OID page) reads it
as it reads a built-in entry. A section left out takes the `_fallback`
value; an empty string means "do not read" (as `apc_ups` has today).

A definition cannot describe new arithmetic. A device whose memory needs a
rule `cpu_memory` does not have gets that rule added to `cpu_memory` in
Python with its test, in the same change as its definition; a special
reading can carry the value meanwhile.

Resolution order for a device type becomes:

1. the administrator's `vendor_oid_registry` entry (unchanged, substring,
   longest);
2. an administrator's device definition for the exact device type;
3. the built-in definition for the exact device type;
4. the built-in map by substring, longest (unchanged), until step 5 retires it;
5. `_fallback`.

Rules 2 and 3 use the exact type and rule 4 a substring, so for every type
that resolves by substring today and has no definition, rule 4 still
answers as now. `resolve_oids_for_device` stays the single entry point and
keeps its cache; saving or deleting a definition calls `clear_oid_cache`.

### Health tables (sensors, power, fans)

Two forms, in one list:

```yaml
health:
  - use: fortinet_hw_sensor        # a reader that exists in Python, by its key
  - use: fortigate_ha
  - use: standard                  # routing, VRRP, PoE, LACP as STANDARD today
  - table: psu_state               # a declared state table (new devices)
    kinds: [power]
    state_oid: "1.3.6.1.4.1.99999.1.2.1.3"
    states: {1: [ok, ok], 2: [failed, down], 3: [not present, absent]}
    name_oid: "1.3.6.1.4.1.99999.1.2.1.2"
```

`use` names a registered source by the `key` it already has
(`TableSource.key`, `FortiGateHa.key` ...) or one of the named groups
(`standard`, `standard_routing`). The registry is built from the sources
`health_checks` imports today; a chain of fallbacks (`_chain(a, b)`) is
written `use: [a, b]`. This is how the definition of an existing device type
reproduces its `DEVICE_PLANS` entry exactly, with its Python callables
(Fortinet's name patterns, Cisco's entity filters) untouched.

`table` declares a new state table for a device with no Python reader and
compiles to a `snmp_health.TableSource`:

| Key | Compiles to |
|-----|-------------|
| `table` | `key`, prefixed `def_<definition key>_` so it never meets a built-in key |
| `kinds` | `kinds`: from `power`, `fan`, `temperature` only |
| `state_oid` | `state_oid` (a table column) |
| `states` | `states`: value to `[label, class]`, class one of `ok`, `transitional`, `admin_down`, `down`; the class `absent` puts the value in `absent` |
| `name_oid` | `detail_oids` and `name` (the row's text) |
| `kind_by_name` | `filter_oids`, `kind_of`: an ordered list of `{any: [words], kind}`; first whose word is in the name, case-insensitive; no match: not an item |
| `severities` | `severities`: value to `warning` or `critical` (temperature) |

The checks, alert types, severities, two-poll and empty-table rules are the
existing ones (`power_supply_down`, `fan_down`, `temperature_alarm`): a
declared table only adds rows to them. Optics, modules, HA, routing and
layer 2 cannot be declared; they need their readers.

A host's plan is then: the definition's `health` list when its device type
has a definition with one, else `plan_for_device` as today. `NOT_READ`
still wins over both.

**Sensor readings as numbers** (temperature, voltage, current series) stay
with `measured_values` where the device answers ENTITY-SENSOR-MIB. A device
with a private sensor table gives its numbers as a special reading (a table
entry, below).

### Special readings

```yaml
readings:
  - metric_name: fg_sessions
    label: Active sessions
    oid: "1.3.6.1.4.1.12356.101.4.1.8.0"
    type: gauge
```

An entry is exactly a custom OID profile entry (`custom_oids.OidEntry`):
`oid`, `metric_name`, `label`, `type` (`gauge`, `counter`, `enum`, `text`),
and optionally `table`, `label_oid`, `aggregate`, `transform`, `enum`. It is
checked by `custom_oids.parse_entries`, read by `custom_oids.read_entries`,
stored in `custom_oid_values`, charted and alerted on as a custom metric
(prefix `custom_`). No second reader is written.

`entries_for_host` gains the definition as a last, read-only source: after
the administrator's profiles (in id order, as now), the readings of the
host's definition are appended, skipping a metric name already taken and
stopping at the same `MAX_OIDS_PER_HOST` and `MAX_TABLES_PER_HOST`. So:

- a profile entry always beats a definition reading of the same metric name;
- a host at its limit today reads exactly what it reads today;
- the device page says "n readings of the definition not read: host limit"
  rather than dropping them silently.

On **Monitoring > Configure > OID Profiles** the readings appear as a
read-only profile named after the definition, so an administrator sees why a
metric exists and can copy it into a profile of their own.

## Remote pollers

| Part of a definition | Reaches a poller how | Poller change |
|----------------------|----------------------|---------------|
| CPU, memory, uptime | Already in the work's `oid_maps`, resolved centrally | None |
| Special readings | Already in each host's `custom_oids`, chosen centrally | None |
| `health` by `use` | The poller's own code, by device type | None for a type whose plan is in `DEVICE_PLANS`; for a new type, the poller must be of a version that has the definition file |
| `health` by `table` | New optional work key `health_tables`: per device type, the validated declared tables | The agent compiles them with the same function as central; an older agent ignores the key |
| Recognition, identity | Not at all: discovery and the SNMP test run centrally | None |

The work's `protocol` number stays 1: every addition is an optional key, and
the agent already reads the work with `.get`. Central knows each poller's
app version (`agent_version`, from the version header). When a host on a
poller has a definition whose tables the poller's version cannot read, the
poller's page and the device page say so ("poller *name* is older than this
definition: its power and fan tables are not read there"); CPU, memory and
readings are still read, because they need nothing from the agent.

A poller never loads an administrator's definition from a database (it has
none) and never trusts the work blindly: `health_tables` goes through the
same validator and limits on the agent as a file does on central. Results
come back through `remote_poller_protocol.clean_result`, which already
rebuilds each health and custom value, so a poller cannot inject a key a
definition did not declare.

## Versions

Three numbers, three purposes:

- **`schema`** is the format. The loader knows a range (`1` to its
  current). A lower schema is upgraded in memory by small functions, one per
  step, and the stored text is left as it was written. A higher schema is not loaded: the
  definition is listed as "needs a newer Plexus" and the device types it
  served fall back to the next rule of the resolution order. This is what
  happens to an administrator's definitions after a downgrade of the app, or
  when a remote poller is older than central.
- **`revision`** is the content of one definition. Built-in files change
  only with an app release, so app version plus key fixes the content; the
  revision is what a person and the log quote, and what an override is
  compared with.
- The **app version** of a remote poller, above.

Metric names of `readings` and `table` keys are part of the contract with
stored samples, alert rules and open alerts. A revision may add, and may
change an OID behind a name; it never renames. A reading that must go is
removed (its history ages out by retention), and a renamed concept gets a
new name. A check in the loader's tests compares each built-in file with a
recorded list of every name ever shipped (`tests/data/`), failing when one
disappears without being listed as retired.

## An administrator's own definitions

Stored in the database, not as files on the server: a container's file
system is replaced at upgrade, an installation with several app processes
has several file systems, and the database is what backups and the audit
log already cover.

Table `device_definitions` (a migration in step 6): `id`, `def_key`
(unique), `title`, `device_type`, `schema`, `revision`, `body` (the YAML
text as uploaded, at most 64 KB), `enabled`, `based_on_revision` (when it
overrides a built-in), `created_by`, `created_at`, `updated_by`,
`updated_at`.

- **Who**: administrators only, on an admin router mounted with
  `require_admin` as the vendor OID and OID profile writes are; every create, change,
  enable, disable and delete is an audit entry. Viewing is for whoever may
  view OID profiles. A definition holds no secret.
- **New kind of device**: upload or paste the YAML. It is validated in full
  before anything is stored; the answer lists every problem with its path
  (`health[1].states.3: class must be ok, transitional, admin_down, down or
  absent`).
- **Override of a built-in**: a definition with the `key` of a built-in
  replaces it whole while it is enabled ("Customise" copies the built-in
  text into the editor). `based_on_revision` records the built-in revision
  it was copied from; after an upgrade that raises the built-in's revision
  the list shows "the built-in changed since your copy" with a difference
  view, and changes nothing by itself. Deleting or disabling the override
  brings the built-in back. A built-in cannot be deleted or disabled, only
  overridden.
- **Saved disabled**: a new definition is stored with `enabled` off. **Test**
  runs it against one chosen host over SNMP (central, with the host's
  credentials, object scope checked) and shows, without storing anything:
  whether `match` holds, each identity field with its source, CPU and memory
  as the poll would compute them, each declared table's rows with kind and
  class, each reading. **Enable** is a separate, confirmed action that names
  how many hosts of that device type it will apply to.
- **Two administrators at once**: a change carries the `updated_at` it was
  loaded with; when the row has moved on, the save is refused with "changed
  by *user* since you opened it" and the editor keeps the text. Enable and
  disable are single-row updates and the last one wins, each audited.
- **Export**: the YAML of any definition downloads as a file, so a
  definition made on one installation can be uploaded on another, or offered
  for inclusion as a built-in.

## Load limits

At load (a file at start, an upload at save, `health_tables` on an agent):

| Limit | Value |
|-------|-------|
| Size of one definition | 64 KB |
| YAML anchors and aliases | refused (a document containing an alias event is an error) |
| Nesting depth | 6 |
| Definitions in all (built-in plus own) | 500; an administrator's own: 200 |
| `sys_object_id` prefixes / words per list | 50 / 20, each word 2 to 64 characters |
| `answers` OIDs | 2 |
| Identity sources in all | 20 |
| `health` items / declared tables | 30 / 6 |
| `states` of a table / `kind_by_name` rules | 64 / 20 |
| `readings` | 40, of them 5 tables (and `custom_oids` limits inside an entry) |
| Any text | 255 characters; `notes` 4000 |

At read (per host and poll), the existing limits stand and are the only
ones: `snmp_health.OIDS_PER_GET`, `health_checks.WALK_MAX_ROWS` and the
empty-table rule (a table walked empty three polls running is asked once an
hour), `custom_oids.MAX_OIDS_PER_HOST`, `MAX_TABLES_PER_HOST`,
`MAX_TABLE_ROWS`, `MAX_VALUES_PER_HOST`. A definition adds requests only
inside them.

Loading happens once at app start for the built-in files (a few hundred
small files; parsed and validated off the event loop, results kept in
memory) and through a `PayloadCache` for the database ones, as
`custom_oids._PROFILE_CACHE` does: a TTL of 300 s, cleared in the process
that saves. Another app process sees a change within the TTL, the same
delay a profile change has today. A poll costs no query and no file read.

## A wrong definition

**It does not load** (bad YAML, unknown key, a limit, a bad OID, a schema
too new):

- An upload is refused; nothing is stored.
- A stored own definition that stops validating (after a downgrade, or
  because a limit was tightened) is skipped, logged once per load with its
  key and the first problem, and shown in the list with that problem. The
  others load. Its device types fall back down the resolution order.
- A built-in file cannot reach a release in that state: a test loads every
  file through the same validator (step 1). At run time a built-in file that
  is missing, unreadable or damaged is treated the same way as a bad stored
  one, and the folder missing altogether logs one error and leaves Plexus
  exactly on today's code paths. Start-up never fails on a definition.

**It loads but is wrong for the device** (an OID the device does not have,
a column of another kind, a wrong state value):

- It can never fail a poll or mark a host down: every read a definition adds
  goes through `custom_oids.read_entries` or `health_checks.read_health`,
  which already contain their own failures.
- An identity source that answers nothing or nonsense is skipped; the field
  keeps today's value. A serial placeholder is filtered.
- A CPU or memory OID that answers nothing gives no value for that poll, as
  a wrong vendor OID entry does today. `cpu_memory.read_cpu` already drops
  a processor row outside 0 to 100; whether `read_memory` bounds every form
  the same way is checked in step 3, and a missing bound is added for
  definition-sourced maps only, so built-in types are untouched.
- A declared table whose state column returns a value not in `states` shows
  the row as "unknown state *n*" and raises nothing. A table that never
  answers costs one walk an hour after its third empty poll.
- **Seeing it**: the device page's SNMP section names the definition and
  revision in use and, per part, when it last gave a value. The definition's
  own page counts hosts it applies to and hosts where a part has never
  answered. That is where a wrong definition is noticed.
- **Undoing it**: disable or delete the definition (own), or remove the
  override (built-in). The next poll resolves without it. Identity values
  it filled in stay as ordinary host fields an operator can edit; samples
  age out by retention. Alerts it opened on a declared table must be
  resolved when the table leaves the host's plan: step 7 checks what
  `health_checks` does today with an open alert of a source no longer in
  the plan, and adds the resolve if it is not there. No stored data
  is rewritten when a definition is enabled, so there is nothing to migrate
  back.
- **A restart partway through** a save or an enable changes nothing: each is
  one transaction on one row, and the in-memory form is rebuilt from the
  files and rows at start.

## Conflicts between two definitions

**Same key.** Built-in file names are unique by the file system and checked
equal to `key`. `def_key` is unique in the table. Own beats built-in of the
same key (the override, above).

**Same device type.** Two enabled definitions may not serve one device type
(`device_type` and `also_device_types` together) within the same origin: a
test refuses it for built-ins, the save refuses it for an administrator's
("*type* is already served by *title*"). An own definition for a type a
built-in of **another key** serves is allowed and wins for that type; the
list marks the built-in "replaced for *type* by *title*". So a poll's lookup
by device type always has one answer.

**Both match one device at discovery.** Order, first difference decides:

1. origin: an administrator's own before a built-in;
2. the longest matching `sys_object_id` prefix (a definition with none
   counts as zero);
3. the number of `sys_descr_all` words, then of `answers`;
4. the longest matching `sys_descr_any` word.

When the first two candidates are still equal, **neither** is applied: the
device keeps what today's code said (usually `unknown`), the discovery
result records both titles, and the device page offers the choice. A wrong
guess would be worse than none, since the type steers every later poll. The
save of an own definition warns (does not refuse) when its `match` is
identical to that of another enabled definition; identical matches among
built-ins fail a test.

**A definition and the present code disagree** on the device type of a
device today's code recognises: today's code wins (rule 2 of "nothing read
today changes").

**A reading and a profile entry share a metric name**: the profile's entry
is read (above). Two definitions cannot both apply to a host, so two
definitions never collide on a name.

**A declared table and a built-in source** cannot share a key (the `def_`
prefix).

## Worked example: Fortinet FortiGate

File `netcontrol/device_definitions/fortinet_fortigate.yaml`. Fortinet is
chosen because it exercises every section and has a real gap: `sysDescr`
recognises it ("forti") but `_parse_model_and_version` has no FortiOS form:
only its first, general pattern (the word "Version" and a number) could
apply, so a FortiGate whose `sysDescr` does not hold that word gets no
version from SNMP, and its model comes from ENTITY-MIB.

Lines marked **(today)** restate numbers the code already holds, at the
place named. Lines marked **(new)** are objects the code does not read
today; their numbers are written here from the MIB module's known layout
and **have not been checked against the MIB text for this document**. Step 2
checks each against FORTINET-CORE-MIB and FORTINET-FORTIGATE-MIB before the
file ships, and drops any that do not hold.

```yaml
schema: 1
key: fortinet_fortigate
revision: 1
title: Fortinet FortiGate
vendor: Fortinet                 # (today) VENDOR_OID_DEFAULTS["fortinet"]["vendor"]
device_type: fortinet            # (today) the type _infer_vendor_os_from_text gives
os: fortios
category: firewall               # (today) _infer_device_category: fortinet -> firewall

match:
  # (new) FORTINET-FORTIGATE-MIB fgModel: the sysObjectID of a FortiGate
  # lies under fnFortiGateMib.1. Used only when today's sysDescr rule
  # ("forti" in the text) did not already name the device.
  sys_object_id: ["1.3.6.1.4.1.12356.101.1"]

identity:
  name:
    - oid: "1.3.6.1.2.1.1.5.0"                 # (today) sysName
  model:
    - oid: "1.3.6.1.2.1.47.1.1.1.1.13.1"       # (today) entPhysicalModelName.1
  serial:
    - oid: "1.3.6.1.2.1.47.1.1.1.1.11.1"       # (today) entPhysicalSerialNum.1
    - oid: "1.3.6.1.4.1.12356.100.1.1.1.0"     # (new) FORTINET-CORE-MIB fnSysSerial
  version:
    # (new) fgSysVersion, a text such as "v7.4.1,build2463,230830 (GA)":
    # keep what lies between the leading "v" and the first comma.
    - oid: "1.3.6.1.4.1.12356.101.4.1.1.0"
      after: "v"
      until: ","

cpu:
  oid: "1.3.6.1.4.1.12356.101.4.1.3.0"         # (today) fgSysCpuUsage
  walk: false                                  # (today) cpu_walk 0
memory:
  used: "1.3.6.1.4.1.12356.101.4.1.4.0"        # (today) fgSysMemUsage, a percent
  free: ""
  total: "1.3.6.1.4.1.12356.101.4.1.5.0"       # (today) fgSysMemCapacity, KB
uptime:
  oid: "1.3.6.1.2.1.1.3"                       # (today) sysUpTime

health:
  # (today) DEVICE_PLANS["fortinet"], in its order:
  #   (_chain(env.FORTINET_SENSORS), *STANDARD, _chain(ha.FORTIGATE_HA))
  - use: fortinet_hw_sensor      # fgHwSensorEntAlarmStatus; power, fan, temperature by name
  - use: standard                # BGP, OSPF, IS-IS, VRRP, PoE, LACP
  - use: fortigate_ha            # fgHaSystemMode, fgHaStatsSyncStatus

readings:
  # (new) FORTINET-FORTIGATE-MIB fgSystemInfo scalars.
  - metric_name: fg_sessions
    label: Active sessions
    oid: "1.3.6.1.4.1.12356.101.4.1.8.0"       # fgSysSesCount
    type: gauge
  - metric_name: fg_disk_used_mb
    label: Log disk used (MB)
    oid: "1.3.6.1.4.1.12356.101.4.1.6.0"       # fgSysDiskUsage
    type: gauge
  - metric_name: fg_disk_size_mb
    label: Log disk size (MB)
    oid: "1.3.6.1.4.1.12356.101.4.1.7.0"       # fgSysDiskCapacity
    type: gauge
  # (new) The sensor readings measured_values cannot take (no
  # ENTITY-SENSOR-MIB on FortiOS): one row per hardware sensor, named by
  # the sensor.
  - metric_name: fg_sensor_value
    label: Hardware sensor
    oid: "1.3.6.1.4.1.12356.101.4.3.2.1.3"     # fgHwSensorEntValue
    table: true
    label_oid: "1.3.6.1.4.1.12356.101.4.3.2.1.2"   # (today) fgHwSensorEntName
    type: gauge
    aggregate: max

notes: >
  FORTINET-CORE-MIB (fnCoreMib 1.3.6.1.4.1.12356.100) and
  FORTINET-FORTIGATE-MIB (fnFortiGateMib 1.3.6.1.4.1.12356.101).
  FortiSwitch and FortiAP are other kinds of device and are not matched.
```

What this file changes for a FortiGate, and what it does not:

| Subject | Today | With the definition |
|---------|-------|---------------------|
| Recognition | "forti" in `sysDescr` gives `fortinet` | The same; a FortiGate whose `sysDescr` an administrator has changed, so the word is gone, is now recognised by `sysObjectID` |
| Name, model | `sysName`, `entPhysicalModelName.1` | The same objects, the same values |
| Serial | `entPhysicalSerialNum.1` | The same; `fnSysSerial` only when that is empty |
| Version | Empty unless `sysDescr` holds "Version" and a number | `fgSysVersion`, cut to the release number, when empty |
| CPU, memory, uptime | The `fortinet` OID map | An OID map equal key for key (the step 3 test) |
| Power, fan, temperature, HA, routing | `DEVICE_PLANS["fortinet"]` | The same sources in the same order (the step 3 test) |
| Readings | None | Four custom metrics, after any profile entries |
| Remote poller | OID map in the work; plan from the agent's code | The same, plus the four readings in the host's `custom_oids`; no agent change |

Open points of the example, for step 2 to settle from the MIB text and an
invented walk: whether `fgHwSensorEntValue` (a text column in the MIB)
parses as a number in `custom_oids.value_of` for every sensor, or needs
`type: text`; the units of the two disk objects; and whether `fgSysVersion`
always starts with "v".

Fortinet FortiGate's row in `docs/vendor-monitoring-coverage.md` gains the
version source and the readings when step 4 lands, with "checked against
invented walks only" until a live device confirms them.

## Cases this design must handle

| Case | Answer |
|------|--------|
| A restart partway through a save, an enable or a load | One transaction per change; memory rebuilt from files and rows at start; start never fails on a definition ([A wrong definition](#a-wrong-definition)) |
| An administrator changes a definition and confirms | Stored samples, alert rules and open alerts survive because metric names and table keys never rename ([Versions](#versions)); identity already filled is kept |
| Two administrators edit at once; one never finishes | The second save is refused with who changed it; an unsaved edit holds no lock and blocks nobody ([An administrator's own definitions](#an-administrators-own-definitions)) |
| Several app processes, central and remote pollers of different versions | Cache TTL between processes; optional work keys and the version notice for pollers ([Remote pollers](#remote-pollers)) |
| The definitions folder or PyYAML missing or unreadable | One logged error, today's code paths; PyYAML is already a pinned requirement, so no new dependency |
| Old data: a stored definition of an older or newer schema, a host with an old device type | Older upgraded in memory, newer skipped and listed; hosts are never retyped ([Versions](#versions), [Recognition](#recognition)) |
| A wrong definition; a conflict between two | Their own sections above |

## Steps

Each step is one reviewable change that leaves the app working, with its
tests, the user guide (`docs/monitoring.md`), the coverage table and the
agent index kept true in the same change. Steps 1 to 4 add no table and no
page.

1. **Format, loader and validator.** New module
   `netcontrol/device_definitions.py` (dataclasses, `parse_definition`, the
   limits, alias refusal, schema range) and the folder with no files yet.
   Reuses `custom_oids._OID_RE` (moved to a shared name), `parse_entries`
   and `safe_expr`. Tests: every limit, every error path, a round trip.
   Nothing calls it.
2. **The first built-in file: Fortinet FortiGate**, as above, with each
   **(new)** number checked against the MIB text and an invented walk as a
   test fixture. Still nothing calls it. Done when the file loads and its
   open points are settled in the file's notes.
3. **Compile and prove equality.** Functions that turn a definition into an
   OID map entry and a plan (`health` by `use` through a source registry in
   `health_checks`). A test asserts, for every built-in file, that the
   compiled OID map equals `VENDOR_OID_DEFAULTS` for its device types and
   the compiled plan equals `DEVICE_PLANS` (same sources, same order). The
   poll still uses the dictionaries. This test is the guard for rule 1.
4. **Use definitions for what is new.** `sysObjectID` in the discovery GET;
   recognition for devices today's code calls `unknown`; identity fill for
   empty fields; readings appended in `entries_for_host`; the read-only
   profile on the OID Profiles page; the definition named on the device
   page. Existing types read what they read before, plus their readings.
   Remote pollers need no change.
5. **Write out the other built-in vendors**, one small change per vendor
   family (Cisco IOS and IOS XE, NX-OS, ASA and FTD, Juniper, Arista, Palo
   Alto, HPE Aruba, Netgear, Cato Socket, APC, Synology), each held by the
   step 3 test. When all are in and the test covers every key of both
   dictionaries, `VENDOR_OID_DEFAULTS` and `DEVICE_PLANS` are built from the
   files at import, the dictionaries' literal text is deleted, and a
   snapshot of their former content stays in the test. The substring rule
   of the built-in map is kept by the compile step for the types that rely
   on it.
6. **An administrator's own definitions.** Migration for
   `device_definitions`, query functions in `routes/db/`, admin API with the
   feature gate and audit, the cache, the resolution order's rule 2, the
   same-type and same-match conflict checks, **Test** against a host. Tests
   include a second user without the right, and the two-administrator save.
7. **Declared health tables.** `table` items compiled to `TableSource`;
   `health_tables` in the remote poller work, validated on the agent; the
   "poller is older" notice from `agent_version`.
8. **The page.** List, editor with validation messages, Test, the confirmed
   Enable, override and difference view, export; the device type suggestion
   on the device page; the user guide and in-app Help.
9. **Device coverage in bulk.** New built-in definitions for kinds of device
   Plexus does not know, each from its vendor's MIB text with an invented
   walk; the name-history check of [Versions](#versions) starts here, at the
   first release that ships definitions to users.

Steps 6 to 8 do not depend on step 5 and can run beside it; step 7 depends
on 3 and 6; step 9 depends on 4 and, for devices that need a declared table,
on 7.
