# Company-Readiness Plan (3 Weeks)

## Week 8-10: Network Management Platform Maturity

### Later (Enterprise and Ecosystem)
- [ ] Add firmware/OS lifecycle management with staged upgrade workflows.
- [ ] Add multi-vendor adapter framework with pluggable device drivers.
  - [x] Phase 1 - foundation: new `netcontrol/drivers/` package with a stateless `Driver` ABC, a `NetflowConfig` dataclass for capability inputs, a module-level registry keyed on Plexus `device_type` strings (`@register_driver` rejects duplicates so import order can't silently shadow a driver), `get_driver()` lookup that falls back to a `GenericDriver` whose capability methods raise `DriverCapabilityError`, and concrete `CiscoIOSDriver` / `CiscoXEDriver` / `CiscoNXOSDriver` (the last handles both `cisco_nxos` and `cisco_nxos_ssh`) that port the three existing Flexible-vs-classic NetFlow command builders verbatim. `templates/playbooks/netflow_enable.py` now resolves a driver per host, calls `driver.build_netflow_config(NetflowConfig(...))`, and uses `driver.netflow_verify_command()` instead of the old `if device_type == "cisco_ios"` branch - so the playbook is vendor-neutral and unknown vendors fail loudly per-host instead of silently emitting Cisco syntax. 18-test coverage in `tests/test_drivers.py` including a line-for-line regression assert against the pre-refactor builder output so behaviour is provably unchanged on the wire.
  - [x] Phase 2 - config-backup capability + shared.py refactor: extended the `Driver` ABC with `capture_running_config_command()` and `save_config_commands()` so the show-command used by every backup/drift/lab/compliance path is now a driver capability instead of a literal `"show running-config"` baked into `netcontrol/routes/shared.py`. The three near-duplicate helpers (`_capture_running_config`, `_run_show_command`, `_push_config_to_device`) were collapsed into a single `_open_netmiko_session()` helper that owns the SSHDetect-or-not / ConnectHandler / enable() lifecycle and returns the autodetected device_type so callers can resolve the right driver after `cisco_ios` upgrades to `cisco_xe` mid-session. `_capture_running_config` now consults the resolved driver and falls back to `"show running-config"` only when the driver doesn't implement the capability (so unknown vendors keep working until a real driver ships). Save commands diverge per platform: IOS / IOS-XE return `["write memory"]`, NX-OS returns `["copy running-config startup-config"]` (NX-OS rejects `write memory`); the existing `_push_config_to_device` still uses Netmiko's `conn.save_config()` which already handles that, so `save_config_commands()` is the explicit form for routes that bypass Netmiko's high-level helper. 15 new tests in `tests/test_drivers.py` (new capability + Generic fallback raising) and `tests/test_shared_session.py` (autodetect on/off, fallback when SSHDetect returns None, enable() gated on `secret`, driver-command path, unknown-vendor fallback, finally-disconnect on command failure, send_config_set + save round-trip). 90 tests across the touched modules pass (drivers + shared-session + inventory_serial + lab_runtime + config_drift + config_backup_search + flow_collector); the inventory_serial / lab_runtime tests are the meaningful regression check since they monkeypatch the shared helpers by name and depend on the signatures staying stable.
  - [x] Phase 3 - SNMPv3 capability + playbook refactor: extended the `Driver` ABC with four SNMPv3 capabilities (`snmpv3_show_existing_command()`, `snmpv3_engine_id_show_command()`, `snmpv3_engine_id_pin_command(engine_id)`, `snmpv3_verify_users_command()`) so `templates/playbooks/snmpv3_configurator.py` no longer hard-codes Cisco syntax. The playbook now resolves a driver per host before opening the SSH session and refuses to run against any device whose `device_type` resolves to `GenericDriver` (Cisco syntax against an unknown vendor would silently misconfigure the box). All four show/verify steps inside `_process_real_device` route through the driver instead of literals. Engine-ID pinning diverges by platform: IOS / IOS-XE return `show snmp engineID` + `snmp-server engineID local <id>` (regen of the engine ID localizes SNMPv3 keys and would silently invalidate every user); NX-OS persists the engine ID by default and has no `snmp-server engineID local` config, so its driver returns empty strings for both the show and pin commands and the shared `pin_snmp_engine_id` helper short-circuits with a "platform-managed; skipping pin" info event. `templates/playbooks/_common.py:pin_snmp_engine_id` now takes a `driver` arg and reads its commands from there; `template_configurator.py`'s SNMP pin call site was updated to match and refuses to pin when the resolved driver is `GenericDriver`. 11 new tests: 7 in `tests/test_drivers.py` (Generic raises on all four SNMPv3 methods; IOS / XE / NX-OS surface assertions including NX-OS's empty-string contract) and 4 in the new `tests/test_snmpv3_playbook.py` (unknown vendor is skipped before SSH; show-existing routes through the driver on dry-run; NX-OS skips the engine-ID pin without erroring or sending the bogus command; live IOS-XE push uses the driver's verify command and calls `conn.save_config()` exactly once). 110 tests pass across the regression sweep (drivers + snmpv3-playbook + shared-session + inventory_serial + lab_runtime + config_drift + config_backup_search + flow_collector).
  - [x] Phase 4 - health-check / serial capability + inventory refactor: extended the `Driver` ABC with three fingerprinting capabilities (`show_version_command()`, `serial_number_show_command()`, `parse_serial_number(output)`) so the inventory fetch-serial endpoint is no longer wired to IOS/XE syntax. IOS and IOS-XE return `show version | include System Serial Number` and parse the `System Serial Number : <id>` line; NX-OS returns `show version | include "Processor Board ID"` and parses `Processor Board ID FOX...` (NX-OS uses a different label, no colon between label and value, and the include filter needs the quoted multi-word phrase to match - sending the IOS form to NX-OS would silently return zero rows and the parser would never find a serial). `netcontrol/routes/inventory.py`'s `fetch_host_serial` and `bulk_fetch_group_serials` now resolve a driver per host, 422 with a clear "no driver registered" message when the resolved driver is `GenericDriver` (the guard runs *before* `_run_show_command` so unknown vendors never get an SSH session), and route both the show command and the parser through the driver. The 30-line copy-pasted serial-parsing loop in each handler was replaced with a single call to `driver.parse_serial_number()`. 6 new tests: 4 in `tests/test_drivers.py` (Generic raises on all three health-check methods; IOS/XE surface + parser assertions including the multi-line-with-noise case; NX-OS uses `Processor Board ID` with both the space-separated and colon-separated output shapes and refuses to match the IOS "System Serial Number" wording - regression guard against mixing parsers across vendors) and 2 in `tests/test_inventory_serial.py` (unknown vendor 422s before SSH, asserting `_run_show_command` was never called; an `cisco_nxos` host successfully pulls a serial via the NX-OS show command and the captured command string is the NX-OS form, not the IOS form). 116 tests pass across the regression sweep (drivers + snmpv3-playbook + shared-session + inventory_serial + lab_runtime + config_drift + config_backup_search + flow_collector).
  - [x] Phase 5 - first non-Cisco driver (Juniper Junos): new `netcontrol/drivers/juniper_junos.py` implements every capability shipped in Phases 1-4 against Junos syntax, proving the framework accommodates a fundamentally different config language. NetFlow uses Junos "set" statements under `forwarding-options sampling` + `services flow-monitoring version9 template` rather than Cisco's config-mode stanzas; per-interface enablement is `set interfaces <intf> unit 0 family inet sampling input/output` (no `ip flow ingress`); sampling rate is honoured natively via `input rate N` (unlike classic IOS which ignores the field entirely). Config capture uses `show configuration | display set` so the diff/backup code gets line-oriented text instead of Junos's curly-brace tree; save returns an empty list because Junos's `commit` already persists the candidate config (Netmiko's `save_config()` on a Junos session calls `commit` itself, so no extra step is needed). SNMPv3 surface uses `show configuration snmp | display set` for existing and the Junos-flavoured `show snmp v3 user` for verify (not Cisco's `show snmp user` - routing the Cisco form at Junos would parse-error); engine-ID pinning short-circuits exactly like NX-OS does (Junos persists the engine ID across reboots and the operational flow doesn't require pinning). Health-check uses `show chassis hardware | match Chassis` and a dedicated parser that anchors on lines *starting* with "Chassis" (not lines that merely contain the word - the Routing-Engine and FPC rows reference the chassis in their description text and would mislead a contains-style parser), pulling the first alphanumeric token of length >= 6 from the Chassis row's columns. Driver registers under Netmiko's `juniper_junos` device_type string, which is already what `routes/inventory.py` and `routes/snmp.py` infer from device banners + sysDescr - so the existing vendor-autodetect paths Just Work once the driver is in the registry, no inventory schema changes needed. 8 new tests in `tests/test_drivers.py`: registry resolves `juniper_junos` to the new driver class and `registered_device_types()` reflects it; NetFlow output is entirely `set ...` lines with collector/port/version9 wiring and per-interface input+output sampling; sampling rate is plumbed through (rate=1 vs rate=1024 differ only in the input-rate line - guards against accidentally coupling other knobs to the rate); verify command, config capture + empty save list, SNMPv3 surface with empty engine-ID strings, health-check capabilities including the misleading "Routing Engine ... chassis" row that the parser must reject. 124 tests pass across the regression sweep (drivers + snmpv3-playbook + shared-session + inventory_serial + lab_runtime + config_drift + config_backup_search + flow_collector).
  - [x] Phase 6 - software-upgrade capability + upgrade route refactor: extended the `Driver` ABC with three upgrade capabilities (`upgrade_install_add_command(image_path)`, `upgrade_activate_commands(image_path)`, `upgrade_commit_command()`) so `netcontrol/routes/upgrades.py` no longer hard-codes Cisco IOS-XE install-mode verbs (`install add file`, `install activate prompt-level none`, `install commit`) into the device-phase functions. `CiscoXEDriver` implements all three (returns the install-mode verbs that the route used to embed verbatim, with `prompt-level none` preserved on activate so the command is non-interactive before the reload drops the SSH session). `CiscoIOSDriver`, `CiscoNXOSDriver`, and `JuniperJunosDriver` intentionally leave the upgrade methods unimplemented - their actual upgrade verbs are meaningfully different shapes (classic IOS: `copy tftp:` + `boot system flash:` + `reload`; NX-OS: `install all nxos <image>` as a single command, no separate add/activate split; Junos: `request system software add ... no-validate` + `request system reboot` as one combined operation) and the route hasn't been generalized to those shapes yet, so raising `DriverCapabilityError` makes a non-Cisco-XE upgrade attempt fail loudly instead of silently shipping IOS-XE syntax at a Junos/NX-OS/classic-IOS SSH session. The route refactor adds a `_resolve_device_type(dev)` helper that reads the host's real device_type off the `hosts` table (one lookup per phase, falls back to `cisco_xe` for ad-hoc IP campaigns with no host record) and threads it through `_build_device_params`, `_connect_device`, `_run_install_add_prestage`, and `_wait_for_reboot` so Netmiko opens the SSH session with the right CLI handler for the platform - previously every upgrade connection used `device_type="cisco_xe"` regardless of the host's actual vendor, which meant a Junos host would have its prompts mis-parsed by Netmiko before any command was even sent. The five device-phase functions (`_device_prestage`, `_device_transfer`, `_device_activate`, `_device_verify`, `_device_verify_prestage`) all resolve device_type once at the top and pass it through; the activate flow now iterates over the driver's command list so a future multi-command vendor (Junos's add + reboot) works without restructuring the loop; commit short-circuits cleanly when the driver returns an empty string (the surface NX-OS/Junos would use when they ship). 7 new tests in `tests/test_drivers.py`: cisco_xe install-add returns full-path verb, activate returns `["install activate prompt-level none"]` exactly (regression guard against dropping the suffix that suppresses the interactive prompt), commit returns `install commit`; cisco_ios / cisco_nxos / juniper_junos all raise `DriverCapabilityError` on all three methods (regression guard against accidentally re-routing through a Cisco-XE flow); generic driver raises on all three. 45 driver tests pass across the regression sweep (drivers + snmpv3-playbook + shared-session + inventory_serial + lab_runtime + config_drift + config_backup_search + flow_collector). Note: only the driver-level capability surface is multi-vendor at this phase - the upgrade route still implements the IOS-XE add/activate/commit flow specifically, so non-IOS-XE hosts will fail at the driver-capability check rather than completing an upgrade. A future Phase 7 could ship a Junos-aware upgrade flow that handles the single-phase add+reboot model.
  - [x] Phase 7 - Junos single-phase upgrade flow: extended the `Driver` ABC with `upgrade_has_discrete_prestage()` (default `False`) so the upgrade route can ask each driver whether the platform splits "stage now, activate later" (IOS-XE install-mode: two distinct phases with an operator-approval gate in between) from "add+reboot in one operation" (Junos, NX-OS, classic IOS). `CiscoXEDriver` overrides to `True` so the existing two-phase route behaviour is preserved exactly. `JuniperJunosDriver` now implements `upgrade_activate_commands()` returning `["request system software add <path> no-validate reboot"]` - a single combined command where `no-validate` is critical (without it Junos prompts for cross-platform validation confirmation and the SSH session blocks forever before the reboot drops it) and inline `reboot` skips the second "Reboot the system?" prompt; `upgrade_commit_command()` returns `""` (Junos persists the new image automatically on boot, no operator-visible commit knob). `upgrade_install_add_command()` is intentionally left raising `DriverCapabilityError` on Junos - the route should consult `upgrade_has_discrete_prestage()` and skip install-add entirely rather than reach the per-call raise, but the raise is a defense-in-depth guard against future callers that bypass the new gate. Route refactor in `netcontrol/routes/upgrades.py`: `_run_install_add_prestage` now short-circuits at the top when `driver.upgrade_has_discrete_prestage()` is False, emits `info "Platform combines add+activate; deferring stage until activate phase"` so the operator log is unambiguous about why install-add was skipped, and returns `(True, None)` so the transfer phase completes cleanly and the activate phase can do both halves at once via the driver's command list (the Phase 6 multi-command iterate-and-break loop already handles this shape). 7 new driver tests (`test_juniper_junos_upgrade_is_single_phase`, `test_juniper_junos_activate_uses_single_combined_command`, `test_juniper_junos_commit_is_no_op`, `test_cisco_xe_has_discrete_prestage`, `test_single_phase_default_for_drivers_without_install_mode`, the existing test_juniper_junos_does_not_implement_install_mode reworked because Junos now implements two of the three) plus 2 in new `tests/test_upgrades_prestage.py` that confirm Junos hosts never have install-add commands sent to the device (regression guard against silently shipping IOS-XE syntax at a Junos session) and that cisco_xe still fires the real install-add. 49 driver tests + 137-test regression sweep pass (drivers + upgrades-prestage + snmpv3-playbook + shared-session + inventory_serial + lab_runtime + config_drift + config_backup_search + flow_collector). Note: the upgrade route's `_device_prestage` still runs IOS-XE-specific `write memory` and `install remove inactive` housekeeping commands; both are wrapped in try/except so a Junos host emits warn-level events but doesn't fail, but a future phase could either gate them on a driver capability or move them into a driver-supplied "prestage_cleanup_commands()" list.
  - [x] Phase 8 - NX-OS single-phase upgrade flow: `CiscoNXOSDriver` now implements `upgrade_activate_commands()` returning `["install all nxos <path>"]` - the canonical single-command NX-OS upgrade verb that validates, sets the boot variable, copies to standby on dual-sup chassis, and reloads in one operation. `upgrade_commit_command()` returns `""` so the route skips the post-reload commit (NX-OS auto-commits the boot variable once the device successfully boots into the new image - there is no analogue to IOS-XE's `install commit`). `upgrade_install_add_command()` intentionally still raises `DriverCapabilityError` as defense-in-depth: the route consults `upgrade_has_discrete_prestage()` (inherits False from the base added in Phase 7) and short-circuits the prestage call entirely, but if a future caller bypasses the gate the raise surfaces the bug instead of silently sending IOS-XE syntax at an NX-OS session (`install activate` is parsed as `install all` + garbage on NX-OS and would corrupt the boot variable). No route changes were needed - Phase 7's `_run_install_add_prestage` short-circuit and the activate phase's multi-command loop already handle the NX-OS shape; this phase just lights up the driver methods so the route's `DriverCapabilityError` exit at activate flips to a successful end-to-end upgrade on NX-OS hosts. 5 new driver tests replace the obsolete `test_cisco_nxos_does_not_implement_install_mode`: `test_cisco_nxos_upgrade_is_single_phase` (prestage gate is False; install-add still raises), `test_cisco_nxos_activate_uses_install_all_nxos` (asserts exact `["install all nxos bootflash:nxos.10.3.4a.M.bin"]` - regression guard against dropping the `nxos` keyword which would select a different target image set and prompt interactively), `test_cisco_nxos_activate_preserves_caller_path_format` (regression guard against the driver silently rewriting `bootflash:/` vs `bootflash:`), `test_cisco_nxos_commit_is_no_op` (empty string), and `test_cisco_nxos_ssh_alias_shares_upgrade_methods` (the `cisco_nxos_ssh` Netmiko alias must produce identical upgrade output - autodetect could pick either alias and the upgrade flow can't silently diverge based on which one Netmiko returned). 1 new test in `tests/test_upgrades_prestage.py`: `test_run_install_add_prestage_short_circuits_for_cisco_nxos` asserts no commands hit the device and the operator sees a "defer" message (mirrors the Phase 7 Junos coverage; locks in that the prestage helper never accidentally sends `install all nxos` from the wrong phase). 142-test regression sweep pass (drivers + upgrades-prestage + snmpv3-playbook + shared-session + inventory_serial + lab_runtime + config_drift + config_backup_search + flow_collector).
  - [x] Phase 9 - Arista EOS driver (second non-Cisco vendor, full capability surface): new `netcontrol/drivers/arista_eos.py` implements every capability shipped in Phases 1-8 against EOS syntax. NetFlow uses EOS's nested `flow tracking hardware` / `tracker` / `exporter` stanzas (with `format ipfix version 10`, `template interval`, `record export` timers, top-level `sample N` for sampling rate, and per-interface `flow tracker hardware <name>` attachment) rather than Cisco's flat `flow record` + `flow exporter` + `flow monitor` triad - emitting Cisco Flexible NetFlow lines at an EOS session would parse-error on the first `flow record` line. Verify command is `show flow tracking hardware` (the Cisco `show flow exporter` form does not exist on EOS). Config capture is the Cisco-style `show running-config`; save uses `copy running-config startup-config` (Arista's documented form, mirrors the NX-OS driver so both datacenter platforms share the explicit-copy save surface). SNMPv3 surface mirrors IOS-XE: EOS supports the `snmp-server engineID local` config knob and prints the running engine ID via `show snmp engineID` - so unlike NX-OS / Junos (which return empty strings because the platform manages the engine ID), the EOS driver returns real pin/show commands and the playbook actually pins the engine ID before SNMPv3 user changes. Health-check uses `show version` with the EOS-specific include filter `Serial number` (lowercase `n`, colon, variable whitespace) - the IOS form `System Serial Number` does not appear in EOS output, so the IOS filter returns zero rows on EOS and vice-versa. The serial parser anchors on `serial number` at the start of the stripped line (case-insensitive via `.lower().startswith()`) and splits on `:` - regression-guarded against unrelated `<label>: <value>` lines like "Hardware version:" / "Software image version:" that share the colon shape. Upgrade is single-phase: `upgrade_activate_commands()` returns `["install source <path>", "reload now"]` - two commands where `install source` validates + sets the boot image (synchronous, prints validation errors before the prompt returns) and `reload now` drops the SSH session (using bare `reload` would prompt for "Save current configuration?" / "Proceed with reload?" and hang the route forever; the `now` qualifier skips both). `upgrade_commit_command()` returns `""` (EOS auto-persists the boot image selection on successful boot, same pattern Junos / NX-OS use). `upgrade_install_add_command()` intentionally still raises `DriverCapabilityError` as defense-in-depth: the route consults `upgrade_has_discrete_prestage()` (inherits False from the base added in Phase 7) and short-circuits the prestage call entirely, but if a future caller bypasses the gate the raise surfaces the bug instead of silently sending IOS-XE syntax at an EOS session. Driver registers under Netmiko's `arista_eos` device_type, which is already what `routes/inventory.py` and `routes/snmp.py` infer from EOS device banners + sysDescr - the existing vendor-autodetect paths Just Work once the driver is in the registry, no inventory schema changes needed. No route changes were required - Phase 6's multi-command activate loop and Phase 7's prestage short-circuit already handle the single-phase EOS shape. 14 new tests in `tests/test_drivers.py`: `test_registry_resolves_arista_eos` + `test_registered_device_types_includes_cisco_set` updated to assert `arista_eos` is in the registry and resolves to `AristaEOSDriver` with vendor=`arista`; `test_arista_eos_build_netflow_config_uses_flow_tracking` (anchors on the EOS top-level `flow tracking hardware` line and explicitly asserts Cisco's `flow record` / `flow monitor` / `ip flow monitor` keywords never appear - regression guard against accidentally falling through to a Cisco template); `test_arista_eos_netflow_includes_each_interface` (every requested interface gets its own per-interface stanza - guards against the "only-first-interface-bound" regression that would silently lose visibility); `test_arista_eos_netflow_respects_sampling_rate` (rate=1 vs rate=1024 differ only in the `sample N` line - guards against accidentally coupling other knobs to the sample-rate field); `test_arista_eos_verify_command`; `test_arista_eos_config_capture_and_save`; `test_arista_eos_snmpv3_capability_surface` (locks in that EOS gets the real pin command, not the empty-string short-circuit that NX-OS / Junos use - regression guard against accidentally treating EOS as a platform-managed-engine-ID platform); `test_arista_eos_health_check_capability_surface` (EOS-specific Serial-number filter + parser on a realistic show-version sample); `test_arista_eos_parse_serial_handles_tight_whitespace` (single-space-after-colon case for older / minimal EOS outputs - guards against a parser that assumes a fixed column); `test_arista_eos_parse_serial_rejects_unrelated_lines` (Hardware-version / Software-image-version lines that share the `<label>: <value>` shape must not match - the parser must anchor on the leading "Serial number" phrase, not just on the colon); `test_arista_eos_upgrade_is_single_phase`; `test_arista_eos_activate_uses_install_source_then_reload_now` (exact two-command list and order - drop `now` and the route hangs at the reload prompt; reverse the order and the route reboots before validating the image); `test_arista_eos_activate_preserves_caller_path_format` (`file:/mnt/flash/...` and `flash:` both pass through unchanged - regression guard against the driver silently rewriting prefixes); `test_arista_eos_commit_is_no_op`. Also updated `test_single_phase_default_for_drivers_without_install_mode` to include `arista_eos` in the list of drivers that must inherit the False default. 1 new test in `tests/test_upgrades_prestage.py`: `test_run_install_add_prestage_short_circuits_for_arista_eos` asserts no commands hit the device and the operator sees a "defer" message (mirrors the Phase 7 Junos and Phase 8 NX-OS coverage; locks in that the prestage helper never accidentally sends IOS-XE `install add file` syntax at an EOS session). 157-test regression sweep pass (drivers + upgrades-prestage + snmpv3-playbook + shared-session + inventory_serial + lab_runtime + config_drift + config_backup_search + flow_collector).
  - [x] Phase 10 - Cisco IOS-XR driver (service-provider / core platform, second discrete-prestage driver): new `netcontrol/drivers/cisco_xr.py` is the third Cisco driver after IOS / IOS-XE / NX-OS and the second overall (after IOS-XE) to expose `upgrade_has_discrete_prestage() == True`, giving the upgrade route's operator-approval gate non-XE coverage for the first time. NetFlow uses XR's `flow exporter-map` / `flow monitor-map` / `sampler-map` nouns (with destination + transport + version v9 + interface-table/sampler-table options nested inside the exporter-map stanza, cache timers on the monitor-map, sampler-map's `random 1 out-of N` keyword form, and per-interface `flow ipv4 monitor <name> [sampler <name>] ingress` attachment) rather than IOS-XE's flat `flow exporter` / `flow monitor` triad - feeding XE Flexible NetFlow config at an XR session would parse-error on the very first `flow record` line because XR has no such command. The `ipv4` keyword is required on the per-interface attachment (XR has `flow ipv6 monitor` and `flow mpls monitor` variants and makes the operator pick). Verify command is `show flow exporter-map PLEXUS-EXPORT` (the XE wording without the `-map` suffix does not exist on XR and parse-errors). Config capture is `show running-config`; save uses `["commit"]` because XR is commit-based - edits go into a candidate config and must be committed before they take effect. An empty save_config_commands list (the pattern Junos uses) would leave XR candidate edits pending forever and an operator reviewing the box would see "no changes" - so XR explicitly returns `["commit"]`, with regression-guard asserts that XR must NOT emit IOS's `write memory` or NX-OS's `copy running-config startup-config`. SNMPv3 surface mirrors IOS-XE: XR supports the `snmp-server engineID local` config knob and prints the running engine ID via `show snmp engineid` (note: lowercase `id` on XR vs XE's `engineID` - XR's CLI completion shows the lowercase form). Unlike NX-OS / Junos (which return empty strings because the platform manages the engine ID), the XR driver returns real pin/show commands so the playbook actually pins the engine ID before SNMPv3 user changes - without pinning, an engine-ID regen on XR would localize-invalidate every existing SNMPv3 user, same risk as on IOS-XE. Health-check uses `show version` with the XR-specific include filter `"Serial Number"` (capital N, quoted because XR's include is case-sensitive). The serial parser anchors on the literal `Serial Number` phrase (case-sensitive via `.startswith()`, not `.lower().startswith()`) and splits on `:` - the case-sensitivity is the explicit boundary between this parser and the EOS parser (both platforms label the same field but differ only in the capitalisation of "Number" / "number"); a future refactor that switches to `.lower()` would silently start accepting EOS-shaped lines and the cross-vendor parser-mixup is exactly the bug class the driver framework exists to prevent. Upgrade is two-phase install-mode like IOS-XE but with different verbs: `upgrade_install_add_command()` returns `install add source <path>` (the `source` keyword is required - without it XR interprets the command as `install add` with a missing argument and prompts interactively, hanging every XR upgrade); `upgrade_activate_commands()` returns `["install activate synchronous"]` (bare `install activate` activates all newly-added inactive packages, so no op-ID parsing is needed between phases when staging and activate run back-to-back in the route; the `synchronous` keyword is the XR equivalent of XE's `prompt-level none` - both suppress the interactive prompt that would otherwise hang the route, and XE's `prompt-level` noun is not valid on XR); `upgrade_commit_command()` returns `install commit` (without it XR auto-rolls-back to the prior image on the *next* reload, silently undoing the upgrade - same risk and same fix as IOS-XE install mode). Driver registers under Netmiko's `cisco_xr` device_type, which is already what `routes/inventory.py` and `routes/snmp.py` infer from XR device banners + sysDescr. No route changes were required - Phase 6's multi-command activate loop and Phase 7's prestage gating already handle the discrete-prestage XR shape; this phase just lights up the driver methods so the route's `DriverCapabilityError` exit at activate flips to a successful end-to-end upgrade on XR hosts. 16 new tests in `tests/test_drivers.py`: `test_registry_resolves_cisco_xr` + `test_registered_device_types_includes_cisco_set` updated to assert `cisco_xr` is in the registry and resolves to `CiscoXRDriver` with vendor=`cisco`; `test_cisco_xr_build_netflow_config_uses_xr_nouns` (anchors on the XR `flow exporter-map` / `flow monitor-map` lines and explicitly asserts XE's `flow record` / path-less `flow exporter` / `flow monitor` keywords and `ip flow monitor` per-interface attachment never appear - regression guard against accidentally falling through to an XE template); `test_cisco_xr_netflow_includes_each_interface` (every requested interface gets its own per-interface stanza - guards against the "only-first-interface-bound" regression that would silently lose visibility on every other monitored port); `test_cisco_xr_emits_sampler_when_sampling_gt_1` (sampler-map is only emitted when sampling > 1, mirroring the XE pattern; when sampling fires, the rate flows into `random 1 out-of N` and the per-interface attachment picks up the sampler reference); `test_cisco_xr_verify_command`; `test_cisco_xr_config_capture_and_save` (locks in `["commit"]` and explicitly asserts XR must NOT emit `write memory` or `copy running-config startup-config` - regression guard against someone copy-pasting from cisco_ios / cisco_nxos); `test_cisco_xr_snmpv3_capability_surface` (locks in that XR gets the real pin command not the empty-string short-circuit, and asserts the XR-specific lowercase `show snmp engineid` show form); `test_cisco_xr_health_check_capability_surface` (XR-specific quoted `"Serial Number"` include filter + parser on a realistic XR show-version sample with surrounding noise); `test_cisco_xr_parse_serial_is_case_sensitive_vs_eos` (EOS-shaped lowercase-n line must NOT match the XR parser even though the value looks valid - the case-sensitivity boundary is the explicit guard against cross-vendor parser mixups; IOS / IOS-XE wording must also not match); `test_cisco_xr_parse_serial_rejects_unrelated_lines` (XR show-version lines like `System image file is` / `Configuration register is` must not match - the parser anchors on the leading phrase, not just on the colon); `test_cisco_xr_upgrade_has_discrete_prestage` (locks in True - flipping this to False would collapse the two phases and remove the approval gate from the XR upgrade flow); `test_cisco_xr_install_add_command_uses_source_keyword` (regression guard against dropping the `source` keyword and hanging every XR upgrade at a prompt); `test_cisco_xr_install_add_preserves_caller_path_format` (XR's filesystem is `harddisk:` or `disk0:` rather than IOS-XE's `flash:`, but the driver does not normalize the caller's prefix - if the caller picked `disk0:` for a reason the driver must not change it); `test_cisco_xr_activate_uses_synchronous_keyword` (locks in `["install activate synchronous"]` and explicitly asserts XE's `prompt-level` noun does not leak into XR - it's not a valid XR keyword and would parse-error); `test_cisco_xr_commit_command` (regression guard against returning an empty string here, which would short-circuit the commit step in the route and leave XR pending auto-rollback). 1 new test in `tests/test_upgrades_prestage.py`: `test_run_install_add_prestage_runs_for_cisco_xr` mirrors the existing IOS-XE happy-path test but asserts the XR-specific `install add source <path>` verb actually fires against an XR session (and that the XE wording `install add file` does NOT appear - a regression where the route fell back to XE syntax would silently break every XR upgrade). 173-test regression sweep pass (drivers + upgrades-prestage + snmpv3-playbook + shared-session + inventory_serial + lab_runtime + config_drift + config_backup_search + flow_collector).
  - [x] Phase 11 - Firewall monitoring-only drivers (Palo Alto PAN-OS + Fortinet FortiOS): new `netcontrol/drivers/paloalto_panos.py` and `netcontrol/drivers/fortinet_fortios.py` are the first *monitoring-only* drivers in the framework - firewalls are part of the Plexus inventory but the deployment does not push config, NetFlow, SNMPv3, or software upgrades to them through Plexus (those are owned by the firewall team's own tooling). What Plexus does need from firewalls is monitoring: SNMP polling for CPU / memory / uptime (already handled vendor-agnostically by `netcontrol/routes/metrics_engine.py`'s `VENDOR_OID_DEFAULTS` map, which already shipped `paloalto` and `fortinet` OID presets) and the inventory "fetch serial" flow on `netcontrol/routes/inventory.py` (the only Driver-method consumer in the monitoring path). So both drivers implement just two methods - `serial_number_show_command()` and `parse_serial_number()` - and intentionally leave every other capability at the base `DriverCapabilityError` so a future caller that accidentally points a switch route at a firewall fails loudly instead of silently shipping Cisco syntax over SSH. PAN-OS driver: `serial_number_show_command()` returns `show system info | match serial` - PAN-OS supports the `| match` pipe filter (Cisco's `| include` spelling would parse-error on the firewall), and `match serial` narrows the ~40-line `show system info` output to lines containing the word "serial". `parse_serial_number()` anchors on the exact `serial:` prefix (with colon) - the `| match serial` filter also returns neighbouring keys like `serial-number-status: ok` and `cloud-serial-id: 015351000123-abcd`, so a looser parser that anchored on the bare word "serial" would silently return `ok` as the device serial. FortiOS driver: `serial_number_show_command()` returns `get hardware status` (FortiOS canonical command for chassis identity, prints ~12 lines including model / serial / firmware). No pipe filter is appended because FortiOS does not implement `| include` (Cisco syntax) and `| grep` is not universally available across the FortiGate models Plexus monitors - the parser does the narrowing. `parse_serial_number()` anchors on `Serial number:` with case-sensitive `.startswith()` (capital `S`, lowercase `n`, with colon). The case-sensitivity is the cross-vendor regression guard: IOS-XR's label is `Serial Number:` (capital `N`) and Arista EOS's is `Serial number:` (lexically identical to FortiOS but coming from a switch); the FortiOS parser must reject the XR variant and the per-driver isolation is what catches a future refactor that switches to `.lower()`. Drivers register under Netmiko's `paloalto_panos` and `fortinet` device_type strings, which are what the OID resolver in `metrics_engine.py` already substring-matches against (`paloalto` and `fortinet` keys in `VENDOR_OID_DEFAULTS`), so SNMP polling continues to find the right OID set without inventory schema changes. No route changes needed - `routes/inventory.py:808-895` already handles the `GenericDriver` fallback with a clean HTTP 422 "no driver registered for device_type", and now resolves to the real driver for firewall hosts so fetch-serial Just Works. 14 new tests in `tests/test_drivers.py`: `test_registered_device_types_includes_cisco_set` updated to assert `paloalto_panos` and `fortinet` are in the registry; `test_registry_resolves_paloalto_panos` (asserts class + vendor=`paloalto`); `test_paloalto_panos_serial_command_uses_show_system_info` (regression guard against `| include` leaking in from a Cisco copy-paste); `test_paloalto_panos_parse_serial_extracts_value` (representative `show system info | match serial` output with neighbouring `serial-number-status` / `cloud-serial-id` keys); `test_paloalto_panos_parse_serial_anchors_on_exact_key` (locks in the strict `serial:` anchor - a loose parser would return `ok` from `serial-number-status: ok`); `test_paloalto_panos_parse_serial_returns_none_when_missing` (empty output and unrelated-keys-only output both yield None so the inventory route surfaces a clean 422); `test_paloalto_panos_unsupported_capabilities_raise` (every non-serial method - `build_netflow_config`, `netflow_verify_command`, `capture_running_config_command`, `save_config_commands`, all four SNMPv3 methods, all three upgrade methods - must raise `DriverCapabilityError`); `test_paloalto_panos_upgrade_has_discrete_prestage_default` (locks in inherited False so a defensive caller would correctly skip the prestage call and route through `upgrade_activate_commands` which then raises - the desired failure mode for firewall upgrades). Symmetric Fortinet set: `test_registry_resolves_fortinet_fortios`, `test_fortinet_fortios_serial_command_is_get_hardware_status` (guards against `| include` / `| grep` leaking in), `test_fortinet_fortios_parse_serial_extracts_value` (realistic 13-line `get hardware status` sample), `test_fortinet_fortios_parse_serial_is_case_sensitive_vs_xr` (XR's capital-N `Serial Number:` line must NOT match the FortiOS parser - the cross-vendor regression guard mirroring the Phase 10 XR-vs-EOS one), `test_fortinet_fortios_parse_serial_returns_none_when_missing`, `test_fortinet_fortios_unsupported_capabilities_raise`, `test_fortinet_fortios_upgrade_has_discrete_prestage_default`. Plus a higher-level cross-vendor test `test_firewall_drivers_do_not_collide_with_switch_parsers` that exercises all three labels (`serial:` / `Serial number:` / `Serial Number:`) against both firewall parsers and asserts each one only accepts its own vendor's form - the test fails fast if anyone refactors the parsers to share a helper that loosens the per-vendor anchoring. 97 driver tests pass plus 5 prestage tests = 102 in the driver-adjacent regression sweep. (Phase 11 introduces no upgrade-route changes, so no new `tests/test_upgrades_prestage.py` coverage was needed.)
  - [x] Phase 12 - Firewall SNMPv3 + vendor-specific templates: extends the two firewall drivers with the four-method SNMPv3 capability surface and makes the SNMPv3 playbook genuinely multi-vendor by letting one logical template (keyed by `name`) carry per-vendor command bodies. Rationale for SNMPv3-on-firewalls: SNMPv3 is the credential the metrics poller authenticates with, so it is part of *monitoring* (the one reason Plexus touches a firewall at all), not a firewall-team config concern - so unlike NetFlow/save/upgrade it is in scope. `PaloAltoPANOSDriver` and `FortinetFortiOSDriver` now implement `snmpv3_show_existing_command()` / `snmpv3_engine_id_show_command()` / `snmpv3_engine_id_pin_command()` / `snmpv3_verify_users_command()`; NetFlow/save/capture/upgrade verbs still raise `DriverCapabilityError` (the two `*_unsupported_capabilities_raise` tests were narrowed accordingly and now assert the SNMPv3 methods are *present*, with new `*_snmpv3_capability_surface` tests locking the exact strings). PAN-OS stores SNMP under the `deviceconfig system snmp-setting` config path (not Cisco `snmp-server` lines) and has no `| include` filter, so show/verify scope by the config xpath; FortiOS keeps SNMPv3 users in their own table so both the "before" snapshot and "after" verify are `get system snmp user` (`get` not `show` so defaults render). Both firewalls return empty strings from the engine-ID show+pin methods - the NX-OS/Junos contract: PAN-OS auto-derives the engine ID from the chassis serial and FortiOS deterministically derives it from the hardware serial (fixed Fortinet prefix + serial-as-hex), so neither regenerates the engine ID on SNMP config changes the way Cisco IOS does; the shared `pin_snmp_engine_id` helper short-circuits with its "engine ID is platform-managed; skipping pin" info event instead of running a Cisco-shaped command at the firewall. (The initial scoping note guessed FortiOS was operator-pinnable; a sourced check of the Fortinet engine-ID derivation corrected this before any code was written - FortiOS uses the empty-string short-circuit, same as PAN-OS.) Vendor-specific templates: migration 0040 adds `templates.device_type` and replaces the old column-level `UNIQUE(name)` with composite `UNIQUE(name, device_type)` (SQLite rebuilds the table since it can't drop a column-level UNIQUE in place and copies every existing row forward with `device_type=''`; Postgres drops the auto-named `templates_name_key` and adds the composite constraint). `device_type=''` is the generic body applied to any host; a non-empty Netmiko device_type string is a vendor-specific variant of the same name. New `db.resolve_template_for_device_type(template_id, device_type)` resolves, given the job's selected template: (1) the exact `(name, host.device_type)` row, else (2) the `(name, '')` generic sibling, else (3) the originally-selected row - so an operator picks one template and a mixed-vendor inventory group still gets the right SNMPv3 syntax per host. Resolution keys on `name`, not on which variant the operator clicked, so selecting the PAN-OS row for a job that also targets FortiGates still finds the FortiOS sibling. jobs.py builds a `template_by_device_type` map (only for the device_types actually present in the job's host set), resolves `{{secret.NAME}}` across *every* variant before any device is touched (a single missing secret fails the whole job rather than silently shipping an unresolved placeholder to a subset), and threads the map through `_run_job` → `execute_playbook` → a new `BasePlaybook.template_by_device_type` instance attribute (mirroring how `parameters` is plumbed - no `run()` signature change, so legacy playbooks are untouched and keep using the flat `template_commands`). New `BasePlaybook.commands_for_host(host, template_commands)` returns the per-host body (vendor variant → generic '' → flat fallback); the SNMPv3 playbook calls it per host and skips loudly (no SSH) when nothing resolves rather than push another vendor's syntax. The pre-launch validation path additionally validates secrets across all variants via new `db.get_template_variants(name)`. A shared `_template_lines()` helper replaces the three copy-pasted comment/blank-stripping comprehensions in jobs.py. UI: the React templates editor (`static/frontend/src/pages/Jobs/TemplateFormModal.tsx`) gains a Vendor `<select>` (Generic + every registered driver device_type), the template row shows a vendor badge and is vendor-searchable, and `api/jobs.ts` adds `device_type` to `ConfigTemplate` + a shared `TemplatePayload` for the create/update mutations. Tests: driver-surface tests updated/added in `tests/test_drivers.py`; 5 new playbook tests in `tests/test_snmpv3_playbook.py` (per-vendor body routed to the matching host, generic fallback for an un-variant'd vendor, loud skip when nothing resolves, firewall engine-ID pin short-circuit, PAN-OS driver-supplied show command actually runs); new `tests/test_template_resolution.py` (12 tests) covering the migrated uniqueness contract (same name + different device_type allowed, duplicate `(name, device_type)` still rejected) and all three resolution branches, plus an out-of-band check that migration 0040 upgrades a *populated* pre-0040 DB without data loss (old rows preserved as `device_type=''`, vendor variants then addable, true duplicates still rejected). Full driver-adjacent regression sweep: 202 passed (drivers + template-resolution + snmpv3-playbook + upgrades-prestage + shared-session + inventory_serial + lab_runtime + config_drift + config_backup_search + flow_collector); React `tsc --noEmit` clean on the changed files; ruff clean on every changed Python file (the one pre-existing `UP043` on `routes/runner.py:147` is in the unrelated abstract-`run()` signature and was left untouched as out of scope). The 11 failing tests in the full suite (geolocation / cloud_visibility / week4_security / week5_reliability) are the same pre-existing unrelated failures present before Phase 12 - no new failures introduced.
- [ ] Add secrets vault integrations (Vault/Azure Key Vault/AWS Secrets Manager) with rotation.
- [ ] Add multi-tenant boundaries (tenant isolation, quotas, delegated admin).
- [ ] Add ITSM integrations (ServiceNow/Jira) for change ticket linkage.
- [ ] Add outbound/inbound event integrations (Slack/Teams/PagerDuty/webhooks).
- [ ] Add scheduled report builder (operator + executive reports in PDF/CSV/email).
- [ ] Version and publish API contracts (OpenAPI, deprecation policy, compatibility tests).
- [ ] Create a plugin SDK for custom validators and integrations.
- [x] Add digital twin/lab mode for safe pre-production change testing.
  - [x] Phase A - config-plane simulator: lab environments + cloned-from-host devices, simulate proposed commands against snapshot, diff + risk score, persist run history, promote successful run to a Deployment record. Migration 0029. React UI at `/frontend/lab`. 6-test coverage (`tests/test_lab.py`).
  - [x] Phase B-1 - containerlab single-node runtime: per-twin Docker-backed virtual device (Arista cEOS, Nokia SR Linux, FRR, Linux, etc.), `/api/lab/runtime` availability probe, deploy/destroy/refresh endpoints, live-mode `simulate-live` that pushes commands via Netmiko and captures the real running-config back into the twin's snapshot. Append-only `lab_runtime_events` audit log. Migration 0030. Strict allowlist for node kinds and image regex; subprocess invoked with explicit argv (no shell). React UI gains a Runtime card with deploy form, status badge, refresh/destroy buttons, runtime event log, and a live-mode toggle on the simulate form. 14-test coverage (`tests/test_lab_runtime.py`).
  - [x] Phase B-1 hardening: compliance impact scoring on both Phase A and live simulate paths (when the lab device is cloned from a host with assigned profiles); startup reconciliation against `containerlab inspect` so stale "running" rows after a Plexus restart flip to "stopped"; idle TTL reaper background loop (`PLEXUS_LAB_RUNTIME_TTL_SECONDS`, default 24h, set to 0 to disable) with `PLEXUS_LAB_RUNTIME_TTL_INTERVAL_SECONDS` for check cadence; per-device topology workdir removed on successful destroy. 6 additional tests covering compliance, reconcile (active + skipped), TTL reap (active + disabled), and workdir cleanup.
  - [x] Phase B-2 - multi-device topology: new `lab_topologies` and `lab_topology_links` tables (migration 0031) plus a `lab_devices.topology_id` FK so a twin is either free-standing or a topology member (mutually exclusive at deploy time). New `netcontrol/routes/lab_topology.py` adds CRUD for topologies/members/links, a multi-node containerlab YAML generator (handles `mgmt_subnet`, `nodes`, `links`), and topology-level `deploy`/`destroy`/`refresh` endpoints that drive every member through one `containerlab deploy`. Endpoint names validated against an allowlisted regex; image/kind validation reuses Phase B-1 rules. React Lab page gains a "Topologies (multi-device)" card with create/list/delete, a per-topology editor for adding members from the existing devices list, link CRUD with both endpoint sides, and deploy/destroy/refresh buttons; deploy/destroy gated on status to prevent foot-guns. 10-test coverage (`tests/test_lab_topology.py`): migration, YAML gen with/without links, full CRUD, cross-environment rejection, endpoint metacharacter rejection, free-standing-runtime conflict, and a deploy → destroy round trip with mocked subprocess.
  - [x] Phase B-3a - drift-from-twin checks: new `lab_drift_runs` table (migration 0032) backs scheduled and on-demand comparisons of a twin's snapshot against its source host's most recent config snapshot. `netcontrol/routes/lab_drift.py` exposes `POST /api/lab/devices/{id}/drift/check`, `GET /api/lab/devices/{id}/drift/{runs,latest}`, and `GET /api/lab/drift/runs/{id}`; runs persist with status `in_sync` / `drifted` / `missing_source` / `error`. Background sweep `lab_drift_scheduler_loop` walks every twin with a `source_host_id` on a configurable cadence (`PLEXUS_LAB_DRIFT_INTERVAL_SECONDS`, default 1h, floor 60s; `PLEXUS_LAB_DRIFT_ENABLED=false` disables). React Lab page gains a Drift card on the device panel showing latest status, run-on-demand button, and history table. Reuses the existing `_compute_config_diff` so volatile-line normalization is identical to config-drift. 8-test coverage (`tests/test_lab_drift.py`).
  - [x] Phase B-2 follow-on - visual topology canvas: pure-SVG `TopologyCanvas` component (no vis-network / reactflow / d3 dep) renders nodes on a circular auto-layout with status-coloured fill, click-to-select, hover tooltips, and click-two-nodes-to-link with an inline endpoint-name prompt. List/Canvas view-mode toggle in the topology editor; both views read from the same query so edits sync. Full drag-to-position and force-directed layout intentionally deferred - circular placement is enough for the hub-and-spoke and small-mesh topologies that motivated B-2. Bundle cost ~5 kB gzipped vs ~150 kB+ for vis-network.
  - [ ] Phase B-3b - traffic generation: optional traffic-gen sidecar (iperf/scapy container) for exercising live topologies. Lower priority than drift-from-twin since the latter is the unique closed-loop value of having Plexus + the twin.
  - [ ] Phase B-3 - traffic generation and drift-from-twin checks: optional traffic-gen sidecar, scheduled comparison of real device config against the twin to flag unintended divergence.

---

## Hospital / Healthcare Network Readiness

Plexus manages the network infrastructure that carries PHI (Protected Health Information),
placing it under HIPAA's Security Rule. The items below harden Plexus for deployment in
hospital, clinic, and health-system environments where uptime is life-safety-critical,
auditors review every tool with credentials, and medical devices have unique network behavior.

### P0 - HIPAA Compliance & Security (Must-Have Before Deployment)

- Maintenance follow-up is tracked in the private security workspace.
- [ ] **Password policy enforcement** - add configurable minimum length, complexity requirements (upper/lower/digit/special), password history (prevent reuse of last N), and maximum age with forced rotation; enforce at registration, reset, and change endpoints. *Why: HIPAA §164.312(d) requires authentication controls. Joint Commission and CMS auditors check password policy configuration.*
- [ ] **Account lockout after failed attempts** - lock account after N consecutive failures (configurable, default 5); require admin unlock or time-based auto-unlock; log lockout events to audit trail. *Why: brute-force protection is expected by every healthcare security framework (HIPAA, HITRUST, NIST 800-66).*
- [ ] **User access review reporting** - add API/UI to generate reports showing all users, their roles, last login date, and feature access; flag dormant accounts (no login in N days). *Why: HIPAA requires periodic access reviews. IT directors need a one-click report for quarterly compliance cycles.*

### P1 - Operational Readiness (Required for Production Use)

- [x] **Per-device and per-group polling interval controls** - add configurable SNMP polling interval overrides at group and host level (e.g., biomedical devices at 5 min, core switches at 30 sec); enforce minimum floor to prevent accidental aggressive polling. *Why: medical devices (infusion pumps, MRI controllers, patient monitors) can crash, reboot, or drop clinical sessions if polled too aggressively. This is a patient-safety concern.*
- [ ] **Scheduled report delivery (email)** - add report scheduling (daily/weekly/monthly) with email delivery of PDF or CSV attachments; support distribution lists. *Why: hospital IT leadership and compliance officers need recurring reports without logging into the tool. Joint Commission auditors expect documented evidence delivered on schedule.*
- [ ] **ServiceNow / ITSM integration** - add API integration to create/update change requests in ServiceNow (or generic ITSM via REST); link Plexus deployments to change ticket numbers; enforce ticket-required policy before production changes. *Why: hospitals require formal Change Advisory Board (CAB) approval before any network change. Plexus deployments must link to an approved ticket for audit trail.*
- [ ] **Maintenance windows and change freeze enforcement** - add maintenance window definitions (recurring or one-time) per group; block or warn on job/deployment execution outside approved windows; integrate with change ticket approval status. *Why: hospital networks support life-safety systems. Unscheduled changes during peak clinical hours risk patient care. CAB processes require proof that changes occurred within approved windows.*
- [ ] **High availability documentation and Redis-backed job queue** - move background workers, job queue, and polling coordination from in-memory state to Redis (or PostgreSQL advisory locks); document active-passive and active-active HA deployment patterns with load balancer configuration. *Why: hospital networks are 24/7/365. An NMS outage creates blind spots during patient care. The CISO will ask "what happens when your monitoring server goes down?"*
- [ ] **Clinical VLAN segmentation visibility** - add VLAN/subnet tagging with clinical purpose labels (clinical, biomedical, guest, building management, IoT); display segment membership in topology and inventory views; allow compliance profiles scoped to specific segments. *Why: hospitals heavily segment networks per HIPAA and IEC 80001. Operators need to see "this is the biomedical VLAN" at a glance, not just "VLAN 42."*

### P2 - Scale, Depth, and Enterprise Hardening

- [ ] **Distributed polling agents** - add lightweight remote poller component that can be deployed at each hospital campus/building; pollers collect SNMP/flow/syslog locally and forward metrics to the central Plexus instance via authenticated API; central instance aggregates and presents unified view. *Why: hospital campuses span multiple buildings, sometimes across a city. A single central poller can't reach devices behind WAN links reliably, and bandwidth for SNMP across WAN is wasteful.* *Partly done 2026-11-30: remote pollers poll the SNMP and ping part of the monitoring poll of the groups and hosts assigned to them and send the results to central over an authenticated HTTPS API, stored and alerted on as central polls, with a poller offline alert (`docs/remote-pollers.md`). Still open: flow (NetFlow / sFlow / IPFIX), syslog and trap collection at the poller; SSH / CLI reads from the poller (VPN sessions, route tables, DHCP pools); hardware components, custom OIDs, wireless controllers and QoS for remotely polled hosts; synthetic probes and path tests from a poller; the topology / API vendor collectors at a poller; buffered results stored at their own poll time (central keeps only the newest per host).*
- [ ] **HashiCorp Vault / external secrets integration** - add pluggable credential backend supporting HashiCorp Vault (KV v2), Azure Key Vault, and AWS Secrets Manager; rotate credentials on schedule; remove local Fernet-encrypted storage as default for production deployments. *Why: auditors will scrutinize how network device credentials (enable secrets, SNMP community strings) are stored. An external vault with rotation and access logging is the expected answer in regulated environments.*
- [ ] **Service-level SLA dashboards** - add ability to define logical services (e.g., "Epic EHR network path," "PACS imaging backbone," "nurse call system") composed of multiple devices/interfaces; calculate and display service-level availability, latency, and packet loss; alert on service degradation, not just individual device failure. *Why: hospital leadership doesn't think in devices - they think in clinical services. "Is Epic reachable?" matters more than "is switch 3 in building B up?"* *Partly done 2026-11-30: services of hosts, interfaces and synthetic probes with required members and redundancy groups, a status evaluated on the server, persisted status periods, time-weighted uptime, probe latency and loss, a daily uptime series, an SLA per service and `service_down` / `service_degraded` / `sla_uptime` / `sla_latency` alerts (`docs/service-monitoring.md`). Still open: service alerts have no inventory host, so they are not on the Alerts tab (`monitoring_alerts.host_id` is NOT NULL) and send no recovery notification; latency and loss come from probe members only (not the poll's response times of host members); API-collected entities (Meraki, Cato, AWS, Azure links) cannot be members yet; no packet loss SLA target; the dashboard has no service panel.*
- [ ] **Biomedical device profiles and safe polling defaults** - add device classification tags (IT infrastructure, biomedical, IoT, building management); ship default profiles for common medical device vendors (GE Healthcare, Philips, Siemens Healthineers, Baxter) with conservative polling intervals and limited OID sets; warn when adding biomedical devices to aggressive polling groups. *Why: biomedical devices run safety-critical firmware. Aggressive SNMP walks can cause IV pump communication drops or imaging system reboots. This is a patient-safety issue, not just an IT concern.*
- [ ] **Compliance posture trending over time** - add historical compliance score tracking per profile, per group, and per host; display trend charts showing improvement or regression over weeks/months; support compliance SLA targets (e.g., "95% of devices compliant within 7 days of new rule"). *Why: auditors want to see trajectory, not just a point-in-time snapshot. "We're 87% compliant and improving" is a very different story than "we're 87% compliant and declining."*
- [ ] **NAC posture integration (Cisco ISE / Aruba ClearPass)** - add API integration to pull NAC posture status per endpoint; display compliant/non-compliant/unknown status alongside device inventory; alert on NAC policy violations. *Why: Network Access Control is heavily used in healthcare to protect clinical networks from rogue devices. Seeing NAC status alongside network status gives operators a complete security picture.*

### P3 - Enterprise Authentication and Long-Term Maturity

- [ ] **SAML / SSO integration** - OpenID Connect SSO is done (docs/sso-oidc.md: code flow with PKCE, group to role and access-group mapping); SAML remains. Add SAML 2.0 SP (Service Provider) support for single sign-on via hospital identity providers (Azure AD, Okta, PingFederate); support IdP-initiated and SP-initiated flows; map IdP groups to Plexus roles. *Why: hospitals standardize on SSO for all tools. If Plexus requires a separate login, adoption will be low and the security team will flag it as an exception that needs a waiver.*
- [ ] **Change history and approval audit reports** - add exportable reports showing every network change in a date range with who requested it, who approved it (ITSM ticket), what changed (diff), and outcome (success/rollback); support PDF export for compliance submissions. *Why: Joint Commission, CMS, and HIPAA auditors require documented proof that all infrastructure changes followed an approved process. This report is the primary artifact they review.*
- [ ] **Network uptime reports by clinical segment** - add segment-level availability reports (e.g., "Clinical VLAN uptime: 99.97% this quarter") with drill-down to device-level contributors; include MTTR and incident count per segment. *Why: hospital IT leadership reports network performance to clinical leadership quarterly. They need segment-level metrics, not raw device lists.*
- [ ] **Deployment and security hardening guide** - author comprehensive deployment documentation covering: recommended network placement (management VLAN, firewall rules), TLS certificate provisioning, database backup strategy, HA architecture diagrams, and security checklist for hospital CISO review. *Why: the hardest part of hospital adoption isn't the code - it's organizational trust. A CISO will ask "where does this sit on the network, who can reach it, and what happens if your engineer leaves?" The deployment guide must answer all of these.*
- [ ] **HIPAA compliance documentation package** - create formal documentation mapping Plexus capabilities to HIPAA Security Rule safeguards (§164.312 technical safeguards); include risk assessment template, data flow diagrams showing what Plexus stores/transmits, and BAA (Business Associate Agreement) template if offering as a service. *Why: compliance isn't just features - it's documented proof that features exist and are configured correctly. This package is what the compliance officer hands to the auditor.*

---

## Network Operations & Visibility Enhancements

### Now - Core Operations Gaps

- [ ] **Cross-device configuration diff** - add side-by-side config comparison between any two devices (or any two snapshots of the same device); highlight differences with context lines; support filtering by section (interfaces, routing, ACLs). *Why: validating that redundant pairs (HSRP, stacked switches, HA firewalls) have matching configs is a common task. Manual comparison is error-prone and tedious. A built-in cross-device diff eliminates the need for external diff tools.*
- [x] **BGP/OSPF/EIGRP route table monitoring** - collect and diff routing tables over time; store route history with timestamps; alert on unexpected route withdrawals, prefix hijacks, next-hop changes, or AS-path anomalies; display route table diffs in device detail page. *Why: most NMS tools monitor L2/L3 data plane but ignore the control plane. A silent BGP withdrawal can black-hole traffic for minutes before interface counters show anything wrong. Route-level visibility catches these fast.* *Done 2026-12: per-prefix history of every route capture (`route_changes`, migration 0169), watched prefixes per host / group with withdrawn and next-hop alerts, default route lost, mass withdrawal and thresholded churn, device page Routes tab with history and diff (`netcontrol/route_monitor.py`, `docs/monitoring.md#route-table-monitoring`). Open: AS-path anomaly / hijack detection (the captures carry no AS paths), a PAN-OS route parser, SNMP `inetCidrRouteTable`, IPv6 tables on the Cisco family, cloud / API source route tables.*
- [ ] **QoS policy monitoring and visualization** - per-class queue statistics for Cisco IOS / IOS XE (CISCO-CLASS-BASED-QOS-MIB: offered / drop rates, drop %, queue depth, policer conformance as labelled samples with rollups, a QoS tab on the device page, top dropping classes under Monitoring > Capacity, server-side `qos_class_drops` alerts with stricter priority-class thresholds; `docs/monitoring.md#qos-policy-monitoring`) is done. Still open: other vendors (Juniper `jnxCosQstatTable` with forwarding class names, NX-OS / IOS XR once their support of the cbQos tables is confirmed, Arista), control plane (CoPP) policies, DSCP marking validation, and per-class user alert rules. *Why: networks carrying voice, video, and clinical telemetry (telemedicine, nurse call, patient monitoring) depend on QoS working correctly. A misconfigured policy is invisible until call quality degrades or a monitor alarm is delayed.*
- [ ] **Failover and redundancy state validation** - HSRP/VRRP state (polled HA health), spanning tree root changes and topology change storms, and LACP port-channel membership (polled layer 2 health, `docs/monitoring.md#spanning-tree-and-lacp-port-channels`) are done. Still open: BGP primary/backup path preferences matching intended design; the poll checking the spanning tree root against an intended root per VLAN (the topology STP scan's root policies are read by the scan only); MSTP instances beyond the CIST and per-VLAN trees outside Cisco IOS / IOS XE. *Why: redundancy failures are silent - everything works until the primary fails and the backup isn't actually ready. Proactive validation catches misconfigured standby states before an outage reveals them.*
- [ ] **Topology view monitoring enrichment** - the topology canvas already discovers devices and links but the node-detail pane only shows basic identity + STP/utilization on connected edges. Surface the rest of the data Plexus already collects directly in the topology view so operators can investigate without leaving the map: full per-port interface inventory (admin/oper state, speed, duplex, ifAlias) from `interface_inventory`; the VLAN list from `vlan_definitions` with per-port access/trunk membership; MAC/ARP tables learned on each port from `mac_address_table` / ARP cache; the latest running-config snapshot + drift status from `config_snapshots` / `config_drift_events`; recent interface errors from the `interface_errors` endpoints; and audit findings scoped to the device from `audit_findings`. All consumed via existing APIs (`/api/interface-inventory/{host_id}`, `/api/mac-tracking/host/{host_id}`, `/api/config-backups`, `/api/interfaces/{host_id}/errors`, `/api/audit/runs/{id}/findings?host_id=…`) - this is wiring, not new collectors. *Why: the topology view is where operators triage incidents. Today they click a node, see "IP, status, connections," then have to navigate away to four other pages to actually diagnose anything. Putting interface state, VLANs, MAC learning, config, errors, and findings one click deep on the map turns the topology page into a real investigation surface and cuts MTTR.*
  - [x] Phase A - tabbed NodeDetails pane: `NodeDetails.tsx` converted to Overview / Interfaces / VLANs / MAC table / Config / Errors / Audit tabs backed by lazily-fetched react-query hooks in `api/host-details.ts`. All tabs key on hostId so reopening a node is instant.
  - [x] Phase B - per-edge enrichment: clicking a topology edge opens `EdgeDetails.tsx` which fetches both endpoints' `interface_inventory` rows (reusing the Phase-A `useHostInterfaceInventory` hook + cache) and renders admin/oper, speed, duplex, VLAN/trunk, last-change, description side by side. `MismatchSummary` flags cross-end speed/duplex/trunk-membership disagreements. Fuzzy port-name match (exact → case-insensitive → abbreviated) so vis-network `Gi1/0/1` resolves against stored `GigabitEthernet1/0/1`.
  - [x] Phase C - search-from-the-map: `TopologySearchPanel.tsx` exposed via "Find MAC/IP/VLAN" toolbar button. Auto-detects MAC vs IP vs VLAN, reuses `/api/mac-tracking/search` for MAC/IP and adds `/api/topology/search/hosts-by-vlan` (vlan_definitions + access_vlan + trunk_vlans CSV) for VLAN matches. Result selection dims non-matching nodes/edges, glows matches + their port-bearing edges, and fits the viewport. Shares `originalColorsRef` with Path Mode so the two modes are mutually exclusive.
  - [x] Phase D - status overlays: "Status Overlay" toolbar toggle on the topology view. Backed by a new aggregate endpoint `/api/topology/overlay/status` that returns, per host: open `config_drift_events` count, latest-run `audit_findings` worst severity + per-severity counts, and open `interface_error_events` count + worst severity. One round-trip for the whole graph (vs N per-host calls). Tinting picks the worst dimension into a single border color (critical=red, high=orange, medium/drift=amber, low/info=cyan) with matching shadow; edges to a tinted host inherit the worst-endpoint color when no STP/util overlay is overriding. Tooltips append the per-source counts. Auto-refresh every 60s while toggle is on.
  - [x] Phase E - monitoring state on the overlay: the same endpoint adds per host the reachability class (down root cause / unreachable behind, from the host down evaluation), open alerts split unacknowledged / acknowledged-held with worst severity, suppression and maintenance windows; per link an end oper down, a critical interface and open per-interface alerts; the integration devices down or degraded. Canvas marks (cross, `?`, `!`, pause bars, count pill with severity glyph), dotted red down links, wider critical links, a legend entry each, and the badge / details pane link to Monitoring > Alerts `?host=<id>`. See `docs/meraki-topology.md#status-overlay`.
- [x] **Network audit report engine** - pluggable rule engine that grades the live inventory against a set of policy checks (config drift, port hygiene, VLAN consistency, security posture) and publishes results as a per-run report with CIS-Controls mapping. Migration 0042 ships the full schema (`interface_inventory`, `vlan_definitions`, `audit_runs`, `audit_findings`, `audit_rule_overrides`, `config_templates`). Manual "Run audit now" + grouped findings UI at `/audit`. Four rule packs shipped: `ConfigDriftRule`, `PortHygieneRule`, `VlanConsistencyRule`, `SecurityPostureRule`. *Why: brings the "is the network configured the way we said it should be" question into Plexus as a first-class report instead of one-off scripts. Built so additional rule packs slot in by adding a class to `_RULE_REGISTRY`.*
  - [x] Phase 1 - engine + config-drift rule pack + minimal `/audit` UI.
  - [x] Phase 2 - `collect_interface_inventory` folded into topology discovery loop; `PortHygieneRule` + `VlanConsistencyRule`.
  - [x] Phase 3 - `SecurityPostureRule` (six sub-checks: SNMPv2, default community, telnet, http, weak password, no AAA).
  - [x] Phase 4 - grouped/filterable findings UI (category sections + severity chips).
  - [x] Phase 5 - **scheduled runs** - the Phase-1 commit message claimed `audit_runs.schedule_id` already existed but it actually didn't, so migration 0043 lands both the column and a new `audit_schedules` table (`id`, `name`, `schedule`, `enabled`, `last_run_at`, `created_by`, `created_at`, `updated_at`) with a `(enabled, last_run_at)` index. Cadence strings reuse `reporting._parse_schedule_interval_seconds` exactly (`@hourly`/`@daily`/`@weekly`/`@monthly` or `N[s|m|h|d|w]`) - if the grammar drifts in one place a future ruff/tsc run will notice but the audit-side validator imports the parser directly so they can't diverge in practice. The existing `_audit_run_loop` is extended with a `_enqueue_due_scheduled_runs()` sweep that runs *before* the queue-claim each tick: it walks `audit_schedules`, filters with `_is_schedule_due` (enabled + parseable cadence + interval elapsed since `last_run_at`, or never-ran), advances `last_run_at` *before* enqueueing the run so a backed-up queue or slow execution can't double-fire the same schedule the next tick, and inserts an `audit_runs` row with `status='queued'`, `trigger='scheduled'`, `schedule_id=<id>`. The existing `_claim_queued_run` picks the row up unchanged - one execution path serves both manual and scheduled triggers. `_create_run` and `run_audit` grew an optional `schedule_id` parameter so the sync `POST /api/audit/runs` path can also stamp scheduled-trigger linkage if a future caller wants it. The schedule-sweep exception path is its own try/except inside the loop so a broken schedule row (e.g., malformed cadence after a manual DB edit) doesn't tank the queue-claim that runs the next line down. New endpoints: `GET /api/audit/schedules`, `GET /api/audit/schedules/{id}`, `POST /api/audit/schedules` (validates name length + cadence parseability), `PUT /api/audit/schedules/{id}` (validates the effective post-merge state, not just the deltas, so a partial PUT can't end up with a half-valid row), `DELETE /api/audit/schedules/{id}`, and `POST /api/audit/schedules/{id}/run-now` (inserts a queued row stamped with the schedule's id immediately, no cadence wait). `list_audit_runs` now also returns `schedule_id` so the runs grid can label scheduled rows. Frontend Audit page gains a Schedules card above Recent Runs: list with name / cadence / enabled badge / last-run / row actions (Run now / Pause-Resume / Edit / Delete), and an inline editor modal with name input, cadence-preset chips (Hourly / 6h / Daily / Weekly) plus a free-form cadence input for arbitrary `N[s|m|h|d|w]` values and an Enabled checkbox; the cadence input shows a hint line that doubles as a contract spec for the backend grammar. Pause/Resume is a single-field PUT so toggling a schedule off doesn't require typing the cadence again. 16-test coverage in `tests/test_audit_schedules.py` covering migration shape (audit_schedules columns + audit_runs.schedule_id), CRUD round-trip including partial-update semantics, all six `_is_schedule_due` branches (never-ran / interval-elapsed / interval-recent / disabled / unparseable / empty), the sweep happy path (one queued row with correct trigger + schedule_id, last_run_at advances, second immediate sweep is a no-op), the sweep disabled-skip path, end-to-end queue handoff (sweep → `_claim_queued_run` returns the right id and preserves schedule linkage on status flip), the explicit run-now path also stamps schedule_id, and the payload validator covering empty-name reject / unparseable-cadence reject / empty-cadence allow (paused / draft mode). Full sweep clean: 16 schedule tests + 9 audit-chain + 18 reporting (network-docs + IPAM) = 43 passed in 3.3s; ruff clean on the touched files; React `tsc --noEmit` clean.
  - [ ] Phase 6 - **finding overrides** - `audit_rule_overrides` table exists but nothing reads/writes it. Add per-host mute / accept-risk / expiry, and have the engine filter overridden findings out of the report (still log them as suppressed so the count is auditable). Without this, a single chronic false positive pollutes every scheduled run forever.
  - [ ] Phase 7 - **PDF/CSV export** - per-run export so findings can be handed to auditors as a compliance artifact. PDF should group by category + severity (matching the UI). Reuse the existing report-rendering machinery.
  - [ ] Phase 8 - **per-host drill-down** - new `/audit/host/:id` route showing every finding for one device across runs, with a sparkline of severity counts over time. Pure frontend on top of `findings?host_id=…`.
  - [ ] Phase 9 - **trending charts** - "findings count by severity over the last 30 days" panel on the `/audit` page, sourced from the existing `audit_runs` rows. Pairs with Phase 5 so scheduled runs actually produce a meaningful series.
  - [ ] Phase 10 - **`config_templates` Jinja2 golden config** - the table is reserved for v2; build it out so `ConfigDriftRule` can compare a device against a templated baseline-by-role instead of one frozen capture per host. Lets the rule meaningfully grade a fleet that doesn't have hand-captured baselines yet.

### SNMP Trap & Syslog Coverage Gaps (2026-11-23 review)

Found by comparing the built-in syslog rules (`netcontrol/syslog_rules.py`: link flap, OSPF, BGP, power supply, fan, module, login failures), the built-in trap rules (`netcontrol/trap_rules.py`: link down, module, power supply, fan, temperature, BGP, OSPF, HA switchover, device restart, SNMP authentication failures) and the SNMP poll against what devices report. Per-vendor detail is in the Known gaps sections of `docs/syslog-rules.md` and `docs/snmp-traps.md` and in `docs/vendor-monitoring-coverage.md`; update those in the same change as each item. Listed in the recommended order.

- [x] **Custom trap rules** - let an operator write a trap rule the way a custom syslog rule is written: match on trap OID or name and on varbind values, with a severity, an instance key and an optional clearing trap. Today trap rules are built in only (enable and severity overrides), so a trap the registry does not name is stored under its OID and can never raise an alert. *Why: closes the long tail of vendor and platform traps without per-vendor code, and gives traps the escape hatch the syslog side already has.* *Done 2026-11-23: custom trap rules (`docs/snmp-traps.md`, migration 0138). Left: a create-a-rule shortcut from Monitoring > Events, and custom trap metrics in the Suppressions metric list.*
- [x] **Run `clogMessageGenerated` through the syslog rules** - a CISCO-SYSLOG-MIB trap carries the facility, severity, mnemonic and text of a syslog message; it is stored but not matched. Build the syslog line from the varbinds and pass it to the syslog rule engine (built-in and custom rules), without raising a second alert when the device also sends the same message as syslog. *Why: a Cisco device configured for traps only gets every syslog rule for free.* *Done 2026-11-23: the line goes through the syslog rules and triggers, under the syslog dedup key.*
- [x] **Syslog rules the trap side already has** - add built-in syslog rules for temperature (over-temperature and sensor alarms), HA / redundancy switchover (supervisor, stack master, firewall pair) and device restart. A restart message is a re-poll trigger only today, so a syslog-only device that reboots faster than the ICMP down threshold raises nothing. *Why: the same event should alert whether the device reports it by trap or by syslog.* *Done 2026-11-23: `syslog_temperature`, `syslog_ha_switchover`, `syslog_device_restart`, with the severity, auto-resolve and re-poll of the trap rules of the same keys (`docs/syslog-rules.md`).*
- [x] **Firewall failover and HA events** - Cisco ASA failover has no trap in the MIBs retrieved and no syslog rule, so a failover alerts nowhere; Cisco FTD syslog has no built-in rule or trigger at all. Add ASA / FTD failover syslog rules, and confirm the Fortinet and PAN-OS HA syslog forms next to their existing HA trap rules. *Why: a firewall pair failing over is one of the events an operator most needs to hear about at once.* *Done 2026-11-23: ASA / FTD failover (104xxx, 103xxx, 105xxx) and environment (735xxx) messages, `%FTD-` in the interface, login, configuration and restart forms, FortiOS and PAN-OS HA forms. Left: see the follow-up item below.*
- [x] **Polled HA and redundancy state** - no HA state is read over SNMP: ASA failover (CISCO-FIREWALL-MIB hardware status), FortiGate HA, PAN-OS HA, StackWise stack port and member state, HSRP and VRRP. Poll them and raise a server-side alert on an unexpected state, as the state-based backstop of the trap and syslog rules. Covers the polling half of **Failover and redundancy state validation** above. *Why: a trap or syslog message can be lost; the polled state is what finds a pair that has been degraded for days.* *Done 2026-11-23: `ha_peer_down`, `ha_link_down`, `fhrp_group_down`, `ha_role_change` (`docs/monitoring.md#ha-and-redundancy-state`). Left: see the follow-up item below.*
- [x] **Layer 2 event rule pack** - no syslog or trap rule covers spanning tree (root change, topology change, BPDU guard; BRIDGE-MIB `newRoot` / `topologyChange` are named but raise nothing), err-disabled ports, port security violations, storm control, UDLD, MAC address flapping or duplex mismatch. Add rules for the vendors with a documented message form, as threshold rules where the event is noisy (topology change, MAC flap). *Why: these are the first signs of a loop or a bad cable, and they do not show up as an interface down.* *Done 2026-11-23 for Cisco IOS / IOS XE (syslog) and BRIDGE-MIB, Cisco and Netgear traps (`docs/syslog-rules.md` "Event rule packs"). Left: see the follow-up item below.*
- [x] **Routing and tunnel neighbors beyond BGP and OSPF** - no rule and no poll for HSRP state changes, EIGRP and IS-IS neighbors, IPsec / VPN tunnels on Cisco devices (syslog, CISCO-IPSEC-FLOW-MONITOR-MIB) or IP SLA probe results (CISCO-RTTMON-MIB). BGP peers inside a VRF are not polled where only an SNMP context shows them. PAN-OS Advanced Routing Engine events are missing in both syslog and traps (the references list none). *Why: these carry traffic the same way BGP and OSPF do and fail just as silently.* *Done 2026-11-23: HSRP, EIGRP, IS-IS, IPsec and IP SLA event rules (Cisco; FortiGate VPN traps), and polled EIGRP, IS-IS, IP SLA and VRF BGP peers (`cbgpPeer3Table`). Left: see the follow-up item below.*
- [x] **Device health event rules** - no syslog or trap rule for PoE faults, optic light-level threshold crossings, AAA server unreachable (RADIUS / TACACS+ dead), NTP sync lost, license or certificate expiry warnings, crashes, tracebacks or memory allocation failures. *Why: each is a message the device already sends that predicts an outage or an access failure.* *Done 2026-11-23 for Cisco IOS / IOS XE: PoE, optic levels, RADIUS dead, NTP, license and certificate expiry, crashes and memory allocation failures. Left: see the follow-up item below.*
- [x] **Polled optics and PoE** - transceiver light levels (ENTITY-SENSOR-MIB / CISCO-ENTITY-SENSOR-MIB by sensor type, and the vendor equivalents) and the PoE power budget and per-port state (POWER-ETHERNET-MIB) are not polled. The sensor traps that name no sensor type (CISCO-ENTITY-SENSOR-MIB `entSensorThreshold*`, ARISTA-ENTITY-SENSOR-MIB `aristaEntSensorAlarm`, HP-ICF-CHASSIS `hpicfSensorTrap`) could be classified by reading the sensor's type from the device when the trap arrives. *Why: a degrading optic shows in its light level long before the link drops.* *Done 2026-11-23: `optic_level_alarm`, `poe_port_fault`, `poe_supply_down`, `poe_budget_high` (`docs/monitoring.md`). Left: see the follow-up item below.*
- [x] **Reboot detection from the poll** - `sysUpTime` is polled and a counter reset is handled, but no alert is raised when the uptime shows the device restarted between two polls. *Why: catches a reboot from a device that sends neither a trap nor a syslog message for it.* *Done 2026-11-23: `device_restarted` (`docs/monitoring.md#device-restarts`).*
- [x] **Vendor rule holes** - module down has no syslog form for Cisco IOS XR, Arista EOS, HPE Aruba AOS-CX and AOS-Switch, Fortinet FortiOS, Palo Alto PAN-OS or the Catalyst 4500; IOS XR has no power supply, fan or reload form; Arista has no reload form; ISR G2 power supply messages are not built in; Netgear and APC have no built-in syslog rule; HPE Aruba AOS-CX power supply, fan, temperature and module traps are stored without a rule (free-text states); Fortinet `fnTrapPowerSupply` is named only; NETGEAR-SMART-SWITCHING-MIB and an Aruba Instant On MIB are not in the trap registry. Each needs the vendor reference that could not be retrieved, or a sample from a live device. *Why: vendor parity (`AGENTS.md`); these are the cells marked Partial or No in the coverage matrix.* *Done 2026-11-23 for the forms a vendor reference could be retrieved for: module, power supply, fan, temperature and restart forms for IOS XR, Catalyst 4500, Arista EOS, FortiOS, AOS-CX and AOS-Switch. Left: see the follow-up item below.*
- [x] **SNMPv3 informs** - stored with their size only and never answered, because Plexus is not an SNMPv3 authoritative engine. Needs an engine ID and an engine boots counter kept across restarts, then authenticate, decode and acknowledge an inform as a v2c inform is. *Why: a device configured for acknowledged SNMPv3 notifications retries and then gives up.* *Done 2026-11-23: local engine ID and boots kept across restarts (migration 0139), informs authenticated, decoded and answered (`docs/snmp-traps.md`). Left: see the follow-up item below.*
- [x] **Receiver state kept across restarts** - the SNMPv3 replay record and the trap threshold counters (SNMP authentication failures) live in memory, so after a restart the first message from each engine is accepted without a reference and the counters start empty. Persist them, or rebuild them from stored events as the syslog threshold counters are. *Why: a restart should not open a replay window or drop a count in progress.* *Done 2026-11-23: the SNMPv3 replay record is persisted (migration 0139) and the trap threshold counters are rebuilt from stored v1 / v2c traps at startup. SNMPv3 traps are not replayed (their keys are not stored).*
- [x] **SNMP over IPv6** - the poller builds IPv4 UDP transports only; check the trap listener as well and add IPv6 transports for both. *Why: a host managed on an IPv6 address cannot be polled.* *Done 2026-11-23: the poller and the trap listener take IPv6. Left: see the follow-up item below.*
- [ ] **Follow-ups from the first pass (2026-11-23)** - polled HA: Arista MLAG (no public MIB found), Juniper SRX chassis cluster and Virtual Chassis member state, AOS-CX VSFv2, AOS-Switch and Netgear stacking, PAN-OS HA1 / HA2 links, FortiGate heartbeat links, Cisco RF local unit state; the HA memory is per server process, so a peer already down when Plexus starts raises nothing until it is seen up once. SNMPv3 informs: a retransmitted inform is acted on again (no request-id dedupe), the Settings tab does not show the engine ID or the new counters, and interoperability was tested against a pysnmp sender only. IPv6: the syslog listeners stay IPv4, there is no switch to turn IPv6 trap listening off, and inventory paths still assume IPv4 (host lookup by exact address string, interface addresses from `ipAddrTable`, CDP neighbor addresses, placeholder hostnames). *Why: each is a gap the first pass recorded instead of closing.*
- [ ] **Follow-ups from the second pass (2026-11-23)** - event rules: the layer 2, neighbor and device health packs are Cisco IOS / IOS XE only (NX-OS layer 2 and health messages, IOS XR, Junos, Arista, HPE Aruba, FortiOS and PAN-OS forms were not retrieved); no TACACS+ dead, traceback or NTP peer-unreachable rule; PAN-OS Advanced Routing Engine events; no trap rule for optics, AAA, NTP, license, certificate or crashes; the PAN-OS HA `state-change` event id is inferred from a truncated knowledge base example. Vendor holes still open: ISR G2 power supply, the Catalyst 9000 stack new-active message, IOS XR 64-bit message sets, PAN-OS temperature, slot and restart event ids, AOS-CX / AOS-Switch recovery texts, ASA cluster (747xxx) messages, Netgear and APC syslog formats. Polled: IPsec tunnels on Cisco IOS, IOS XE, ASA and FTD done 2026-11-30 (seen-up memory plus the configured peers of the stored backup, `netcontrol/ipsec_health.py`; left: NX-OS / IOS XR have no crypto MIB, and an on-demand tunnel that fails with no traffic reads idle), optics on FortiOS, AOS-CX and Netgear, Juniper multi-lane optics, voltage / current / bias sensors, OSPFv3, Cisco VRF BGP peers on software without `cbgpPeer3Table`; Arista and PAN-OS optics are told by sensor name, and a Cisco optic's port needs `entAliasMappingIdentifier`. `ha_health.HaRules` and `routing_health.NeighborMemory` hold similar seen / gone / two-poll memory and could be one class. *Why: each is a gap the second pass recorded instead of closing; the per-vendor detail is under Known gaps in `docs/syslog-rules.md`, `docs/snmp-traps.md` and `docs/vendor-monitoring-coverage.md`.*
- [ ] **Validate against live devices** - every trap form and the Fortinet, PAN-OS, HPE Aruba, Arista and classic Catalyst syslog forms were written from MIBs and vendor references and tested with invented samples only. Compare them with Monitoring > Events and **Received messages** on a real network and correct the forms that do not match (samples added to the tests must be anonymized). *Why: a rule that has never seen a real message is unproven.*

### Next - Expanded Visibility

- [ ] **Device lifecycle tracking (EoL/EoS/warranty)** - track end-of-life, end-of-sale, end-of-support, and warranty expiry dates per device model and software version; import lifecycle data from vendor APIs (Cisco EoX API, Juniper EOL notices) or CSV; alert N days before milestones; generate lifecycle risk reports showing devices past or approaching end-of-support. *Why: running unsupported hardware or software is a compliance violation in regulated environments and a security risk everywhere. Proactive lifecycle tracking turns a reactive "we found out during an outage" into a planned refresh cycle.*
- [x] **TLS/SSL certificate expiry monitoring** - discover and track certificates on network device management interfaces (HTTPS, VPN PKI, RADIUS server certs); alert N days before expiry; display certificate chain details, issuer, and key strength; support manual certificate inventory entries for non-SNMP-discoverable certs. *Why: expired certificates cause VPN outages, management access failures, and 802.1X authentication breakdowns. Certificate expiry is one of the most common preventable outage causes in enterprise networks.* *Done 2026-11-30: scheduled TLS handshake to every inventory host's management address on configurable ports, chain, issuer, key and signature, trust, self-signed and name match, change history, expiry / weak / changed alerts, manual entries, the OPNsense certificates in the same list (`docs/certificate-monitoring.md`).*
- [ ] **VPN PKI and RADIUS server certificates** - read the certificates no TLS handshake to the management address reaches: IKE (VPN PKI) certificates and trustpoints (for example over SSH or SNMP on Cisco), RADIUS / 802.1X EAP server certificates, cloud certificate stores (AWS Certificate Manager, Azure Key Vault) and FMC / FDM internal certificates. They are manual entries in the certificate inventory today. *Why: the TODO above asked for them and the handshake check cannot see them.*
- [ ] **Power and environmental monitoring** - poll UPS status (battery charge, load, time remaining), PDU per-outlet power draw, and environmental sensors (temperature, humidity) via SNMP (RFC 3433 Entity Sensor MIB, APC PowerNet MIB, Liebert/Vertiv MIBs); alert on battery low, over-temperature, or humidity threshold violations; display environmental data in device detail and facility overview dashboards. *Why: network outages caused by power failures, overheating IDFs, or humidity damage are preventable with proactive environmental monitoring. Especially critical in data centers and remote sites without on-site staff.*
- [ ] **Wireless: rogue APs, interference and AP map** - AP state, clients and channel utilization of Cisco WLC / Catalyst 9800 and ArubaOS controllers (SNMP) and Meraki MR (API) are monitored with AP down, busy channel and crowded AP alerts (Monitoring > Devices > Wireless, `docs/monitoring.md#wireless-access-points`). Still open: rogue AP detection and alerts, interference levels (Meraki non-Wi-Fi utilization is read, not alerted), an AP map overlay on the topology, Aruba Instant / Central, and a check against a live 9800. *Why: campus and hospital networks run heavy wireless. Wireless problems are the #1 helpdesk complaint category. Having wired and wireless visibility in one tool eliminates swivel-chair monitoring between platforms.*
- [ ] **DNS/DHCP scope monitoring** - remaining: DHCP lease churn (leases handed out per hour, a spike as a signal); ISC DHCP, Windows DHCP and Infoblox servers that are neither inventory hosts nor added under IPAM > DHCP; Cato site pool usage (the API has no lease counter); Fortinet, Juniper and Meraki switch DHCP servers; NX-OS / ASA `show dhcpd`. *Done 2026-11-30: DHCP pool utilization of Cisco IOS / IOS XE hosts (CLI in the poll), Meraki appliances, OPNsense ranges and IPAM DHCP servers, with history, exhaustion alerts (thresholds, free floor, hysteresis) and Monitoring > Capacity / device page views (`docs/monitoring.md#dhcp-pool-utilization`). DNS resolution latency and failures are the DNS synthetic probes (`docs/service-monitoring.md`).* *Why: DHCP exhaustion causes mysterious "can't connect" tickets. DNS failures cascade into application outages. Both are critical infrastructure that most NMS tools ignore.*
- [ ] **Network path testing (traceroute/MTR as a service)** - run scheduled or on-demand traceroute/MTR between monitored endpoints; store hop-by-hop results over time; alert on path changes, new asymmetric routing, or latency increases at specific hops; display path overlay on topology map. *Why: "the network is slow" is the hardest complaint to troubleshoot. Stored traceroute history shows exactly when and where a path changed, turning a 2-hour investigation into a 2-minute lookup.* *Partly done 2026-11-30: path tests (`docs/path-tests.md`) run a scheduled or on-demand `icmp` / `udp` traceroute from the Plexus server, store every run with its hops (named after the inventory host that owns each address), confirm a path change over two runs and alert on an unreachable destination, a path change and the destination round trip time. Still open: runs only from the central server (no device-sourced traceroute, no path between two monitored endpoints); no asymmetric routing detection; no per-hop latency or loss alert; no path overlay on the topology map; no MTR-style continuous runs; no reverse DNS names for hops; Linux only (unprivileged ICMP datagram and UDP sockets; an `icmp` test needs the Plexus group inside `net.ipv4.ping_group_range`); the IPv6 engine path was not checked on a real network.*
- [ ] **Synthetic monitoring probes** - schedule HTTP, ICMP, DNS, and TCP port checks from Plexus to critical endpoints (EHR portals, imaging servers, cloud services, VPN concentrators); measure reachability, latency, and certificate expiry from the network's perspective; integrate results into SLA dashboards. *Why: SNMP tells you the switch is up. Synthetic probes tell you the service behind the switch is actually reachable and responding. The distinction matters when troubleshooting application complaints.* *Partly done 2026-11-30: scheduled HTTP, TCP (with TLS), DNS and ICMP probes from the Plexus server, guarded by the outbound address check, with stored checks, daily rollups, certificate expiry, `probe_down` / `probe_latency` / `probe_cert_expiry` alerts and services that use them (`docs/service-monitoring.md`). Still open: probes run from the central server only (no remote pollers); no HTTP authentication headers, custom headers or POST bodies; no DNSSEC or answer comparison beyond "contains"; the TLS certificate of a TCP or https target is read but its chain and name are only checked when `verify_tls` is on; no jitter.*

### Later - Advanced Analytics

- [ ] **Network path failure simulation (what-if analysis)** - model the impact of link, device, or circuit failures using discovered topology and routing data; answer "what happens if this link goes down?" by computing alternate paths and identifying single points of failure; display affected services and expected failover paths; support batch simulation for resilience audits. *Why: resilience testing today means pulling cables in maintenance windows. Simulation using live topology data lets operators validate redundancy designs without risking production traffic.*
- [ ] **Alert lifecycle follow-ups (2026-11-30)** - (narrowed 2026-12-12 by MC-16: baseline deviation and integration-entity SLA alerts resolve, one resolve statement, one `_counter_delta`.) Left: `/api/metrics/names` and the metric pickers of graph templates and dashboards do not list `custom_<metric_name>` metrics; the alert rule `consecutive` count and the custom OID counter readings are per server process; the health checks' empty-table memory is not saved, so a check that merges an empty table with another raises and resolves nothing for three polls after a restart; an SLA alert of an integration entity with no inventory device goes straight to the notification channels (`deliver_alert` without a subject), so it is not listed and its recovery sends nothing. *Why: the same rule for every alert source, and one copy of each helper.*
- [ ] **Interface alert follow-ups (2026-11-30)** - per-interface rules and critical interfaces cover SNMP-polled inventory hosts only: the API-collected entities (Meraki ports and uplinks, Cato links, AWS / Azure network interfaces) have no per-interface rule metrics; an interface critical only through its neighbor link raises nothing when it leaves the interface table (the neighbor table may spell a port the table does not have); critical interface and interface alerts are not tied to a down neighbor host (`host_down` root cause); the per-interface streaks are kept in memory, so `consecutive` starts again after a restart; a new CDP / LLDP link is seen by the automatic mode only when the 5-minute cache expires; no per-interface baseline or percentile metric (only the rate of the last poll interval).
- [ ] **User-defined alert correlation rules** - allow operators to define correlation rules (e.g., "if interface X goes down AND BGP peer Y drops within 5 minutes, create single incident instead of two alerts"); support suppression (child alerts suppressed when parent device is down) and deduplication windows. *Why: alert fatigue kills operational effectiveness. A single link failure can generate 50+ alerts across dependent devices. Correlation reduces noise so operators focus on root cause, not symptoms.* *Partly done 2026-11-30: a down host is one `host_down` alert on the root cause and quiet `host_unreachable` rows for the hosts behind it, from the stored CDP / LLDP / MAC-table links (`docs/monitoring.md#host-down-and-unreachable-hosts`). Done 2026-11-30 too: manual "depends on" parents of a host and of a group; root cause for API-collected entities over each vendor's hierarchy and the inventory host matched to an entity; the neighbors' routing / interface alerts tied to a dead device's host down alert in the alert correlation (`docs/monitoring.md#down-root-cause-of-collected-entities`). Still open: user-defined correlation rules; a host whose poll raises or times out keeps its last availability state; the vendor relations the snapshots do not hold (Known gap 12 of `docs/vendor-monitoring-coverage.md`).*

---

## Monitoring Clarity & Drill-down (2026-12-11)

Goal: every place the monitoring feature lists a device, or another monitored
thing, says why it is listed and opens its detail in one click, with fewer
tabs, at the level of SolarWinds node details, Catalyst Center Device 360 and
NetBrain. The director works it as one mission per item, in list order. A
mission reads the rules and target layout below, its own item and the guide
`agent-index/frontend/monitoring-ux.md` (MC-01 writes it); it greps
`agent-index/generated/` for anything else and does not read the other items.

How every item ends: the covering tests pass as CI runs them
(run-tests-locally skill), `python tools/verify.py --strict <changed paths>`
passes, the guide's surface map rows it touched are true, and the item is
ticked with `*Done <date>: what changed; files: ...*`. A fact the next item
needs (a component name, an endpoint shape, a decision) goes in the guide, not
only in the Done note. Work left over goes into **MC-22**, never dropped.

### Survey (2026-12-11, static; MC-01 confirms it in the running app)

Paths are relative to `netcontrol/static/frontend/src/`.

- No shared device link: `/devices/${id}` is written by hand in
  `pages/Monitoring/AlertDetail.tsx`, `DevicesTab.tsx`, `PathHopsTable.tsx`,
  `QosTopDropsPanel.tsx`, `pages/Dashboard/AvailabilityPanel.tsx`,
  `DevicesPanel.tsx`, `TopDevicesPanel.tsx` and
  `components/AlertCorrelationLists.tsx`.
- A device is named with no link to its page in `pages/Monitoring/`
  `AvailabilityTab.tsx`, `CapacityTab.tsx`, `EventsTab.tsx`,
  `PathTestsTab.tsx`, `ProbesTab.tsx`, `RouteSnapshotsModal.tsx`,
  `RulesTab.tsx`, `SlaTab.tsx`, `SlaTargetsTab.tsx`, `SuppressionsTab.tsx`
  and in `pages/Dashboard/` `BackupStatusPanel.tsx`,
  `BandwidthTrendPanel.tsx`, `DashboardViewer.tsx`, `Panel.tsx`. The alert
  rows of `pages/Monitoring/AlertsTab.tsx` and
  `pages/Dashboard/AlertsSection.tsx` open the alert, not the device.
- Details open as six unlike modals held in component state, so none can be
  linked to: `AccessPointHistoryModal`, `CertificateDetailModal`,
  `ProbeResultsModal`, `PathTestDetailModal`, `ServiceDetailModal`,
  `TopologyEntityMetricsModal`.
- The device page (`pages/DeviceDetail/DeviceDetail.tsx`) has twelve tabs, the
  tab is not in the URL, open alerts load only on its Alerts tab, and nothing
  above the tabs says why the device is flagged.
- Monitoring has 7 tabs and 21 sub-tabs (`Monitoring.tsx` `TABS`,
  `monitoringTabs.ts`, `configureTabs.ts`, `serviceMonitoring.ts`), and
  Availability adds a third row (`AVAILABILITY_TABLE_VIEWS` in `helpers.ts`).
- An alert with no inventory host (a probe, a path test, a vendor feed) is not
  in the Alerts list: `monitoring_alerts.host_id` is NOT NULL (see **Network
  path testing** and **Synthetic monitoring probes** above).
- The numbers of the Devices summary strip (IF Down, VPN Down, Open Alerts)
  open nothing.

### Rules

1. **One click to the device.** Wherever an inventory device is named (a row,
   a tile, a list item, a legend, a modal) its name links to its device page,
   through the one shared component.
2. **Say why.** A row that is listed because something is wrong carries one
   plain line: what was measured, against what, since when, and what raised
   it. A status badge alone is not a reason. The server supplies the facts and
   one frontend module writes the line.
3. **The device page answers first.** It opens with the device's state and
   every open reason it is flagged, each a link to the alert, interface,
   certificate, SLA target, probe or service behind it; "Nothing open" when
   clean.
4. **Everything has a detail.** A monitored thing that is not an inventory
   device (an access point, an integration entity, a probe, a path test, a
   service, a certificate) opens one kind of detail view with the same parts:
   state, why, history, related alerts and the inventory device it belongs
   to. The view has a URL.
5. **Counts open what they count.** A number in a summary strip or a tile
   links to the list filtered to those rows.
6. **Fewer tabs.** A tab that only shows more about a row of another tab
   becomes that row's detail. Views of one kind of thing differ by a filter,
   not a tab. No third tab row. An old URL redirects to where its content
   went, query and hash kept (`MOVED_MONITORING_PATHS`).
7. **Back works.** Filter, sort and page live in the URL, so Back from a
   detail returns to the same list.
8. **Keyboard and names.** A clickable row works from the keyboard
   (`lib/clickable.ts`) and a link's text names its target.
9. **Nothing lost, nothing opened up.** No function is removed without a new
   home. A new or changed route has the authorization of the routes it reads
   beside (the per-group host scope too). The vendor parity standard
   (`AGENTS.md`) holds for integration entities.

### Target layout

Decided 2026-12-11. A mission that finds a reason against a step writes it in
the guide and takes the nearest step that keeps the rules.

| Where | Today | Target |
|-------|-------|--------|
| Monitoring > Devices | Devices, Wireless, Certificates | unchanged |
| Monitoring > Alerts | Alerts, Vendor alerts | one list, no sub-tab row: device, probe, path test and vendor alerts and the check findings by the Source filter; feed settings under Configure |
| Monitoring > Events | Syslog & traps, Security (IDS) | unchanged |
| Monitoring > Availability & SLA | Devices, Integrations, SLA, each with Current state / Outages / State changes | Devices, Integrations, SLA; no third row: the state table with the period's outages under it, and a row opens that device's or entity's outages and state changes |
| Monitoring > Services | Services, Probes, Path tests | unchanged |
| Monitoring > Capacity | one view | unchanged |
| Monitoring > Configure | 8 sub-tabs | 5: Rules (metric, syslog and trap rules by a Kind filter), Suppressions, SLA Targets, OID Profiles, Graphs (templates, host templates, trees) |
| Device page | 12 tabs | 7: Overview, Interfaces (errors and QoS per interface), Routes, Flow, Timeline (alerts, syslog, changes, up / down in one list by kind), Compliance, Hardware (certificates with it) |

### Items

- [x] **MC-01 [hard]: Guide and surface map** - write
  `agent-index/frontend/monitoring-ux.md` (under the guide byte limit of
  `tools/check_rules.py`): the rules and target layout above, and a surface
  map with one row per place a device or monitored thing is listed in
  `pages/Monitoring/`, `pages/Dashboard/`, `pages/DeviceDetail/`, the topology
  details pane and Inventory: URL, component file, what a row is, what a click
  opens today, the reason shown today, the gap, the MC item that closes it.
  Confirm the survey in the running app (verify-plexus skill). Add the guide
  to **Where to start** in `agent-index/README.md` and this backlog's name to
  the work-todo-item skill triggers. A gap no item covers is added to the
  item it belongs with. *Finish: every component file in those folders that
  renders a host name, entity name or status badge has a row; the walk test
  (walk-test-agent-index skill) routes "make a monitoring row clickable" to
  the guide.* *Done 2026-12-11: guide with the rules, the target layout,
  the survey confirmed on a seeded dev database (corrections under "Survey"
  in the guide; the topology details pane from the code only, it opens from
  a canvas click) and a surface map of 41 rows over 79 component files;
  gaps added to MC-02, MC-03, MC-05, MC-06, MC-08, MC-11 and MC-15; Where to
  start row, work-todo-item trigger, walk test task; files:
  agent-index/frontend/monitoring-ux.md, agent-index/README.md,
  .claude/skills/work-todo-item/SKILL.md,
  .claude/skills/walk-test-agent-index/SKILL.md, TODO.md,
  agent-index/generated/ (rebuilt).*
- [x] **MC-02: One device link** - a shared `DeviceLink` component and a
  `devicePath(hostId, tab?)` helper; the device page tab moves into the URL
  (`/devices/:hostId/:tab?`, old links still open Overview); every hand-built
  `/devices/${...}` in `src/` uses them; a `tools/check_rules.py` rule fails
  on a new hand-built one; a device link's text is the device's name (not
  "Host #<id>", as in `components/AlertCorrelationLists.tsx`). *Finish: the rule passes, vitest covers the helper,
  the link and the tab URL, and Back from a device page returns to the list
  it came from.* *Done 2026-12-11: `DeviceLink` and
  `lib/devicePath.ts` (`devicePath`, `DEVICE_ROUTE`, `DEVICE_TABS`,
  `deviceLabel`); the device page tab is the URL's (`/devices/<id>/<tab>`,
  bare path = Overview, a tab change replaces the history entry, the Back
  button goes back when opened from the app); all 27 hand-built links in
  `src/` replaced, device names also linked in Alerts, Availability and the
  SLA detail modal; correlated alerts carry `hostname` (no more "Host #");
  `check_rules.py` rule `device-link` (with `//` pragmas); files:
  netcontrol/static/frontend/src/lib/devicePath.ts (+test),
  src/components/DeviceLink.tsx (+test), src/pages/DeviceDetail/DeviceDetail.tsx
  (+test), src/App.tsx, src/api/deployments.ts,
  src/components/AlertCorrelationLists.tsx, ChangeManagement/ChangeLogTab.tsx,
  Circuits/CircuitsTab.tsx, Dashboard/{AvailabilityPanel,DevicesPanel,TopDevicesPanel}.tsx,
  Dcim/{CablesTab,RacksTab}.tsx, DeviceDetail/HostDependencies.tsx,
  Hardware/{ChangesTab,ComponentsTab,parts}.tsx, Inventory/HostPanel.tsx,
  Monitoring/{AlertDetail,AlertsTab,AvailabilityTab,DevicesTab,PathHopsTable,QosTopDropsPanel,SlaTab}.tsx,
  NetworkTools/TrafficAnalysis.tsx, Software/LifecycleTab.tsx,
  Virtualization/ClustersTab.tsx; netcontrol/neighbor_alerts.py,
  routes/db/monitoring.py, tests/test_down_root_cause.py,
  tools/check_rules.py, tests/test_check_rules.py,
  agent-index/frontend/monitoring-ux.md, agent-index/frontend/shared-ui.md,
  TODO.md, agent-index/generated/ (rebuilt).*
- [x] **MC-03 [hard]: Health reasons on the server** - one module that
  answers "what is the state of this host and why": the open reasons in order
  of severity (host down as root cause or unreachable behind which host, open
  alerts with their measured value, threshold, rule and start, critical
  interfaces down, SLA targets missed, certificates expiring, failing probes
  and services the host is a member of, a UPS or NAS vendor state in fault),
  with suppression and maintenance state. `GET /api/monitoring/hosts/{host_id}/health` returns it; the list
  routes (`GET /api/monitoring/polls`, `GET /api/dashboard`) carry per host
  the state, the top reason and the open alert count without a query per
  host. Reuse `netcontrol/host_reachability.py` and
  `netcontrol/routes/topology_monitoring.py` (the status overlay's aggregate)
  so there is one copy. Each alert in `GET /api/monitoring/alerts` carries the
  facts of its reason line. *Finish: pytest covers every reason kind, a clean
  host, the per-group host scope (a user sees no reason of a host outside
  their groups) and the query count of the list routes; add-api-endpoint and
  add-monitoring-metric-or-alert skills followed.*
  *Done 2026-12-11: `netcontrol/host_health.py` answers state and reasons
  (reachability from `annotate_host_reachability`, suppression, maintenance
  and alert counts from `topology_monitoring`; vendor faults from the
  vendors' own alert checks), every reason one shape, an alert of a thing
  merged into its reason; `GET /api/monitoring/hosts/{host_id}/health`;
  `health` summary on the polls and Dashboard rows (fixed statement count,
  tested); `reason` and `rule_name` on each alert. Shapes under Decisions in
  `agent-index/frontend/monitoring-ux.md`. Files: `netcontrol/host_health.py`,
  `routes/db/host_health.py`, `routes/database.py`, `routes/db/monitoring.py`,
  `routes/db/vendor_status.py`, `netcontrol/routes/monitoring.py`,
  `netcontrol/routes/services.py`, `netcontrol/routes/topology_monitoring.py`,
  `netcontrol/app.py`, `tests/test_host_health.py`, `docs/monitoring.md`,
  `docs/api-reference.md`, `agent-index/backend/monitoring.md`,
  `agent-index/frontend/monitoring-ux.md`, `CHANGELOG.md`.*
- [x] **MC-04: Device page health header** - above the tab bar of the device
  page, on every tab: the state, then each open reason from MC-03 as one line
  and a link (alert detail, the interface, the certificate, the SLA target,
  the probe or service), the suppression or maintenance window in force, and
  "Nothing open" when clean. One module (`lib/`) turns the server's reason
  facts into the line; `pages/Monitoring/alertOrigin.ts` joins it or is
  reused, not copied. *Finish: vitest covers each reason kind, the clean
  state and a device the user may not read; the header is on the verify-plexus
  device page journey with a screenshot.*
  *Done 2026-12-11: the device page opens, on every tab, with a health header (state badge, open alert count, one line and link per reason, suppression and maintenance in force, "Nothing open"); `lib/healthReason.ts` writes every reason line and link, and `alertOrigin.ts` now sorts alerts through its `alertOriginKind`; files: `netcontrol/static/frontend/src/lib/healthReason.ts`, `lib/healthReason.test.ts`, `pages/DeviceDetail/DeviceHealthHeader.tsx`, `DeviceHealthHeader.test.tsx`, `DeviceDetail.tsx`, `DeviceDetail.test.tsx`, `pages/Monitoring/alertOrigin.ts`, `pages/Monitoring/helpers.ts`, `api/monitoring.ts`, `api/deviceDetail.ts`, `.claude/skills/verify-plexus/features/device-page.md`, `device-page.sql`, `features/README.md`, `agent-index/frontend/monitoring-ux.md`, `TODO.md`.*
- [x] **MC-05 [hard]: Device page, 12 tabs to 7** - per the target layout:
  interface errors and QoS become parts of an interface's row detail under
  Interfaces; Alerts, Syslog and Changelog become one Timeline with a Kind
  filter that also lists up / down changes; Certificates joins Hardware. Each
  alert of the Timeline opens its alert page, and Correlate
  (`AlertCorrelationModal`) moves there or onto it. Old tab names in a URL
  land on the new home. *Finish: nothing the twelve tabs
  showed is missing (list each old tab's parts and their new place in the
  guide), vitest covers the Timeline merge and the redirects, the device page
  journey is updated.*
  *Done 2026-12-11: seven tabs (`DEVICE_TABS`); an interface name opens its
  row detail (`?if=`: traffic, errors and events, QoS classes) and Errors and
  QoS by interface sits under the tables; Timeline merges alerts (alert page
  link, Correlate), syslog, changes and up / down (`?kind=`); certificates
  under Hardware; old tab URLs land on their new home (`MOVED_DEVICE_TABS`),
  query and hash kept; each old tab's parts and their place are in the
  guide's Decisions; journey run (PASS). Files:
  `lib/devicePath.ts`, `lib/devicePath.test.ts`, `lib/healthReason.ts`,
  `lib/healthReason.test.ts`, `api/deviceDetail.ts`,
  `components/DeviceLink.test.tsx`, `pages/DeviceDetail/DeviceDetail.tsx`,
  `DeviceDetail.test.tsx`, `DeviceHealthHeader.test.tsx`, `TimelineTab.tsx`,
  `TimelineTab.test.tsx`, `timeline.ts`, `timeline.test.ts`,
  `InterfaceDetail.tsx`, `interfaceParts.ts`, `interfaceParts.test.ts`,
  `InterfaceTab.tsx`, `InterfaceTab.test.tsx`, `ErrorTrendingTab.tsx`,
  `QosTab.tsx`, `qos.ts`, `pages/Monitoring/CertificatesTab.tsx`,
  `DeviceCertificates.tsx`, `certificates.ts` (under
  `netcontrol/static/frontend/src/`); `docs/monitoring.md`,
  `docs/certificate-monitoring.md`, `CHANGELOG.md`,
  `agent-index/frontend/monitoring-ux.md`,
  `.claude/skills/verify-plexus/features/device-page.md`.*
- [x] **MC-06: Monitoring > Devices** - Devices: each device shows its state
  with the top reason line and an open alert count that opens its alerts; the
  whole card or row opens the device page; the poll History modal
  (HostHistoryModal, also opened from the alert rows) becomes part of the
  device page; the summary strip numbers open the filtered list; a "Problems only" filter in the URL. Wireless: an access
  point's detail has a URL, says why it is down or busy and links its
  controller's device page. Certificates: the detail has a URL, says why the
  certificate is flagged and links its device. *Finish: vitest per view, rules
  1, 2, 4, 5 and 7 hold on the three views.* *Done 2026-12-12: a device card
  shows its health state, top reason line and open alert count (opens Alerts
  `?host=`), the card and name open the device page, the strip counts open
  the filtered list (`?down=if_down|vpn_down`) or Alerts, "Problems only"
  (`?problems=1`, server `problems=true`); search, filters and page in the
  URL (`useFilterOffsetParam`); the poll history moved to the device page's
  Overview (`PollHistory.tsx`). Wireless: reason lines per AP, controller
  linked, AP detail at `?ap=<id>` with why, controller device page and
  alerts link; filters in the URL. Certificates: device linked, reason
  lines, detail at `?cert=<key>` with why, device page and alerts link;
  filter and search in the URL. Files: `netcontrol/routes/monitoring.py`,
  `routes/db/monitoring.py`, `tests/test_host_health.py`,
  `src/api/monitoring.ts`, `src/lib/useFilterOffset.ts` (+ test),
  `src/pages/Monitoring/DevicesTab.tsx` (+ test), `devicesList.ts` (+ test),
  `WirelessTab.tsx` (+ test), `AccessPointTable.tsx`,
  `AccessPointHistoryModal.tsx`, `wireless.ts` (+ test),
  `CertificatesTab.tsx` (+ test), `CertificateTable.tsx`,
  `CertificateDetailModal.tsx`, `certificates.ts`,
  `src/pages/DeviceDetail/DeviceDetail.tsx`, `PollHistory.tsx`,
  `docs/monitoring.md`, `docs/certificate-monitoring.md`,
  `docs/api-reference.md`, `CHANGELOG.md`,
  `agent-index/frontend/monitoring-ux.md`.*
- [x] **MC-07 [hard]: Alerts with no inventory host** - a migration lets
  `monitoring_alerts` hold an alert whose subject is not an inventory host (a
  subject kind, reference and name beside a nullable `host_id`); probes, path
  tests and the vendor feeds raise and resolve through it and send recovery
  notifications; every query, route, MCP tool and report that joins on
  `host_id` still answers right; who may read a hostless alert is who may read
  its subject today. Closes the two "not on the Alerts tab" notes under
  **Network path testing** and **Synthetic monitoring probes**. *Finish:
  add-db-table-or-query skill followed, the migration tested up from the
  previous schema, pytest covers raise, resolve, recovery notice and
  authorization for each subject kind, `agent-index/generated/impact/` callers
  of `monitoring_alerts` checked one by one.*
  *Done 2026-12-12: migration 0191 makes `monitoring_alerts.host_id` nullable and adds `subject_kind` (`probe`, `path_test`, `vendor_alert`), `subject_ref` and `subject_name`, a host-or-subject check (NOT VALID) and a subject index; `deliver_alert` takes the subject and always writes an alert row when given one (on the host, else hostless); probes, path tests, the vendor feeds and the Meraki feed pass it and resolve by dedup key whether or not there is a host; `resolve_monitoring_alerts` fires a new resolved hook for alerts with a subject, `notification_channels.on_alert_resolved` sends the recovery notice (RESOLVED title, PagerDuty `resolve`, webhook `monitoring.alert.resolved`). The 69 impact callers were checked one by one: the alert list, count, acknowledge-matching, summary open count and escalation now `LEFT JOIN hosts`; per-host readers (topology overlay, host health) skip NULL hosts; SLA, deployment correlation and the host-keyed readers stay host-only; detail, correlation, acknowledge and bulk acknowledge already 404 / skip a NULL host for scoped callers, so a hostless alert is for unrestricted callers only (the scope of probes, path tests and feed entries today); MCP `list_alerts` and ChatOps name the subject. Frontend: `host_id` nullable in `MonitoringAlert`/`DashboardAlert`, `alertSubjectName` (`lib/healthReason.ts`) names a hostless alert on Alerts, the alert page (no device buttons) and the Dashboard; a feed row's "Device alert" reads "Alert raised". Service alerts still go to the channels only (no subject kind yet), left to MC-22. Files: routes/database.py, routes/migrations/0191_hostless_alerts.py, routes/db/monitoring.py, routes/db/topology_overlay.py, routes/db/host_health.py, netcontrol/app.py, netcontrol/routes/topology_availability.py, netcontrol/routes/synthetic_probes.py, netcontrol/routes/path_tests.py, netcontrol/routes/vendor_alerts.py, netcontrol/routes/meraki_alerts.py, netcontrol/routes/notification_channels.py, netcontrol/mcp/tools/monitoring.py, netcontrol/chatops/commands.py, frontend src/api/monitoring.ts, src/api/dashboard.ts, src/lib/healthReason.ts (+ test), src/pages/Monitoring/AlertsTab.tsx, AlertDetail.tsx, alertFeed.ts, src/pages/Dashboard/AlertsSection.tsx, tests/test_hostless_alerts.py (new), tests/test_synthetic_probes.py, test_path_tests.py, test_cato_alerts.py, test_meraki_alerts.py, test_cloud_alerts.py, docs/monitoring.md, alert-notification-channels.md, path-tests.md, service-monitoring.md, cato-alerts.md, meraki-alerts.md, agent-index/frontend/monitoring-ux.md, CHANGELOG.md.*
- [x] **MC-08 [hard]: One Alerts list, a complete alert page** - the Vendor
  alerts sub-tab goes: its alerts and check findings are rows of the one list
  under the Source filter, its feed settings and Run / Poll buttons move under
  Configure, `/monitoring/alerts/vendor` redirects. Each row: severity, the
  subject as a link (device or entity detail), the reason line, since when,
  state. Each Right now row links to what it counts. The alert page adds what
  is missing of: the measured value against the threshold over time, the
  alert's own timeline (raised, notified on which channel, acknowledged,
  cleared), the rule that raised it as a link, related alerts, and the
  actions Suppress and Open device; Route history (`RouteSnapshotsModal`)
  opens from the alert page. *Finish: vitest covers the list, the
  redirect and each new part; the alerts journey is updated.*
  *Done 2026-12-12: Alerts is one list with no sub-tab row; `/monitoring/alerts/vendor` redirects to it (`MOVED_MONITORING_PATHS`). The Source filter (`ALERT_SOURCE_FILTERS`) adds Devices, Probes, Path tests and the two Cato checks to the integrations (server: `_alerts_where` `device`, `probe`, `path_test` by subject kind, `cato-egress`, `cato-shared-hosts` by alert type, so list, count and acknowledge-matching agree); a vendor feed or check Source adds its own entries under the list (`AlertSourceEntriesPanel`: the old feed panels, entry subject linked to its matched device, and the check findings). Feed settings with Poll Now and the checks' Run Check are under Configure > Alert Feeds (`AlertFeedsTab`; the settings stay under Topology > Sources and Cloud Visibility too). Each row: severity and state badges, subject link (`DeviceLink`, or `alertSubjectLink` to the probe / path test list or the feed's Source), the reason line (`reasonLine`), "Since", the rule as a link (`?rule=<id>` opens its editor in Alert Rules). Right now's device rows open the Devices list filtered (`?problems=1`, `?down=if_down`). The alert page adds Value over time (stored samples of the metric, threshold line, raised / acknowledged / cleared marks; `alertDetailParts.ts`), a Timeline (raised, each channel notice delivered or given up, escalated, last seen, acknowledged, cleared, recovery; new table `monitoring_alert_notifications`, migration 0192, written by the channel loop, returned as `notifications` by `GET /api/monitoring/alerts/{id}`), Suppress (the suppression form on the device and metric), Route history (route churn), Open <subject> for an alert with no device; Related was already there. Files: routes/database.py, routes/migrations/0192_alert_notifications.py (new), routes/db/monitoring.py, netcontrol/routes/notification_channels.py, netcontrol/routes/monitoring.py, tests/test_alert_one_list.py (new), frontend src/App.tsx, src/api/monitoring.ts, src/lib/breadcrumbs.ts (+ test), src/lib/pageLoaders.ts, src/components/navVisibility.test.ts, src/pages/Dashboard/criticalIssues.ts (+ test), src/pages/Monitoring/AlertViewsTab.tsx, AlertsTab.tsx (+ test), AlertDetail.tsx (+ test), alertDetailParts.ts (+ test, new), AlertSourceEntriesPanel.tsx (new), AlertFeedsTab.tsx (+ test, new), AlertFeedPanel.tsx (+ test), alertFeed.ts (+ test), MerakiAlertsPanel.tsx, VendorAlertsPanel.tsx, CatoCheckPanel.tsx, CatoEgressPanel.tsx, CatoSharedHostPanel.tsx, ConfigureTab.tsx, configureTabs.ts, RulesTab.tsx (+ test), closedModals.test.tsx, SuppressionsTab.tsx, helpers.ts, monitoringTabs.ts, monitoringRoutes.test.tsx, MonitoringSubTabs.test.tsx, Monitoring.tsx, vendorAlertFeeds.ts; removed VendorAlertsTab.tsx, CatoAlertsPanel.tsx; docs/monitoring.md, cato-alerts.md, cloud-alerts.md, meraki-alerts.md, path-trace.md, agent-index/frontend/monitoring-ux.md, overview.md, conventions.md, .claude/skills/verify-plexus/features/alerts-and-alert-detail.md, monitoring-tabs.md, integration-mutes.md, CHANGELOG.md.*
- [x] **MC-09 [hard]: Check, partway** - run every CI step that covers the
  files MC-01 to MC-08 changed (their Done notes list them), as
  `.github/workflows/ci.yml` runs them; fix failures at the root; rebuild the
  index; re-read the guide against the code. No new feature. *Finish: each
  step's result is in the Done note, with the steps that could not run here
  named.*
  *Done 2026-12-12: build-test: `ruff check .` pass; `ruff format --check` on the 32 backend files pass; `mypy netcontrol templates` pass; update check (`tools/upgrade_check.py --from-ref HEAD`, migrations 0191 and 0192) pass; wiki check pass; agent index rebuilt; pytest (CI's console script, -n 4, scratch Postgres 16) on the 53 files `verify.py` plans for the backend files: 1340 passed, 1 failed, `test_check_rules.py::test_repository_follows_the_rules`, from two doc sizes: the guide (fixed, it is under 20480 bytes again, with 25 to spare: the next item that adds to it trims first) and `.claude/skills/add-compliance-rule-or-profile/SKILL.md` (3311 of 3072 bytes, an uncommitted edit outside this backlog, left to its owner; `check_rules.py` fails on it alone); bandit: one Medium (B104) in `netcontrol/compliance_checks.py`, an untracked file outside this backlog, left to its owner. frontend: `npm run lint` pass (one old warning, `Inventory.tsx`); `npm run typecheck` pass; `vitest related` on the 77 frontend files: 72 files, 574 tests pass. secret-scan: gitleaks on copies of the changed files: no leaks. Guide re-read against the code: every file, constant and function it names exists, tab counts match; one line fixed (the device tabs come from `DEVICE_TABS` in `lib/devicePath.ts`). Not run here, left to CI: the full suite with the coverage gate and `coverage_gate.py`, `npm run build`, `npm run audit:gate`, pip-audit and SBOM, the lock, compose, shellcheck and systemd checks (no file of theirs changed), gitleaks over git history. Files: agent-index/frontend/monitoring-ux.md, TODO.md.*
- [x] **MC-10: Monitoring > Events** - Syslog & traps and Security (IDS): the
  device of an event links to its page; a sender that is not in the inventory
  says so; an event that raised an alert links to it and names the rule; an
  event row opens the full message with its decoded fields. *Finish: vitest
  per view, rules 1, 2 and 7 hold.*
  *Done 2026-12-12: the sender (Syslog & traps) and the device (Security)
  link to the device page through `DeviceLink`, else show a "Not in
  inventory" badge; an Alert column links the alert the event raised or
  counted on, named with its rule (`Alert #<id>: <rule>`), found again by
  `netcontrol/event_alerts.py` (rule match and dedup key, alert open when
  the event arrived); a row (keyboard too) opens `?event=<id>`: the full
  message, facility, transport, decoded tag / program / text or trap name,
  OID and varbinds, and the rules it raises or clears (new
  `GET /api/metrics/events/{id}`, host scope; a trap's raw datagram is never
  returned); a Security row opens every field. Filters, search and page live
  in the URL; Configure > Syslog Rules' unknown senders link to their
  messages. Files: netcontrol/event_alerts.py,
  netcontrol/routes/metrics_engine.py, netcontrol/routes/security_events.py,
  routes/db/syslog_rules.py, tests/test_event_alerts.py,
  tests/test_opnsense_ids_alerts.py, api/monitoring.ts,
  api/securityEvents.ts, pages/Monitoring/EventsTab.tsx, EventDetailModal.tsx,
  EventParts.tsx, SecurityTab.tsx, SecurityEventDetailModal.tsx,
  SyslogActivitySection.tsx, events.ts, securityEvents.ts, EventsTab.test.tsx,
  SecurityTab.test.tsx, events.test.ts, docs/monitoring.md,
  docs/api-reference.md, agent-index/frontend/monitoring-ux.md.*
- [x] **MC-11 [hard]: Monitoring > Availability & SLA** - no third tab row
  (target layout). Devices: the device links to its page; a row opens its
  outages and state changes for the period. Integrations: an entity opens one
  detail view with a URL: state, why (the vendor's reported status and
  reason, the root cause entity), outages, state changes, measurements, mute
  state, related alerts and the matched inventory device; every provider the
  panel lists gets the same view (vendor parity). SLA: a missed target says
  by how much against which target and links the outages that caused it; the
  SLA host detail (SlaHostDetailModal) gets a URL or joins the device page.
  Old `?view=` or tab links land right. *Finish: vitest covers the merged
  page, the entity view for at least three providers and the SLA reason;
  the monitoring-tabs journey is updated.* *Done 2026-12-12: Devices and Integrations are one page each (state
  table, then "Outages in the last N days"; no table tabs, an old `?view=`
  lands there), period in `?days=`, Devices' group in `?group=`. A device
  row opens `?host=<id>` (its outages and state changes, links to its
  device page and SLA detail); an integration row or outage name opens the
  entity view `?entity=<provider>:<org>:<type>:<id>`, one for every
  provider: state, why (vendor status, root cause it is down behind, not
  collected, SLA), reported status, matched inventory device, uptime, mute
  with Mute / Unmute, SLA targets with the miss line, outages, state
  changes, measurements (was the Measurements modal) and related alerts.
  New `GET /api/availability/topology/entity`; summary entities carry
  `behind`; `get_monitoring_alerts(dedup_key=)`. SLA: no Trends tab row
  (its daily charts are in the device's SLA detail), a row opens
  `?host=<id>`, its name the device page, a missed target says by how much
  against which target and window (`slaMiss.ts`) and an uptime target
  links its outages; `reasonLink` opens the SLA detail. The cross-entity
  State changes table is per device / entity now. Files:
  routes/db/topology_availability.py, routes/db/monitoring.py,
  netcontrol/routes/monitoring.py, tests/test_topology_availability.py,
  frontend src/api/monitoring.ts, api/monitoringTopologyMutes.test.ts,
  lib/healthReason.ts (+ test), pages/Monitoring/AvailabilityTab.tsx
  (+ test, new), AvailabilityHostDetail.tsx (new),
  AvailabilityPeriodSelect.tsx, TopologyAvailabilityPanel.tsx (+ test),
  TopologyEntitiesView.tsx (+ test), TopologyEntitiesTable.tsx,
  TopologyOutagesTable.tsx (+ test), TopologyEntityDetail.tsx (+ test,
  new), TopologyEntityMeasurements.tsx (new), useEntityMute.ts (new),
  topologyEntities.ts (+ test), slaMiss.ts (+ test, new), SlaTab.tsx
  (+ test), helpers.ts; removed TopologyEntityMetricsModal.tsx;
  docs/monitoring.md, sla-monitoring.md, meraki-topology.md,
  opnsense-topology.md, api-reference.md, CHANGELOG.md,
  .claude/skills/verify-plexus/features/monitoring-tabs.md,
  integration-mutes.md, agent-index/frontend/monitoring-ux.md, TODO.md.*
- [x] **MC-12: Monitoring > Services** - Services, Probes, Path tests: each
  detail has a URL; a service says which member or redundancy group brought
  it down and links each member; a probe or path test says why it failed (the
  last error, the hop) and links its inventory device and its alerts in the
  one Alerts list. *Finish: vitest per view, rules 1, 2, 4 and 7 hold.*
  *Done 2026-12-12: each detail is a parameter of its list (`?service=`,
  `?probe=`, `?path_test=`, `lib/serviceMonitoringPaths.ts`, opened by
  `useDetailParam`; a gone id says "not found"); the services list keeps
  `?days=`. Rows and details carry the why (`serviceCauses` /
  `serviceReasonLine`, `probeReasonLine`, `pathTestReasonLine` with the
  farthest hop that answered); members, probe and path test hosts and the
  last answering hop link their device; details link their alerts in the
  Alerts list by Source and name (`subjectAlertsLink`). `reasonLink` and
  `alertSubjectLink` open the details. Frontend only. Files: frontend src
  lib/serviceMonitoringPaths.ts (+ test, new), lib/useLinkedParam.ts,
  lib/healthReason.ts (+ test), pages/Monitoring/ServiceListTab.tsx
  (+ test), ServiceDetailModal.tsx, ServiceMonitoringParts.tsx,
  ProbesTab.tsx (+ test), ProbeResultsModal.tsx, PathTestsTab.tsx
  (+ test), PathTestDetailModal.tsx, services.ts (+ test), probes.ts
  (+ test), pathTests.ts (+ test), serviceMonitoring.ts (+ test),
  helpers.ts, AlertsTab.test.tsx, AlertDetail.test.tsx;
  docs/service-monitoring.md, path-tests.md, CHANGELOG.md,
  agent-index/frontend/monitoring-ux.md, shared-ui.md, TODO.md.*
- [x] **MC-13: Monitoring > Capacity** - the capacity table, DHCP pools and
  QoS top drops: each device links to its page; each row says why it is
  listed (the threshold, the projection date, the level) and opens the chart
  of that metric on the device page or the pool's history by URL. *Finish:
  vitest per panel, rules 1, 2 and 5 hold.*
  *Done 2026-12-12: threshold estimates link the device, say why
  (`capacityReasonLine`) and open the metric chart on Overview `?metric=`;
  DHCP pools link the device, say why (`dhcpPoolReason`), history
  `?pool=<id>`; QoS top drops say why (`qosDropReason`) and open the
  interface detail; Capacity and pool filters in the URL. Rule 5: no count
  tile on the page (the level counts sit in the filter's options). Files:
  netcontrol/static/frontend/src/pages/Monitoring/CapacityTab.tsx (+ test),
  capacity.ts (+ test), DhcpPoolsPanel.tsx (+ test), dhcpPools.ts
  (+ test), QosTopDropsPanel.tsx (+ test); pages/DeviceDetail/DeviceDetail.tsx
  (+ test), qos.ts (+ test); lib/devicePath.ts; docs/monitoring.md,
  CHANGELOG.md, agent-index/frontend/monitoring-ux.md, TODO.md.*
- [x] **MC-14 [hard]: Monitoring > Configure, 8 sub-tabs to 5** - per the
  target layout: Rules lists metric, syslog and trap rules with a Kind
  filter; Graphs holds templates, host templates and trees; the alert feed
  settings moved by MC-08 sit here. Each rule shows how many open alerts it
  raised, as a link to the Alerts list filtered to it; a rule, suppression or
  SLA target scoped to one host links that host. Old paths redirect
  (`MOVED_MONITORING_PATHS`, `configureTabs.ts`), gates unchanged
  (`agent-index/generated/feature-keys/`). *Finish: vitest covers the gating
  of every sub-tab for a user with and without each feature, the redirects
  and the Kind filter; the monitoring-tabs journey is updated.*
  *Done 2026-12-12: Configure has five sub-tabs: Rules (metric, syslog and
  trap rules and the vendor alert feeds as sections, `?kind=` filter; the
  feeds are a fourth Kind rather than a sixth sub-tab), Suppressions, SLA
  Targets, OID Profiles, Graphs (templates, host templates, trees as
  sections); each rule shows its unacknowledged alerts as "N open", a link
  to Alerts `?rule=<id>` or `?metric=` (new `rule_id` filter on the list,
  its total and acknowledge-matching; new `GET
  /api/monitoring/alert-counts/by-rule`, object scope); a one-device scope
  of a rule, suppression or SLA target links the device (`ScopeLabel`); the
  five old paths redirect through `MOVED_MONITORING_PATHS` (a `to` with a
  query or hash merges, `lib/redirectTarget.ts`); gates unchanged
  (`monitoring`, Graphs `graph-templates`). Files: routes/db/monitoring.py,
  netcontrol/routes/monitoring.py, tests/test_monitoring_list_paging.py;
  under netcontrol/static/frontend/src/: api/monitoring.ts, App.tsx,
  components/PathRedirect.tsx, components/navVisibility.test.ts,
  lib/redirectTarget.ts (+ test), pages/Monitoring/configureTabs.ts,
  monitoringTabs.ts, ConfigureTab.tsx (+ test), ConfigureRulesTab.tsx,
  GraphsTab.tsx, RuleAlertCount.tsx, ruleAlerts.ts (+ test),
  ScopeLabel.tsx, RulesTab.tsx (+ test), SyslogRulesTab.tsx,
  TrapRulesSection.tsx, SuppressionsTab.tsx, SlaTargetsTab.tsx,
  AlertsTab.tsx (+ test), helpers.ts, AlertFeedsTab.tsx (+ test),
  Monitoring.tsx, MonitoringSubTabs.test.tsx, monitoringRoutes.test.tsx,
  closedModals.test.tsx, AlertDetail.tsx (+ test), alertOrigin.ts, and
  comments in AlertFeedPanel, AlertViewsTab, CatoCheckPanel,
  MerakiAlertsPanel, VendorAlertsPanel, vendorAlertFeeds, syslogRules,
  SyslogActivitySection, Settings/EventReceiversTab.tsx; docs/monitoring.md,
  docs/api-reference.md, docs/syslog-rules.md, docs/snmp-traps.md,
  docs/cato-alerts.md, docs/cloud-alerts.md, docs/path-trace.md,
  CHANGELOG.md, agent-index/frontend/monitoring-ux.md,
  .claude/skills/verify-plexus/features/monitoring-tabs.md,
  alerts-and-alert-detail.md, TODO.md.*
- [x] **MC-15: Dashboard and the other pages** - every device named on the
  Dashboard (alerts, backups, bandwidth, events feed, custom dashboard
  panels, Needs attention) links to its page and every Needs attention row
  says why and opens the detail; the integration problem rows of the Alerts
  card open the entity view of MC-11; the topology details pane and status
  overlay, and the Inventory status badge, open the device page health
  header or the alert. add-dashboard-panel skill. *Finish: vitest per panel,
  rules 1, 2 and 5 hold outside Monitoring.*
  *Done 2026-12-12: Needs attention / Right now rows list items that each
  open their detail (device page, interface, alert, entity view) and say
  why (`IssueItem`, `issueReason`, `deviceWhy`); Active Alerts links the
  device and the entity view; Backup Status, Recent Events (`GET
  /api/annotations` adds `host_id`, `hostname`), Busiest Interfaces and
  custom panels link their hosts; the Devices table and Top CPU / Memory say
  why; topology pane title and Status, link ends and ports, and the
  overlay's down mark open the device page (or entity view; the pill still
  opens the alerts); the Inventory host panel shows the health badge and
  top reason; files: netcontrol/static/frontend/src/api/dashboard.ts,
  src/components/IssueList.tsx,
  src/pages/Dashboard/{criticalIssues,availability,deviceReason,helpers}.ts,
  Dashboard/{AlertsSection,BackupStatusPanel,BandwidthTrendPanel,Dashboard,DevicesPanel,EventsFeedPanel,Panel,TopDevicesPanel}.tsx,
  Dashboard/{criticalIssues,helpers}.test.ts,
  Dashboard/{AlertsSection,panelLinks}.test.tsx,
  Monitoring/AlertsRightNow.test.tsx,
  Topology/{NodeDetails,EdgeDetails,HostDataTabs,MonitoringSummary}.tsx,
  Topology/monitoringOverlay.ts (+test), Topology/{MonitoringSummary,NodeDetails}.test.tsx,
  Inventory/HostPanel.tsx (+test); netcontrol/static/css/style.css;
  routes/db/metrics.py, netcontrol/routes/dashboards.py,
  tests/test_dashboard_panels.py, Dashboard/deviceReason.test.ts; docs/dashboard.md,
  docs/meraki-topology.md, docs/core-concepts.md, CHANGELOG.md,
  agent-index/frontend/monitoring-ux.md, agent-index/frontend/shared-ui.md,
  TODO.md, agent-index/generated/ (rebuilt).*
- [x] **MC-16 [hard]: Alerts that are true** - an alert still listed must
  still be wrong: work **Alert lifecycle follow-ups (2026-11-30)** above
  (baseline deviation alerts and the SLA alerts of API-collected entities
  resolve; one copy of the resolve statement and of `_counter_delta`), and the
  SLA retention row of `agent-index/known-issues.md` (topology availability
  pruned after 30 days against 400 for hosts). *Finish: pytest for each fix,
  the known-issues row deleted, the follow-ups item ticked or narrowed to what
  is left.*
  *Done 2026-12-12: baseline deviation alerts resolve back in band
  (`baseline_reading`: no baseline resolves nothing) and use the rule cooldown
  and hold; SLA alerts of integration entities resolve when met
  (`topology_sla._resolve_met`, `SLA_MET_RESOLVED_BY`); one resolve statement
  (`_resolve_alerts_where` in `routes/db/monitoring.py`, used by rule, stale
  and security event resolves); one `_counter_delta` (`metrics_engine`);
  topology transitions kept for `sla_retention_days`, known-issues row
  deleted; follow-ups item narrowed. Files:
  netcontrol/routes/baseline_alerting.py, netcontrol/routes/topology_sla.py,
  netcontrol/routes/topology.py, netcontrol/routes/monitoring.py,
  routes/db/monitoring.py, routes/db/security_events.py,
  routes/db/topology_availability.py, tests/test_alert_lifecycle.py,
  tests/test_topology_availability.py, tests/test_retention_latest_rows.py,
  docs/monitoring.md, docs/sla-monitoring.md, docs/meraki-topology.md,
  CHANGELOG.md, agent-index/known-issues.md, TODO.md, agent-index/generated/
  (rebuilt).*
- [x] **MC-17: What to check** - a server-side catalog with, per alert type
  and built-in rule, a plain description, the likely causes and what to check
  next, with the device page tab that shows it; shown on the alert page and
  in the device page health header, returned by the alert routes and the MCP
  alert tools. Every alert type has an entry (a test fails on a new type
  without one); integration and vendor alert types included. *Finish: the
  coverage test passes, vitest covers the alert page part.*
  *Done 2026-12-12: catalog `netcontrol/alert_guidance.py` (28 alert types,
  32 built-in syslog / trap rule keys, 15 built-in poll metrics, the health
  reason kinds; each with description, causes, checks and device tab);
  `guidance` on the alert detail and each host health reason,
  `guidance_key` on the alert list, `GET /api/monitoring/alert-guidance`,
  MCP `list_alerts` `guidance_key` and `what_to_check`; What to check card
  on the alert page, a disclosure per reason in the health header;
  `tests/test_alert_guidance.py` scans the source and fails on an alert type
  without an entry. Meraki and vendor feed conditions (open vocabularies)
  share their type's entry. Files: netcontrol/alert_guidance.py,
  netcontrol/host_health.py, netcontrol/routes/monitoring.py,
  netcontrol/mcp/tools/monitoring.py, src/api/monitoring.ts,
  src/pages/Monitoring/WhatToCheck.tsx, src/pages/Monitoring/guidanceLink.ts,
  src/pages/Monitoring/AlertDetail.tsx (+ test),
  src/pages/DeviceDetail/DeviceHealthHeader.tsx (+ test),
  tests/test_alert_guidance.py, tests/test_host_health.py,
  tests/test_mcp_tools_monitoring_topology.py, docs/monitoring.md,
  docs/api-reference.md, agent-index/frontend/monitoring-ux.md.*
- [x] **MC-18 [hard]: The rules as tests** - one table-driven vitest suite
  that renders every surface of the guide's map with invented data and
  asserts rules 1, 2, 5 and 8 (each device name is a link to its page, each
  problem row has a reason line, each count is a link, each clickable row
  takes Enter); a `tools/check_rules.py` or vitest check that a new component
  under `pages/Monitoring/` naming a device is in the suite. *Finish: the
  suite fails when a link or reason is removed from any surface (prove it on
  two), and passes.*
  *Done 2026-12-12: `monitoringRules.test.tsx` renders 18 surfaces (each
  Monitoring component naming a device, with its row detail; the Dashboard
  rings, group health and Needs attention; the device page header,
  dependencies and Timeline; not the feed settings, syslog activity and
  Cato check panels, which name no inventory device) from one `SURFACES` table and checks rules 1, 2, 5 (links and
  count tiles) and 8 (a `clickableProps` spy fires Enter on every row); a
  component under `pages/Monitoring/` naming a device in no row fails it.
  Proved: unlinking SlaTab's device and dropping CertificateTable's reason
  each fail it. Files: `netcontrol/static/frontend/src/pages/Monitoring/monitoringRules.test.tsx`,
  `agent-index/frontend/monitoring-ux.md`, `TODO.md`.*
- [x] **MC-19 [hard]: Seen working** - with the verify-plexus skill, on a
  scratch database with seeded hosts and alerts: from every surface of the
  map, click a device or thing, land on its detail, read why; every moved tab
  and old URL; keyboard only on two surfaces; a read-only user and a user
  scoped to one group. Keep the screenshots; add or update the journeys in
  `.claude/skills/verify-plexus/features/`. *Finish: one journey per
  Monitoring tab, the Dashboard and the device page passes; a defect found is
  fixed or filed in `agent-index/known-issues.md`.*
  *Done 2026-12-12: eleven journeys pass on a scratch database (one per
  Monitoring tab, the Dashboard, keyboard only on Devices, Events, Security
  and Availability, every old URL and moved tab, a read-only user and a
  one-group user), plus device-page.md and monitoring-tabs.md; screenshots
  kept under the system temp `plexus-verify` folder. Fixed: Escape in the
  Events and Security details with focus on a link (`stopActivationKey`),
  the Availability state read from the inventory status
  (`get_availability_summary`), a probe alert on a device not opening its
  probe (`alertCheckLink`), "Failed to load poll history: 404" for another
  group's device (`isNotAvailable`). Filed: write controls shown without
  `monitoring.write`. Files: `routes/db/metrics.py`,
  `tests/test_metrics_set_based_queries.py`, frontend `src/api/client.ts`,
  `src/api/client.test.ts`, `src/pages/Monitoring/helpers.ts`,
  `AlertsTab.tsx`, `AlertsTab.test.tsx`, `AlertDetail.tsx`, `EventParts.tsx`,
  `events.ts`, `events.test.ts`, `src/pages/DeviceDetail/PollHistory.tsx`,
  `DeviceHealthHeader.tsx`; `.claude/skills/verify-plexus/features/`
  `monitoring-drilldown.md`, `monitoring-drilldown.sql`,
  `monitoring-drilldown-seed.py`, `README.md`;
  `agent-index/frontend/monitoring-ux.md`, `agent-index/known-issues.md`,
  `CHANGELOG.md`.*
- [x] **MC-20 [hard]: Review** - review the whole change of MC-01 to MC-19:
  the authorization of every new or changed route against
  `agent-index/generated/api-routes/` (fix-security-finding skill; finding
  details stay out of this repository), the query cost of the list routes
  (fix-performance-issue skill), reuse (one copy of each helper), loading,
  empty and error states of every new view (change-existing-ui skill).
  *Finish: each finding fixed with a test, or filed in
  `agent-index/known-issues.md` when it is not a security matter.*
  *Done 2026-12-12: three scope findings fixed with tests (details kept
  privately): an alert notice's delivery error goes to admins only; a
  security event's alert only when its host is readable; an integration
  entity's `behind` names only the caller's root causes
  (`entity_root_cause.scope_behind`). Query cost: an entity's detail reads
  only its own measurements; the Devices `problems=true` cost is filed in
  known-issues. Reuse: one `behind_json` parser (`parse_behind`). States: a
  security event detail says when the list failed, not "not on the page".
  Files: `netcontrol/routes/monitoring.py`, `netcontrol/routes/entity_root_cause.py`,
  `netcontrol/routes/security_events.py`, `netcontrol/event_alerts.py`,
  `routes/db/host_dependencies.py`, `routes/db/topology_availability.py`,
  `pages/Monitoring/SecurityEventDetailModal.tsx`, `SecurityTab.tsx`,
  `SecurityTab.test.tsx`, `tests/test_alert_one_list.py`,
  `tests/test_opnsense_ids_alerts.py`, `tests/test_topology_availability.py`,
  `agent-index/frontend/monitoring-ux.md`, `agent-index/known-issues.md`.*
- [x] **MC-21: Guides and changelog** - `docs/monitoring.md` and the guides
  it links say how to get from any list to a device and read why it is
  flagged, the new tab layout and the moved pages; PageHelp anchors and the
  in-app Help still resolve; `CHANGELOG.md` entry (write-user-docs and
  write-changelog-entry skills). *Finish: `python tools/verify.py --strict`
  on the docs passes.* *Done 2026-12-12: Monitoring guide sections "From a
  list to the device and why it is flagged" (the list rules and where a
  click on each list leads) and "Moved pages" (every old Monitoring path,
  sub-tab and device tab to its new place, from `MOVED_MONITORING_PATHS`
  and `MOVED_DEVICE_TABS`), both linked from "Where it is and what you
  need"; the device page section describes the Health header; the Devices
  section drops the removed Detail and History buttons; the Meraki guide's
  stale "Outages sub-tab"; no heading renamed, so PageHelp anchors hold
  (wiki check, `tests/test_help_docs.py`); Docs changelog entry; files:
  docs/monitoring.md, docs/meraki-topology.md, CHANGELOG.md, TODO.md.*
- [x] **MC-22 [hard]: Parity review and next backlog** - compare the
  monitoring feature as built with SolarWinds NPM, Catalyst Center Assurance
  and NetBrain, capability by capability (device 360, issues and suggested
  actions, alert correlation, maps, path analysis, capacity, reports,
  wireless, baselines, remote pollers); write what is still missing as a
  ranked backlog in this file (a new section, each item with its Why and the
  open TODO item it extends), with the work left over by MC-01 to MC-21.
  Left over by MC-06: a certificate reason (`reasonLink`) still opens
  `hardware#certificates`, not the certificate's `?cert=` detail (the
  reason's subject has the id, not the key's source); an AP's and a
  certificate's alerts are found by a name search, not by a link the
  alert carries; `problems=true` works out the health of every matching
  host per request (fine for hundreds, measure for tens of thousands).
  Left over by MC-07: service alerts (`service_down`, `service_degraded`,
  service SLA) still go to the channels only, with no alert row and no
  recovery notice (a `service` subject kind would carry them; who reads a
  service decides its scope); host alerts without a subject send no
  recovery notice; a feed alert resolved by a mute also sends one.
  Left over by MC-08: a vendor feed entry's subject links to the feed's
  Source in the list, not to an entity detail (none exists yet; MC-11 adds
  the integration entity view); a Cato check finding names its cloud
  resource as text (a finding carries no host or entity id); the notice
  timeline starts with this version (older alerts show none) and records
  only stored monitoring alerts, not the hostless Cato check notices.
  Left over by MC-11: an entity's related alerts are its own state,
  failover and expiry alerts (by dedup key), not the Meraki or vendor feed
  alerts about it (other keys; a feed entry could carry the entity key); a
  vendor feed entry could now open the entity view (`topologyEntityPath`).
  Left over by MC-14: an old Graph Templates, Host Templates or Graph Trees
  link scrolls to its section of Configure > Graphs as the page opens,
  before the lazy lists above it load, so it can land short of it.
  Left over by MC-18: `RouteSnapshotsModal` (opened from a route churn
  alert's page) names its device only in the dialog title, unlinked; the
  Inventory host rows and the topology `MerakiDetails` pane are not in the
  rules suite (virtualized rows render none without a DOM; the pane names
  no inventory device); MC-19 sees them live.
  Builds nothing. *Finish: the backlog is in `TODO.md` and names no
  capability the code already has (grep before listing).*
  *Done 2026-12-12: the ranked backlog is the section **Monitoring Parity
  Backlog** below (MP-01 to MP-14): each gap grepped in the code, with its
  Why and the open item it extends; every leftover above is in MP-02, MP-03
  or MP-14; the capabilities already at parity are named in its intro so
  they are not re-listed. Found on the way: the metric baseline rules have
  an API and no UI (MP-01), sites store coordinates no map draws (MP-13).
  The guide's two "22" rows now name MP-02 (MC column); files: TODO.md,
  agent-index/frontend/monitoring-ux.md.*
- [ ] **MC-23 [hard]: Final check and close** - as MC-09 for everything since;
  the guide and the generated index are true; every item above is ticked or
  its remainder is in the MC-22 backlog; finished items move to `DONE.md`
  under this heading. *Finish: each CI step's result is in the Done note and
  the commit message for the whole backlog is in the final report.*

---

## Monitoring Parity Backlog (2026-12-12, from MC-22)

What the monitoring feature still lacks against SolarWinds NPM, Catalyst
Center Assurance and NetBrain, and the work MC-01 to MC-21 left over, most
valuable first. Each gap was checked against the code on 2026-12-12; the
"Extends" item is the open TODO item it belongs to (finish it there or here,
not both). Already at parity, not listed: device 360 (health header with every
open reason, Timeline, row details, `netcontrol/host_health.py`), what to
check per alert (`netcontrol/alert_guidance.py`), root cause of a down host
and its dependants, alert correlation with deployments, drift and neighbor
alerts (`GET /api/monitoring/alerts/{id}/correlation`), the topology
monitoring overlay, path trace, path tests and probes, CPU / memory / route
capacity estimates, availability, compliance, interface and IPAM reports,
wireless AP state and clients count, time-of-day metric baselines
(`netcontrol/routes/baseline_alerting.py`) and remote pollers for the SNMP
and ping poll (`docs/remote-pollers.md`). Open TODO items that already name a
parity gap stay where they are: NOC wall dashboard mode, rogue APs and an AP
map, what-if failure simulation, device lifecycle (EoL), power and
environment.

- [ ] **MP-01 [M]: Baseline rules in the UI and the band on charts** -
  `/api/baseline-rules` and `/api/baselines/{host_id}/{metric}/chart` exist
  and the poll raises baseline deviation alerts, but no frontend file calls
  them and no user guide names them: a rule can be made only through the API
  and no chart shows the learned normal band. Add the rules as a Kind of
  Configure > Rules and draw the band on the device Overview chart and the
  alert detail of a deviation. *Why: SolarWinds and Catalyst Center show
  "normal for this hour" next to the value; built but unreachable is lost.*
  Extends: **Interface alert follow-ups (2026-11-30)** (no per-interface
  baseline either).
- [ ] **MP-02 [M]: Alerts carry the exact link to what they are about** -
  left by MC-06, MC-08, MC-11, MC-12: a certificate reason (`reasonLink`,
  `lib/healthReason.ts`) opens `hardware#certificates`, not the
  certificate's `?cert=` detail (the reason's subject has the id, not the
  key's source); an AP's and a certificate's alerts are found by a name
  search (`apAlertsLink`, `certificateAlertsLink`), and a service's by name
  (`subjectAlertsLink`): no exact `subject_ref` filter on `GET
  /api/monitoring/alerts`; a vendor feed entry links to its Source, not the
  entity view (`topologyEntityPath` exists now; the entry would carry the
  entity key); an entity's related alerts are only its own state, failover
  and expiry alerts by dedup key, not the Meraki or vendor feed alerts about
  it; a Cato check finding names its cloud resource as text. *Why: Catalyst
  Center's issue opens the exact device, client or AP; a name search misses
  renames and finds look-alikes.* Extends: **Alert lifecycle follow-ups
  (2026-11-30)**.
- [ ] **MP-03 [M]: Every alert is a row with a recovery** - left by MC-07
  and in the alert lifecycle follow-ups: service alerts (`service_down`,
  `service_degraded`, service SLA) and an integration entity's SLA alert
  with no inventory device go to the channels only, with no alert row and no
  recovery notice (`ALERT_SUBJECT_KINDS` in `routes/db/monitoring.py` has
  `probe`, `path_test`, `vendor_alert`; a `service` and an `entity` kind
  would carry them, scope by who reads the service or entity); host alerts
  without a subject send no recovery notice; a feed alert resolved by a mute
  sends one; the notice timeline starts with migration 0191 and leaves out
  the hostless Cato check notices. *Why: an alert that is not listed cannot
  be acknowledged, counted or shown as recovered, unlike all three
  references.* Extends: **Alert lifecycle follow-ups (2026-11-30)**.
- [ ] **MP-04 [L]: Health over time** - host health (`ok`, `warning`,
  `critical`, `down`) is worked out per request and never stored; only up /
  down transitions are kept (`/api/availability/transitions`). Store the
  health state changes with their top reason, chart them on the device
  Overview and roll them up per group and site. *Why: Catalyst Center's
  Device 360 and site health show the health line over the last day or week;
  "was it bad last night" has no answer today.* Extends: **Network uptime
  reports by clinical segment**.
- [ ] **MP-05 [L]: One incident for one event** - correlation groups a down
  host with the hosts behind it and shows deployments and drift near one
  alert, but alerts on many devices from one cause (a site's WAN, a power
  cut, a core switch's interfaces) stay separate rows; there is no incident
  record (no `incident` table or route). Group alerts by root cause, site
  and time window into one incident with its own page, count and notice.
  *Why: Catalyst Center Issues and SolarWinds alert grouping keep a
  50-alert outage to one line.* Extends: **User-defined alert correlation
  rules**.
- [ ] **MP-06 [M]: Path analysis from where the problem is** - Path Mode on
  the topology page reads no URL parameter (`pages/Topology/Topology.tsx`
  keeps only `?sources`), so no alert, path test, probe or device page can
  open a trace between two addresses; a path test's hops are not drawn on
  the map. Give the trace a URL (`?trace_src=&trace_dst=`), link it from a
  path test detail, a probe and the device page, and overlay a run's hops.
  *Why: NetBrain's A-to-B path and SolarWinds NetPath start from the
  problem, not from an empty form.* Extends: **Network path testing
  (traceroute/MTR as a service)**.
- [ ] **MP-07 [M]: From a busy interface to who is using it** - the device
  Flow tab (`pages/DeviceDetail/FlowTab.tsx`) keeps its sub-tab and interface
  in component state, so an interface utilization alert, the interface row
  detail (`?if=`) and Capacity cannot open the top talkers of that
  interface. Put the flow view's interface and window in the URL and link
  them from those three. *Why: SolarWinds NPM links an interface to NTA's
  top talkers in one click.* Extends: **Interface alert follow-ups
  (2026-11-30)**.
- [ ] **MP-08 [M]: Interface capacity estimates** - Monitoring > Capacity
  estimates CPU, memory, routes, interfaces up and tunnels per host
  (`CAPACITY_METRICS`, `pages/Monitoring/capacity.ts`); no interface's
  utilization trend or days to its threshold is estimated. *Why: link
  exhaustion is the capacity question SolarWinds' capacity forecasting
  answers first.* Extends: **Interface alert follow-ups (2026-11-30)** (no
  percentile metric per interface).
- [ ] **MP-09 [M]: Run what to check** - what to check
  (`pages/Monitoring/WhatToCheck.tsx`) is text and a tab link; nothing runs
  the read-only show commands on the device from the alert or keeps their
  output with it. Add per-entry show commands (per driver) that a user with
  the jobs feature runs from the alert page, the output stored on the alert,
  optionally run when the alert is raised. *Why: NetBrain's triggered
  diagnosis and Catalyst Center's suggested actions collect the evidence at
  alert time, before the state changes.* Extends: **Alert-triggered
  auto-remediation**.
- [ ] **MP-10 [M]: Reports a NOC hands on** - report types are
  availability, compliance, interface, network documentation and IPAM
  (`netcontrol/routes/reporting.py`); schedules exist only through the API
  (`docs/reports.md`: "The web UI has no schedule editor") and nothing mails
  a run. Add the schedule editor, delivery by a notification channel or
  email, and SLA, alert (count, MTTR, top talkers of alerts) and capacity
  report types. *Why: scheduled availability, SLA and alert reports are
  core in SolarWinds NPM.* Extends: **Scheduled report delivery (email)**.
- [ ] **MP-11 [L]: Wireless client view** - wireless shows APs and a client
  count; there is no client endpoint or page (`netcontrol/routes/wireless.py`
  serves controllers, APs and AP history), signal is read only in
  `netcontrol/integrations/meraki/radios.py`, and onboarding failures
  (association, 802.1X, DHCP) are not collected. Add a client search that
  joins the wired port (MAC tracking) and the AP, with signal and failures
  where the vendor gives them. *Why: Catalyst Center Client 360 is the
  wireless half of Assurance.* Extends: **Wireless: rogue APs, interference
  and AP map**.
- [ ] **MP-12 [L]: Remote pollers do the rest** - a remote poller runs the
  SNMP and ping poll only (`netcontrol/remote_poller.py` has no probe, path
  test, syslog, trap or flow part); probes and path tests run from the
  central server. *Why: SolarWinds additional polling engines run every
  check from the site, so "slow from the clinic" is measured at the
  clinic.* Extends: **Distributed polling agents**.
- [ ] **MP-13 [M]: Geographic site map** - sites store `lat` / `lng` and
  `GET /api/geo/overview` counts their devices up and down
  (`routes/db/geolocation.py`), but nothing draws them: the topology and
  floor plans place devices, no page places sites on a map with their
  health state (the up / down counts read `hosts.status`, not
  `host_health`), and a site opens no list of its flagged devices. *Why: SolarWinds'
  worldwide map is the NOC's first screen for multi-site networks.* Extends:
  **Geolocation and floor plan mapping**.
- [ ] **MP-14 [S]: Drill-down remnants** - left by MC-06, MC-14, MC-18:
  `RouteSnapshotsModal` names its device only in the dialog title, unlinked
  (rule 1); an old Graph Templates, Host Templates or Graph Trees link
  scrolls to its section of Configure > Graphs before the lazy lists above
  it load, so it can land short; the Inventory host rows (virtualized) and
  the topology `MerakiDetails` pane are not in the rules suite
  (`monitoringRules.test.tsx`; no DOM there); `GET /api/monitoring/polls
  ?problems=true` works out the health of every matching host per request
  (measure at tens of thousands). *Why: the rules of
  `agent-index/frontend/monitoring-ux.md` hold everywhere or the next
  surface copies the exception.* Extends: **Playwright E2E suite** (the live
  check of the unsuited rows).

---

## Automation & Workflow Enhancements

### Now - High-Impact Automation

- [ ] **Alert-triggered auto-remediation** - allow operators to attach playbooks to alert rules as automated response actions; when an alert fires, auto-execute the linked playbook against the affected device(s) with configurable options: fully automatic, or require human approval before execution; log all auto-remediation actions to audit trail with alert-to-action linkage. *Why: common problems have known fixes (interface down → bounce port, high CPU from process → restart process, config drift detected → push compliant config). Automating the response reduces MTTR from "wait for human to notice and act" to seconds. The approval gate option maintains safety for higher-risk actions.*
- [ ] **Backup restore verification** - periodically restore a configuration backup to a lab/sandbox device (or validate via config parse/syntax check) and verify it applies cleanly; mark backup as "verified" or "verification failed" in the backup inventory; alert when backups have never been verified or verification has lapsed beyond a configurable threshold. *Why: a backup that can't be restored is not a backup. Automated restore testing proves recoverability - the difference between "we have backups" and "we can actually recover" matters when an outage hits.*
- [ ] **Bulk device onboarding wizard** - add CSV/Excel import for devices with column mapping, validation, credential assignment, group placement, and auto-discovery kick-off; support dry-run preview showing what will be created/modified before committing; display progress and per-row error reporting. *Why: initial deployment of Plexus into a network with 500+ devices shouldn't require clicking "Add Device" 500 times. Bulk import reduces onboarding from days to minutes and is expected by every network team evaluating an NMS.*
- [ ] **Configuration template compliance diffing with remediation** - beyond golden config match/mismatch, show exactly which lines differ with context; generate remediation commands to bring non-compliant devices into alignment; support one-click "push fix" for non-compliant lines with approval gate and dry-run. *Why: knowing a device is non-compliant is step one. Knowing what to do about it - and being able to do it safely from the same tool - closes the loop and reduces remediation time from hours to minutes.*
- [ ] **Scheduled config diff reports** - daily or weekly email showing all configuration changes across the network in a unified diff view; group by device, group, or change author; include before/after snippets and link to full diff in Plexus UI. *Why: compliance teams and network managers need a periodic "what changed" summary without logging into the tool. This is the most-requested report in every NMS deployment.*
- [ ] Enable the ability edit devices in the cli within the topo view to make it similar to something like CML or cisco packet tracer.

### Next - Workflow Maturity

- [ ] **Staggered rollout with per-batch health checks** - add deployment mode that pushes config changes to devices in configurable batches (e.g., 5 at a time, one site at a time, or by percentage); run automated health checks between each batch (reachability, CPU, interface errors, routing table stability); auto-pause on failure with option to rollback completed batches or continue; support time-of-day constraints per site for timezone-aware rollouts. *Why: pushing a change to 200 devices simultaneously is high-risk. Staggered rollout with health gates between batches catches problems early when only a small subset is affected, limiting blast radius and making rollback manageable.*
- [ ] **Change calendar with conflict detection** - visual calendar showing scheduled maintenance windows, pending deployments, and active change freezes; detect and warn on overlapping changes to the same device/group; integrate with ITSM ticket status. *Why: two engineers scheduling overlapping changes to the same core switch is a recipe for an outage. A shared change calendar with conflict detection prevents this coordination failure.*
- [ ] **Runbook automation (multi-step playbook chains)** - allow operators to define multi-step runbooks that chain playbook executions with conditional logic (e.g., "run pre-check, if pass run change, then run post-check, if fail run rollback"); support approval gates between steps and parallel execution across device groups. *Why: complex changes (OS upgrades, security remediations, circuit migrations) require multiple coordinated steps. Manual execution of each step introduces human error and delays. Runbook automation ensures consistent execution every time.*
- [ ] **ChatOps / natural language query interface** - add LLM-powered query layer over existing APIs; support queries like "show me all devices with >80% CPU in building A" or "what changed on the core switches this week?"; return structured results with links to relevant Plexus pages; support Slack/Teams integration for query responses. *Why: operators spend significant time navigating UIs to answer simple questions. Natural language queries reduce time-to-answer from minutes of clicking to seconds of typing. Especially valuable during incidents when speed matters.*

---

## User Experience & Collaboration

### Now - Operations Team Essentials

- [ ] **Topology export (Visio/draw.io/SVG)** - export discovered network topology as editable diagrams in Visio (vsdx), draw.io (XML), and SVG formats; include device metadata (model, IP, role), link labels (speed, utilization), and VLAN annotations; support filtered exports (single group, single site, L2-only, L3-only). *Why: network teams live in Visio diagrams for documentation, presentations, and change planning. Auto-generated editable diagrams from live discovery data save hours of manual drawing and stay current with the actual network state.*
- [ ] **NOC wall dashboard mode** - add full-screen, auto-rotating dashboard view optimized for large displays; show critical alerts, topology status, top talkers, and SLA summary; auto-refresh with configurable rotation interval; no interaction needed; support multiple display profiles (network ops, security, executive). *Why: every NOC has wall-mounted displays. If Plexus can't fill them, operators will keep their old tool running alongside Plexus just for the wall view. First-class NOC display support drives adoption.*
- [ ] **Device and interface annotation notes** - let operators attach timestamped notes, ticket references, or "known issue" tags to devices and interfaces; display notes in inventory, topology, and device detail views; support filtering by annotation (e.g., "show all devices tagged 'pending-RMA'"). *Why: institutional knowledge lives in operators' heads and sticky notes. Structured annotations in the NMS make that knowledge searchable and persistent across shifts and staff turnover.*
- [ ] **Shift handoff / operations log** - add structured log where NOC operators record events, actions taken, escalations, and pending items per shift; timestamped and searchable; link entries to devices, alerts, and jobs; support shift templates and handoff acknowledgment. *Why: shift handoff is where information gets lost. A structured ops log ensures the next shift knows what happened, what's in progress, and what needs attention. Reduces repeat troubleshooting and missed follow-ups.*

### Next - Collaboration & Usability

- [ ] **Geolocation and floor plan mapping** - assign devices to physical locations (building, floor, room, rack); upload site floor plans or campus maps as background images; place device icons on maps with drag-and-drop positioning; display device status (up/down/warning) as color-coded icons on the map; support drill-down from campus → building → floor → rack. *Why: during a physical-layer incident (power outage in a building, water leak in an IDF), operators need to instantly see which devices are in the affected area. Geographic context turns "switch-3-bldg-a-fl2 is down" into a visual that anyone - including facilities staff - can understand.*
- [ ] **Cable and circuit inventory management** - track physical circuits with carrier name, circuit ID, contract dates, SLA terms, monthly cost, and A/Z endpoints; link logical interfaces to physical circuits; alert on contract expiry; display circuit info in device detail and topology views. *Why: circuit information lives in spreadsheets and contract PDFs across most organizations. Linking physical circuits to logical interfaces in the NMS gives operators instant context during troubleshooting ("this interface is on a CenturyLink circuit, here's the ticket number to call").*
- [ ] **IP address management (IPAM) integration** - add lightweight IPAM with subnet tracking, utilization visualization, and conflict detection; or integrate with external IPAM (Infoblox, NetBox, phpIPAM) via API to pull/push address assignments; display IP utilization in inventory and topology views. *Why: IP conflicts and exhaustion cause hard-to-diagnose connectivity issues. Having address management visibility alongside network monitoring eliminates the need to cross-reference a separate IPAM tool during troubleshooting.*
  - [x] Initial foundation: added `/api/ipam/overview` plus an IPAM UI page with inferred inventory subnet tracking, utilization summaries, cloud CIDR visibility, and duplicate IP conflict detection.
  - [x] Phase A - External IPAM source integration: full CRUD for external sources (NetBox, phpIPAM, Infoblox) with encrypted auth storage, adapters that normalize prefixes and allocations, background auto-sync loop (~30 min), manual sync/validate endpoints, subnet drilldown with reservation CRUD, and sync-config API. DB migration `0018_add_ipam_sync_tables`. 6-test coverage.
  - [x] Phase B - IPAM context in device detail: added `/api/ipam/address/{ip}` endpoint (best-match subnet lookup + conflict detection); added all missing IPAM API client functions to `api.js` (fixing broken IPAM page); IPAM context panel now shows subnet CIDR, utilization bar, and conflict badge directly on the device detail page.
  - [x] Next slice (phase C): push-back sync - when Plexus discovers or updates a device IP, write the allocation back to external IPAM sources (NetBox/phpIPAM/Infoblox write adapters); add per-source push toggle.
  - [x] Next slice (phase D): IPAM utilization overlay in topology view - surface subnet utilization % as color-coded overlays on topology links/nodes.
  - [x] Next slice (phase E): bi-directional reconciliation - drift detection between Plexus inventory and external IPAM allocations (missing-in-IPAM, missing-in-Plexus, hostname/status mismatches), persisted run history with `ipam_reconciliation_runs` + `ipam_reconciliation_diffs` (migration 0023), API endpoints (`POST /api/ipam/sources/{id}/reconcile`, `GET /api/ipam/reconciliation/{runs,diffs}`, `POST /api/ipam/reconciliation/diffs/{id}/resolve`), Reconciliation UI panel on the IPAM page with per-source Reconcile button and accept-Plexus/accept-IPAM/ignore actions, and 15-test coverage.
  - [x] Next slice (phase F): DHCP scope and lease integration - pull scope utilization and active leases from Kea (ISC), Windows DHCP, and Infoblox via normalized provider adapters; persist `dhcp_servers`/`dhcp_scopes`/`dhcp_leases` (migration 0024) with encrypted auth; background `_dhcp_sync_loop` (~30 min) plus on-demand `POST /api/dhcp/servers/{id}/sync`; API endpoints for server CRUD, scope/lease listing, scope-exhaustion alerting (`/api/dhcp/exhaustion`), and lease-vs-inventory correlation (`/api/dhcp/correlation`); DHCP card on the IPAM page with server table, exhaustion alerts, unknown-lease list, and add/edit/sync/delete actions; 14-test coverage.
  - [x] Next slice (phase G): VLAN/VRF-aware subnet scoping - added `vrf_name`/`vlan_id` columns to `hosts` and `ipam_allocations` (migration 0025); `replace_ipam_source_snapshot` now persists VLAN on prefixes and inherits VRF/VLAN from prefix into allocations; `get_ipam_overview` keys subnets by `(subnet, vrf)` and conflict detection by `(vrf, ip)` so overlapping RFC1918 ranges in different VRFs no longer false-positive; subnet rows now expose `vrf_name`/`vlan_ids` and summary returns `vrf_names`/`vrf_count`; `/api/ipam/address/{ip}?vrf=` prefers same-VRF subnet match and same-VRF conflict; `HostCreate`/`HostUpdate` accept VRF/VLAN; IPAM subnet table and duplicate panel show VRF/VLAN badges; device detail IPAM context surfaces VRF context. 6-test coverage (`test_ipam_vrf.py`).
  - [x] Next slice (phase H): IPAM-driven provisioning - added `ipam_pending_allocations` table (migration 0026) tracking pending → committed/released lifecycle with TTL expiry; new `db.allocate_next_ip` picks the first free IP considering inventory hosts, IPAM allocations, reservations, and active pending rows (VRF-isolated so two tenants can hold the same IP); `POST /api/ipam/allocate` returns a pending reservation with optional push to enabled external IPAM sources; `POST /api/ipam/allocate/{id}/commit` promotes to a permanent allocation in the built-in (or originating) IPAM source; `POST /api/ipam/allocate/{id}/release` rolls back a pending reservation; `GET /api/ipam/allocate/pending` lists pending/expired/released history; `db.expire_stale_pending_allocations` reaps expired rows. 8-test coverage (`test_ipam_allocate.py`).
  - [x] Next slice (phase I): historical IP allocation tracking - added `ipam_ip_history` (append-only per-IP assignment timeline) and `ipam_subnet_utilization` (time-series snapshots) tables (migration 0027); `record_ip_assignment` closes prior open rows and starts new lifespans, `record_ip_release` closes them; `find_ip_owner_at` answers "who had this IP on date X" via started_at/ended_at range matching; host CRUD (`add_host`/`update_host`/`remove_host`/`bulk_delete_hosts`) and `create_local_ipam_allocation`/`delete_ipam_allocation` auto-record history; `snapshot_subnet_utilization` computes total/used/reserved/pending/free and persists per-snapshot rows, `snapshot_all_subnet_utilization` scans all known prefixes and inventory-inferred subnets; new endpoints `GET /api/ipam/history/{address}`, `GET /api/ipam/history/{address}/at?when=`, `GET /api/ipam/history/host/{hostname}`, `GET /api/ipam/utilization`, `POST /api/ipam/utilization/snapshot`; VRF-isolated throughout; retention via `prune_ip_history`/`prune_subnet_utilization`. 11-test coverage (`test_ipam_history.py`).
  - [x] Next slice (phase J): IPAM reporting and exports - added three IPAM report types to the existing reporting pipeline: `ipam_utilization` (latest snapshot per subnet, threshold filter, sorted by utilization%), `ipam_forecast` (least-squares linear fit over per-subnet snapshot history projecting days-until-target with status critical/warning/ok/stable/exhausted/insufficient_data), and `ipam_history` (per-IP assignment timeline filterable by address/hostname/vrf/days with computed duration_hours); CSV exports at `/api/reports/export/ipam_utilization|ipam_forecast|ipam_history` plus tabular PDF exports at `/api/reports/export/ipam_utilization.pdf` and `/api/reports/export/ipam_forecast.pdf`; new `_render_tabular_pdf` helper for capacity-planning audiences; scheduled-report dispatch (existing `_report_scheduler_loop`) now persists CSV+PDF artifacts for IPAM reports automatically when `report_definitions` rows of type `ipam_utilization`/`ipam_forecast` reach their schedule. 10-test coverage (`test_ipam_reporting.py`).
- [ ] **Multi-user change awareness** - show which users are currently viewing or modifying the same device, editing the same playbook, or running changes against the same group; display presence indicators and optional lock-on-edit for playbooks and templates. *Why: two operators simultaneously pushing conflicting changes to the same device is a preventable outage. Presence awareness and optional locking prevent coordination failures without requiring formal change management overhead for every minor edit.*
- [ ] **Customizable alert notification sounds and browser notifications** - add per-severity browser notification support (desktop push notifications with permission prompt); configurable alert sounds for critical/warning/info; support "quiet hours" per user to suppress non-critical notifications during off-shift. *Why: a browser tab running Plexus should be able to wake up an operator who's looking at another screen. Browser notifications and alert sounds are table-stakes for any monitoring tool used in a NOC environment.*

---

## Integration & Extensibility

### Now - Ecosystem Connectors

- [ ] **Inbound webhook API for external triggers** - add authenticated webhook receiver endpoints that allow external systems to trigger Plexus actions (run playbook, start discovery scan, create alert, initiate backup); support ServiceNow, Jira, and generic JSON payloads with configurable field mapping; log all inbound triggers to audit trail. *Why: automation is bidirectional. Plexus needs to react to external events (approved change ticket → auto-deploy, security scanner finding → quarantine playbook, cloud autoscale event → update inventory) not just push notifications outward.*

### Next - Developer Platform

- [ ] **Terraform provider for Plexus resources** - publish a Terraform provider that manages Plexus inventory groups, devices, credentials, compliance profiles, alert rules, and dashboard configurations as infrastructure-as-code; support import of existing resources and plan/apply lifecycle. *Why: infrastructure-as-code teams manage everything through Terraform. If Plexus configuration requires manual UI clicks, it becomes the exception that doesn't fit into GitOps workflows and CI/CD pipelines.*
- [ ] **Multi-instance federation** - support multiple Plexus instances (per-region, per-site, or per-customer) with a federated overview layer; aggregate device counts, alert summaries, compliance scores, and SLA metrics across instances; support drill-down from federated view to individual instance; authenticate cross-instance communication via mutual TLS or API tokens. *Why: MSPs managing multiple customer networks and enterprises with regional NOCs need a single pane of glass without putting all devices in one database. Federation scales Plexus beyond single-site deployments while maintaining data isolation.*
  - [x] Initial foundation: federation peer CRUD API (register/edit/remove remote instances), peer connectivity testing, manual and background sync of aggregate data (devices, alerts, compliance, version), federated overview endpoint with cross-instance totals, encrypted API token storage, Federation UI page with overview cards and peer management table, DB migration (0014), and 13-test coverage.
- [ ] **Cloud network visibility (AWS/Azure/GCP)** - monitor cloud networking constructs (AWS VPC flow logs, Transit Gateway, Azure VNet peering, GCP Cloud Router) alongside on-premises infrastructure; pull cloud topology, security group rules, and traffic metrics via provider APIs; display hybrid topology showing on-prem ↔ cloud connectivity paths (VPN, Direct Connect, ExpressRoute). *Why: most enterprise networks are hybrid. Monitoring on-prem and cloud in separate tools creates visibility gaps at the boundary - exactly where problems occur during cloud migrations and hybrid application deployments.*
  - [x] Initial foundation: cloud account CRUD API + persisted cloud resource/connection/hybrid-link tables + sample discovery endpoint + new Cloud Visibility UI page with provider/account filters and hybrid topology snapshot tables.
  - [x] Next slice (phase A): provider SDK live collectors (AWS/Azure/GCP) with `auto` discovery fallback to sample mode, provider dependency capability hints in UI, and account validation endpoint/UI action before discovery.
  - [x] Next slice (phase B): add cloud flow-log and traffic-metric ingestion (AWS VPC Flow Logs, Azure NSG Flow Logs, GCP VPC Flow Logs) into Plexus metrics/events.
    - [x] Phase B slice 1: add cloud flow-log ingestion API (`/api/cloud/accounts/{id}/flow-logs/ingest`) with normalized/AWS/Azure/GCP payload support, cloud flow analytics endpoints (summary/top-talkers/timeline), and cloud_flow event emission.
    - [x] Phase B slice 2: add scheduled flow-log pullers (AWS CloudWatch Logs Insights, Azure Blob Storage NSG logs, GCP Cloud Logging) with per-account watermark cursors, configurable sync interval, background loop in app lifespan, and API endpoints for config/trigger/status.
    - [x] Phase B slice 3: complete Cloud Visibility frontend for flow telemetry with flow analytics cards/tables (summary/top-talkers/timeline), flow-sync configuration controls, manual pull actions, and per-account watermark cursor visibility.
    - [x] Phase B slice 4: add explicit cloud traffic-metric ingestion/storage (`/api/cloud/accounts/{id}/traffic-metrics/ingest`) with normalized/AWS/Azure/GCP payload support, cloud traffic metric analytics endpoints (summary/top-resources/timeline), persisted metric samples table, and cloud_traffic_metric event emission.
  - [ ] Next slice (phase C): add rule-level security visibility for cloud policies (AWS security group rules, Azure NSG rules, GCP firewall rules) with effective-policy views.
  - [ ] Next slice (phase D): expand topology coverage for route tables, gateways, interconnects, and peering/attachment relationships per provider.
  - [ ] Next slice (phase E): implement hybrid path modeling for on-prem ↔ cloud connectivity (VPN/Direct Connect/ExpressRoute) with inferred path hops.
  - [ ] Next slice (phase F): add scheduled cloud sync orchestration with rate-limit aware retries/backoff, stale-data detection, and sync health SLAs.
  - [ ] Next slice (phase G): harden cloud credential handling to enforce secret references, support rotation-safe auth patterns, and plug into external vault providers.
  - [ ] Next slice (phase H): add cloud-specific alerting and dashboards (tunnel/down events, route instability, denied-traffic spikes, cloud-edge health).
  - [ ] Next slice (phase I): production hardening for scale and operations (provider pagination robustness, large-account performance tests, and operator runbooks).

## Code Review Backlog (June 2026 Audit)

Findings from the full-codebase review (security items, MAC-tracking logic fixes, and credential-ownership enforcement already landed). Ordered by recommended sequence — batch 1 unblocks everything after it.

### Batch 3 - Frontend Shared Hooks (one hook per PR, mechanical migrations)

- [ ] **`useFormDraft<T>()`** - replaces the duplicated draft-seeding pattern in 11 files (Settings tabs, Jobs/Reports/Upgrades form modals, MacTracking).
- [ ] **`useFilteredList<T>()`** - replaces the duplicated search/filter `useMemo` pattern in 20+ list pages; standardizes case-insensitivity and debouncing.
- [ ] **`useTabbedPage<T>()`** - replaces the duplicated tab-state + URL-sync pattern in 20+ tabbed pages.
- [ ] **`<FormField>` accessibility wrapper** - ~400 `form-input` fields rely on placeholder text with no `<label>`/`aria-label`; wrapper enforces label association, migrate incrementally.
- [ ] **Decompose oversized components** - `Lab.tsx` (1,512 lines), `Topology.tsx` (1,344 lines / 24 useState hooks → useReducer), `Ipam.tsx` (1,213), `CampaignViewerModal.tsx` (1,064), `DiscoveryModal.tsx` (857, 13-useState state machine → useReducer).
- [ ] **Query-key factories per API file** - inconsistent TanStack Query key shapes make invalidation fragile.

### Batch 4 - Test & Tooling Structure

- [ ] **Expand `tools/coverage_gate.py`** beyond the single `netcontrol/app.py` rule - add the top untested route modules. Update 2026-07-07: `monitoring.py` (tests/test_monitoring*.py, test_sla_summary.py) and `jobs.py` (tests/test_jobs.py) now have coverage. `metrics_engine.py` now has `test_metrics_rate_calc.py` (rate calc + counter delta) and `test_batch_b_authz.py` (capacity-planning bound, vendor-OID admin gate); `admin.py` now has `test_admin_user_mgmt.py` (last-admin guard, role validation). Both still want broader coverage but are no longer at zero.
- [ ] **Shrink the `mypy.ini` `ignore_errors = True` list** (18 modules including app, database, auth, jobs, monitoring) - one module per PR.
- [ ] **Frontend coverage threshold in CI** - 5 test files for 180 components; any threshold forces improvement.

### Frontend Post-Migration Follow-Ups

Extracted from `docs/FRONTEND_MIGRATION.md` (archived 2026-07-06 after the
migration completed and the legacy files were deleted).

- [ ] **Playwright E2E suite** - never built (the plan's Phase 0.3 was skipped;
  the migration shipped on backend tests + Vitest only). Stand up Playwright
  against the React app for the critical flows: login, inventory group/host
  CRUD, playbook job launch + streamed output, topology view, monitoring
  dashboard, credential add/edit, compliance scan.
- [ ] **Consolidate AI drift across React pages** - audit for inconsistent
  patterns; the concrete known offenders are already tracked in "Batch 3 -
  Frontend Shared Hooks" above.
- [ ] **Track bundle size and page-load in CI** - migration targets were main
  bundle <1MB gzipped (currently ~465KB with ECharts) and TTI <2s on local
  network; neither is measured automatically yet.
- Frontend unit-test coverage threshold is already tracked in Batch 4.

### Maintenance follow-up

Detailed security findings and remediation tracking are maintained privately.
Their absence from this roadmap does not mean that every finding is resolved.

- [ ] **Chart-axis timestamp shift** - `InterfaceTab`/`DeviceDetail` feed raw
  naive-UTC strings into the time-series chart's `time:` field; the chart parses
  them internally as local time, so axis/hover labels are offset. Series are
  internally consistent (relative positions correct), so this is labels-only.
  Fix means normalizing at the chart boundary (or teaching the chart wrapper to
  parse backend timestamps) - touches many chart callers, so deferred.
- [ ] **Silent frontend mutation-failure feedback** - several destructive/bulk
  actions swallow errors with no UI feedback (Lab delete/destroy/remove, Drift
  bulk accept/resolve-all, CustomDashboards delete, ErrorTrending ack/resolve,
  BackupStatusPanel showing "never" on a query error, Cloud Flow/Traffic sync).
  Each needs an `onError`/rendered error state.
## UI Spacing & UX Audit (2026-11-09)

Static code audit of every page, the app shell, the shared components and
`netcontrol/static/css/style.css`. Nothing was viewed in a browser; items
marked *(verify in browser)* are derived from the CSS layout rules. Paths are
relative to `netcontrol/static/frontend/src/` unless they start with
`style.css`. Severity: **H** broken or unusable, **M** visibly inconsistent,
**L** polish.

Suggested order: Batch 1, then Batch 2 plus the `.main-content` min-width
item, then the modal and error-state items in Batches 4 and 5, then the
per-page **H** items.

### Batch 3 - Shared primitives built several ways

- [ ] **M: Reuse `CredentialSelect`** — the credential picker is hand-built five times with different labels (`pages/Inventory/SerialModal.tsx:93`, Configuration `RestoreBackupModal.tsx:48`, `RevertDriftModal.tsx:33`, `CaptureSnapshotModal.tsx:97`, `BackupPolicyModal.tsx:182`).

### Batch 6 - Accessibility

- [ ] **L: TabBar arrow-key navigation**; tabs and segmented controls jump on hover from the inherited button lift.

### Shell

- [ ] **M: Change Management header** — no page title, two help banners, sub-page h2 below the tabs (`pages/ChangeManagement/ChangeManagement.tsx:32`).
- [ ] **M: Page overlays sit under the sidebar** — `.main-content { z-index: 1 }` vs sidebar 100; hand-built dialogs must portal (use `Modal`).
- [ ] **L: Mobile shell** — hamburger covers the drawer brand, no Escape, `100vh` hides the user link.

### Dashboard

- [ ] **L: Dashboards list** — delete button nested inside a link (`CustomDashboards.tsx:78`); switcher duplicates Manage; time-range bar shown where nothing is time-based.
- [ ] **L: Panel modal** — metric is free text; width/height snap back when cleared (`PanelModal.tsx:143`).

### DeviceDetail

- [ ] **M: Doubled padding from the undefined `card-body`**; use the existing `.device-info-bar` (`DeviceDetail.tsx:171`).
- [ ] **M: Ack/Resolve buttons are ~20px, unguarded, and "Acked" stays clickable** (`ErrorTrendingTab.tsx:158`).
- [ ] **L: Interface up/down/admin counts rely on colour alone** (`DeviceDetail.tsx:240`).

### Topology

- [ ] **M: Use the shared loading, error and empty-state primitives; add a page header** (`Topology.tsx:2322`, `TopologyPage.tsx:24`).
- [ ] **M: Validation shown only as a red border** (`Topology.tsx:2250`, `SweepFilterFields.tsx:103`).
- [ ] **M: Detail panels** — long hostnames do not wrap; MerakiDetails filter has no label or "no matches" message (`NodeDetails.tsx:296`, `MerakiDetails.tsx:66`).
- [ ] **M: Changes and STP Events modals lose row tint** (invalid `var(--x)14`) and show error and empty together (`ChangesModal.tsx:71`, `:94`, `StpEventsModal.tsx:54`, `:78`).
- [ ] **M: Discovery progress modal** — no Stop button, stale title on error, log does not auto-scroll (`DiscoveryProgressModal.tsx:105`).
- [ ] **M: Map Sources** — all eight sample buttons show "Building…" at once; progress renders below the table; history has no limit (`SourcesModal.tsx:528`, `:609`).
- [ ] **L: `DETAIL_CELL_STYLE` overrides `.data-table` padding; "Download shown rows" is disabled only through `pointerEvents`** (`helpers.ts:212`, `Reachability.tsx:497`).

### FloorPlan

- [ ] **H: Pins cannot be inspected outside edit mode** — `pointer-events: none`, label is the first three letters of the hostname (`pages/FloorPlan/FloorCanvas.tsx:131`, `:246`).
- [ ] **M: Place mode says "All devices placed" while inventory loads; no error state or search** (`FloorPlan.tsx:482`).
- [ ] **M: No way to remove a pin or edit/delete a site** (`FloorPlan.tsx:64`).
- [ ] **M: Failed site load shows "No sites yet"; floor rows are ~22px** (`FloorPlan.tsx:188`, `:275`).
- [ ] **L: Status dots have no label or legend; "add one above" points the wrong way; modal buttons show no busy label** (`FloorPlan.tsx:229`, `:269`, `modals.tsx:317`).

### Settings

- [ ] **M: Success and error messages look different on every tab**; the boxed `.error` breaks layout inline (`UserModals.tsx:161`, `SystemTab.tsx:272`).
- [ ] **M: Users** — wall of feature badges per card; Create is disabled with no reason given; Access Groups show raw feature keys (`UsersTab.tsx:141`, `UserModals.tsx:115`, `AccessGroupsTab.tsx:107`).
- [ ] **L: "Job Retention" sits under Authentication; rate-limit and escalation fields lack help; NetFlow status badges hand-coloured; PEM boxes use a proportional font** (`AuthTab.tsx:117`, `:251`, `MonitoringTab.tsx:130`, `NetFlowTab.tsx:72`, `SiemTab.tsx:417`).
- [ ] **L: Consolidate duplicated Settings helpers** — status line (~8 copies), `SectionCard` (2), access-group checkbox grid (4), modal footer (2), SIEM/Notification advanced blocks.

### Audit (CIS)

- [ ] **H: Schedule and Mute dialogs are hand-built and render inside their card** — no Escape, no × (`pages/Audit/Audit.tsx:671`, `:957`). Rebuild on `components/Modal.tsx`.
- [ ] **H: Their inputs are unstyled** (`Audit.tsx:697`, `:722`, `:1027`, `:1037`).
- [ ] **M: Clicking label text changes the selection** — button rows wrapped in `<label>` (`Audit.tsx:705`, `:1001`).
- [ ] **M: Findings open at the bottom of the page with no scroll** (`Audit.tsx:121`, `:192`).
- [ ] **M: Filter chips are unstyled and ~20px tall** (`Audit.tsx:398`).
- [ ] **L: No feedback after Run now or Mute; Host column shows a numeric id** (`Audit.tsx:569`, `:883`).

### Federation, Maintenance Windows, Network Tools

- [ ] **M: Federation table overflows at 1024** — seven columns with an unbounded URL (`pages/Federation/Federation.tsx:219`).
- [ ] **M: Federation row actions** — busy state shows "…", test result uses a blocking alert, Sync gives no confirmation (`Federation.tsx:293`).
- [ ] **L: Federation stacks three banners before content** (`Federation.tsx:39`).
- [ ] **M: MAC Tracking toolbars reuse `page-header`**, spreading controls full width (`pages/NetworkTools/MacTracking.tsx:212`, `:362`, `:548`).
- [ ] **M: MAC Tracking badges and stat tiles are unstyled** (`MacTracking.tsx:641`, `:772`, `:828`).

### Inventory

- [ ] **M: Whole group card is draggable**, so selecting a hostname drags the card (`pages/Inventory/Inventory.tsx:562`).
- [ ] **M: Bulk selection has no count or Clear; the buttons shift the toolbar** (`Inventory.tsx:707`).
- [ ] **M: Discovery modal** — device type is free text; "Onboard Selected" shows no count (`DiscoveryModal.tsx:712`, `:808`).
- [ ] **M: SNMP profiles** — v3 fields shown for v2c; community string in plain text (`SnmpProfilesModal.tsx:64`, `:324`).
- [ ] **L: Compact mode barely changes density** (`Inventory.tsx:574`).
- [ ] **L: Help text points to "Settings → Credentials", which does not exist** (`SnmpProfilesModal.tsx:403`, `SerialModal.tsx:88`).

### Configuration

- [ ] **H: Restore result dumps a unified diff into an alert as one paragraph**; the confirm button is primary, not danger (`pages/Configuration/RestoreBackupModal.tsx:29`, `:75`).

### IPAM

- [ ] **H: Right column clamps to 320px but holds 5-7 column tables with no scroll wrapper** *(verify in browser)* (`pages/Ipam/Ipam.tsx:235`, `:1060`, `:1228`, `:1367`).
- [ ] **L: 11 stat cards before content; permanent five-paragraph notes card** (`Ipam.tsx:99`, `:553`).

### Jobs

- [x] **M: Tabs say Tasks/Instructions, content says Playbook/Template** (`pages/Jobs/LaunchJobModal.tsx:138`, `PlaybooksTab.tsx:46`, `TemplatesTab.tsx:54`).
- [x] **M: Launch target picker has no search, count or clear** (`LaunchJobModal.tsx:152`).
- [x] **M: Credentials are always-open inline forms; Save appears on change and shifts the layout** (`CredentialsList.tsx:69`).
- [x] **L: Job list silently capped at 100; Copy gives no feedback; output modal ignores the `.job-output` class** (`JobsTab.tsx:29`, `JobOutputModal.tsx:175`, `:199`).
- [x] **L: Credentials help mentions an Inventory control that does not exist** (`Jobs.tsx:42`).

### Upgrades and Software

- [ ] **L: Software side column lists are uncapped; empty actions header; version spread marks "behind" by colour only** (`Software.tsx:420`, `:501`, `:547`).
- [ ] **M: Campaign viewer** — nested scrollbars, "Sel" header with no select-all, raw WebSocket state text (`CampaignViewerModal.tsx:1027`, `:1138`).
- [ ] **M: Images table has no overflow wrapper; truncated campaign names have no tooltip** (`ImagesTab.tsx:73`, `CampaignsTab.tsx:158`).
- [ ] **L: Campaign form error sits at the bottom of a tall 1600px modal; host checkboxes are tightly packed** (`CampaignFormModal.tsx:443`, `:562`).

### Compliance, Deployments, RiskAnalysis, Reports

- [ ] **H: Deployment approval comment field is unstyled** (`pages/Deployments/DeploymentDetailModal.tsx:402`).
- [x] **M: Deployment status shown three ways with raw tokens** (`Deployments.tsx:338`, `DeploymentDetailModal.tsx:159`).
- [x] **M: Deployment detail tables use inline padding; proposed commands are collapsed beside Execute** (`DeploymentDetailModal.tsx:259`, `:473`).
- [x] **M: RiskAnalysis run result shown in a red Confirm dialog with line breaks lost** (`pages/RiskAnalysis/RiskAnalysis.tsx:146`).
- [x] **L: RiskAnalysis predicted diff is collapsed and uncoloured** (`AnalysisDetailModal.tsx:272`).
- [ ] **M: Reports action cells use `display: flex` on `<td>`** (`pages/Reports/HistoryTab.tsx:63`, `BillingTab.tsx:194`).
- [x] **M: Reports show raw JSON keys as headers, raw type names and sizes in bytes** (`GenerateReportTab.tsx:164`, `HistoryTab.tsx:59`, `ArtifactsModal.tsx:43`).
- [x] **L: Circuit create and edit forms differ** (`CircuitFormModal.tsx:95`, `:186`).
- [x] **L: Code and JSON boxes use a proportional font while prose fields get monospace** (`Compliance/ProfileModals.tsx:410`, `RiskAnalysis/NewAnalysisModal.tsx:149`).
- [ ] **L: Number fields snap back to a default when cleared** (`Compliance/ProfileModals.tsx:305`, `Software/SettingsModal.tsx:81`, `Reports/GenerateReportTab.tsx:86`).

## Performance Audit (2026-11-25)

Static code audit of the database layer, background pollers, HTTP request
path, frontend and deploy config, aimed at a more responsive UI and lower CPU,
memory and disk use. Nothing was profiled live and no `EXPLAIN` was run;
timings are micro-benchmarks from a Windows dev box, so read them as ratios.
Backend paths are repo-relative; frontend paths are relative to
`netcontrol/static/frontend/src/`. Each item is tagged impact (**H**, **M**,
**L**) and effort in brackets (S, M, L).

Root cause behind most items: the app is one uvicorn process with one event
loop (`templates/run.py:195`), and `deploy/DEPLOYMENT.md` ("Scheduling and
scale") rules out extra workers. Pollers, listeners and HTTP requests share
that loop and one asyncpg pool, so synchronous work in an `async def` stalls
every user.

Suggested order: Batch 1 (small, low-risk), then Batch 2 (event-loop stalls
and hot queries), then Batch 3 (structural). Not covered by the audit:
`netcontrol/routes/upgrades.py`, `netcontrol/drivers/`, the sync adapters,
most of `admin.py` and `state.py`, and the Cato, FMC, Panorama and Appgate
collectors beyond client creation; the largest `routes/db` modules were
sampled, not read in full.

### Batch 1 - Small, low-risk fixes

- [x] **H [S]: Add the missing indexes** - one migration: `availability_transitions(poll_id)` (its `ON DELETE SET NULL` makes poll retention a sequential scan per deleted poll, `routes/database.py:1048-1060`); partial indexes on `monitoring_alerts(dedup_key)` and `(host_id, metric)` `WHERE acknowledged = 0` (`routes/db/monitoring.py:403-406`, `:570-613`); `mac_tracking_history(host_id, mac_address, id)` and `(seen_at)` (`routes/db/mac_tracking.py:318-326`, `:638-641`); `route_snapshots(host_id, id)` (`routes/db/monitoring.py:668-705`). Drop `idx_flow_src` and `idx_flow_dst`, which no query uses (`routes/database.py:1381-1382`). *Done 2026-11: migration 0142 (also in `SCHEMA`), plus `config_backups(host_id, id)` for the newest-backup read; `idx_flow_src` and `idx_flow_dst` dropped.*
- [x] **H [S]: Size the DB pool for the app's own concurrency** - `max_size=10` with no acquire timeout (`routes/database.py:2803-2805`, `:2861`) is shared by 16 concurrent host polls (`netcontrol/routes/state.py:244`), the collectors and every HTTP request, so the UI queues behind a poll cycle. Make it configurable (about `poll_concurrency + 10`), add an acquire timeout, raise `statement_cache_size`. *Done 2026-11: `APP_DB_POOL_MAX` (default 30, clamped 1-80), `APP_DB_POOL_MIN`, `APP_DB_POOL_ACQUIRE_TIMEOUT` (30 s) and `APP_DB_STATEMENT_CACHE_SIZE` (500).*
- [x] **H [S]: Quadratic interface join in every poll** - each ifIndex scans seven whole walk dicts with `endswith` (`netcontrol/routes/monitoring.py:465-600`): 146 ms at 500 interfaces, 1.3 s at 1,500, on the loop. Key each table by index once, as `netcontrol/routes/mac_tracking.py:405-415` does. *Done 2026-11: columns are keyed once with `snmp.by_last_index`; the topology neighbour poll had the same scan and uses it too.*
- [x] **H [S]: Startup waits for a full discovery scan, then repeats it** - `lifespan` awaits `_run_discovery_sync_once()` (`netcontrol/app.py:1744`) and the loop runs it again before its first sleep (`netcontrol/routes/inventory.py:1365-1368`). Drop the awaited call or sleep first. *Done 2026-11: the awaited call is gone; the sync loop runs the first scan in the background.*
- [x] **H [S]: "Latest poll per host" scans the whole polls table** - `MAX(id) ... GROUP BY host_id` over 30 days of polls, four passes in the summary (`routes/db/monitoring.py:196-201`, `:274-345`). Use `CROSS JOIN LATERAL ... ORDER BY id DESC LIMIT 1` per host on the existing `(host_id, id DESC)` index. Same pattern at lower volume in `routes/db/topology.py:2291`, `:3079`, `:3123`. *Done 2026-11: shared `routes/db/latest_rows.latest_row_lateral`; the summary is two queries instead of four; backups and compliance results read the same way.*
- [x] **H [S]: Non-admin requests resolve the object scope twice** - `_get_user_features` computes `scope_for_user` and discards it (`netcontrol/routes/auth.py:1367-1383`); `request_scope` then rebuilds it (`netcontrol/object_scope.py:412-434`). Store it on `request.state.object_scope`. Fold the one-subtree-query-per-grant loops into a single CTE by extending `GROUP_SUBTREE_SQL` (`routes/db/users.py:601-609`, `routes/db/dynamic_groups.py:161`, `routes/db/inventory.py:331`). *Done 2026-11: `object_scope.scope_for_request_user` reuses the scope within one request (same session and user row only, never across requests); `group_subtrees_sql` reads every grant's subtree in one query.*
- [x] **H [S-M]: Move compression and static files out of Python** - `GZipMiddleware` runs at level 9 on every response, static assets included (`netcontrol/app.py:2103`); nginx has no `gzip`, no HTTP/2 and `proxy_buffering off` on all of `location /` (`deploy/nginx.conf:41`, `:138-153`); `/static` sends no `Cache-Control` (`netcontrol/app.py:3082`). Set `compresslevel=5`, add `http2 on;` and `gzip`, serve `/assets` and `/static` from nginx, keep buffering off only on the SSE and `/ws/` locations. *Done 2026-11: gzip level 5; `/static` revalidates (`no-cache`); nginx has `http2 on`, gzip and buffering, with streams sent `X-Accel-Buffering: no`. Serving static files from nginx is in the follow-ups below.*
- [x] **H [S]: Frontend startup waterfall** - nothing below `<AppBackground/>` renders until `/api/auth/status` returns (`App.tsx:132`), so the route chunk and its data wait a full round trip. Start the page loader and the auth query in parallel from `main.tsx` (`lib/pageLoaders.ts` already maps paths to pages). *Done 2026-11: `lib/startupPreload.ts` starts the auth query and the route chunk before the first render; `prefetchRoute` also resolves deep links.*
- [x] **M [S]: Dynamic groups list reads the host table once per group** - `resolve_hosts` calls `db.get_all_hosts()` per group (`netcontrol/routes/dynamic_groups.py:101-108`, `netcontrol/dynamic_groups.py:362-371`). Read once and pass `hosts=`, as `netcontrol/graphql_api/context.py:249` does. *Done 2026-11: one `get_all_hosts()` for the whole list.*
- [x] **M [S]: `/api/reports/runs` returns every run's full `result_json`** - `SELECT *` (`routes/db/reporting.py:260-272`, `netcontrol/routes/reporting.py:205-214`); the SPA never reads it from the list. Select metadata columns only. *Done 2026-11: the list selects every column but `result_json`; the run detail keeps it.*
- [x] **M [S]: Cloud resources send their metadata twice** - serializers keep `metadata_json` beside the parsed object, the four snapshot reads run in sequence and nothing is cached (`netcontrol/routes/cloud_visibility.py:300-321`, `:1988-2114`). Pop the raw string, `gather` the reads, add a short TTL cache. *Done 2026-11: one `_with_metadata` serializer drops the raw string; the unscoped topology payload is cached for 20 s and cleared on account and discovery writes. The `gather` is in the follow-ups below.*
- [x] **M [S]: Tune the Postgres container** - 2 GB limit but stock settings, so `shared_buffers` is 128 MB (`docker-compose.yml:109-131`). Set `shared_buffers`, `effective_cache_size`, `work_mem` and `max_wal_size` via `command:` and document them in `.env.example`. *Done 2026-11: `command:` settings sized for the 2 GB limit, each overridable with a `POSTGRES_*` variable (`.env.example`, `deploy/DEPLOYMENT.md`).*
- [x] **M [S]: Retention deletes bypass `chunked_delete`** - about ten single-statement deletes (`routes/db/monitoring.py:246`, `:627`, `:720`, `:1723`; `routes/db/mac_tracking.py:620`, `:639`; `routes/db/topology.py:800`, `:2623`, `:3033`; `routes/db/topology_availability.py:1203-1210`). Reuse `_dbcore.chunked_delete` (`routes/database.py:2870`). *Done 2026-11: the listed deletes plus MAC table cleanup, config snapshots, drift events, report runs and the two IPAM prunes; keep-newest rules are per-host `EXISTS` probes.*
- [x] **M [S]: Tables that are never pruned** - `availability_transitions`; `ipam_ip_history` (`prune_ip_history`, `routes/db/ipam.py:2263`, has no caller); `flow_summaries` (written hourly at `routes/db/flows.py:243`, never read, and `summary_retention_days` is never applied). Add all three to the hourly retention pass. *Done 2026-11: transitions at `sla_retention_days` (the newest old row per entity is kept), closed IP history at 365 days, flow summaries at `summary_retention_days`; see `DATA_RETENTION.md`.*
- [x] **M [S]: Cache the SQL dialect translation** - the `?` to `$N` rewrite and datetime regexes run on every execute, about 51 µs each (`routes/database.py:2671-2672`). Put `lru_cache` on a pure translate function and keep only parameter coercion per call. *Done 2026-11: `_plan_statement` and `_plan_executemany` (`lru_cache`, 4,096 entries); parameter coercion stays per call.*
- [x] **M [S]: Ansible events are read from disk on the loop** - `list(runner.events)` (`routes/ansible_runner_backend.py:366`). Wrap in `asyncio.to_thread`. *Done 2026-11: the event read, the run directory setup and its removal run in a thread.*
- [x] **M [S]: Syslog/trap batches run in one synchronous pass** - up to 10,000 events with no yield (`netcontrol/routes/metrics_engine.py:1247-1257`, `:1393-1424`). Yield every N rows as `replay_stored` does (`netcontrol/syslog_rules.py:2616`), and try `listener_sources.inventory_host_id` before the per-IP DB lookup (`metrics_engine.py:1206-1226`). *Done 2026-11: the writer yields every 1,000 rows, the rule engines get 1,000-row slices, and a source is resolved from `listener_sources` before the database.*
- [x] **M [S]: Always-mounted rule modal fetches and polls while closed** - `RuleFormModal` renders unconditionally (`pages/Monitoring/RulesTab.tsx:169`) and runs `useInventoryGroupsFull(true)` plus a second 15 s notification-channel poller (`:85`, `:186`). Render only when open and pass `useNotificationChannels(true, false)`. *Done 2026-11: the rule and SLA target forms mount only while open; the suppression form's inventory query waits for the open.*
- [x] **M [S]: Cloud Visibility topology tab renders every row and repolls each minute** - unbounded `.map` over resources, connections and routes (`pages/CloudVisibility/TopologyTab.tsx:354-482`), 60 s refetch of the full payload (`api/cloud.ts:252`). Use `useShowMore`, stable keys and a longer interval. *Done 2026-11: `useShowMore` on resources, links, hybrid links and route paths, rows keyed by id, 5-minute poll with refetch on focus.*
- [x] **M [S]: Astral background is a 7036x3550 image** - `netcontrol/static/img/space-scene.avif`, 2.4 MB and about 100 MB decoded. Re-encode at about 2560 px wide. *Done 2026-11: now 2560x1292, 350 KB.*
- [x] **L [S]: Flow flush tasks have no cap** - each decoded batch spawns `_flush_buffer` (`netcontrol/routes/flow_collector.py:838-859`). Allow one flush in flight and cap buffered rows. *Done 2026-11: one flush in flight that drains the buffer; `FLOW_BUFFER_MAX` (50,000) with a `dropped_buffer` counter on `/api/flows/status`.*
- [ ] **L [S]: Batch 1 follow-ups** - serve `/assets` and `/static` from nginx (needs a shared volume or an image change); `RulesTab` reads the notification channels once and does not refetch them on focus (needs `api/settings.ts`); `ipam_subnet_utilization` has no index on `captured_at` alone, and `prune_subnet_utilization` and `prune_ip_history` compare an ISO cutoff (with a `T`) against stored text, so the cutoff day goes early. *Done 2026-11-29: the four reads of `get_cloud_topology_snapshot` run at once (226 ms to 166 ms on the test fleet); `prune_subnet_utilization` runs in the hourly monitoring retention pass (365 days); the Monitoring Rules, SLA Targets and Suppressions forms and `Compliance/RunScanModal.tsx` read one host list (`api/inventory.ts` `useHostOptions`); `RulesTab` no longer polls the channels; `indexConnectionsByUid` in `pages/CloudVisibility/helpers.ts`.*

### Batch 2 - Event-loop stalls and hot queries

- [x] **H [M]: New `SnmpEngine()` for every SNMP walk** - about 90 ms of synchronous CPU each, 20-30 walks per host per poll (`netcontrol/routes/snmp.py:831-834`, `:923-925`, `:595`; callers `netcontrol/routes/monitoring.py:334-356`, `netcontrol/health_checks.py:302`, `netcontrol/routes/mac_tracking.py:362-376`). Create one engine per host per poll and pass it through the existing `engine=` parameter, as the UPS path does; resolve secrets and the transport target once per host. Do not share one engine across devices. *Done 2026-11: one engine per host poll and per MAC/ARP or interface-inventory collection (`snmp.device_snmp_engine`), with secrets and the transport target resolved once; an APC UPS is still asked one request at a time. 20 walks over one engine against a loopback agent: 7.2 s to 4.6 s (v2c), 9.9 s to 5.2 s (v3).*
- [x] **H [S-M]: 766 of 1,088 handlers take FastAPI's slow JSON path** - no return annotation means `jsonable_encoder` plus stdlib `json` (237 ms against 14 ms on a 2.2 MB list). Add `-> dict` / `-> list[dict]` to the hot handlers first (`netcontrol/routes/inventory.py:1665`, `topology.py:1483`, `cloud_visibility.py:2116`, `metrics_engine.py:1777`, `mac_tracking.py:1109`, `netcontrol/app.py:2556`). Do not set a global `default_response_class`; it turns the fast path off. *Done 2026-11: the six handlers carry `-> dict` / `-> list[dict]`; `tests/test_hot_handler_json_path.py` fails if one loses it or gains a response class. The other handlers are in the follow-ups below.*
- [x] **H [M]: Path trace, subnets and deep search load every host's config text per call** - `_inventory_forwarding` pulls full config and route text only to build cache keys, parses misses on the loop, and clears the whole cache at 5,000 entries (`netcontrol/routes/meraki_topology.py:2187-2232`). Fetch ids for the keys, load text only for misses, parse in `to_thread`, evict per host. *Done 2026-11: only capture and backup ids are read per call; text is read and parsed (in a thread) for hosts whose key changed; the cache is per host in a `BoundedDict`.*
- [x] **H [S-M]: Topology build does a linear subnet scan per node behind one lock** - 995 ms at 1,000 nodes x 3,000 subnets (`netcontrol/routes/topology.py:1494-1585`, `:197-221`). Build a longest-prefix index once, lock per cache key or build in a thread. Longest-prefix matching is already duplicated at `netcontrol/routes/ipam.py:319`, `netcontrol/ipam_model.py:143`, `netcontrol/integrations/pathtrace/engine.py:849` and `netcontrol/integrations/meraki/vpn_reach.py:88`; consolidate into one helper. *Done 2026-11: `netcontrol/prefix_index.PrefixIndex` (822 ms to 64 ms at 1,000 nodes x 3,000 subnets), one build lock per cache key; the IPAM lookup, IPAM aggregates and both Meraki VPN checks use the same helper. The path tracer's `_holders` is in the follow-ups below.*
- [x] **H [M]: New SSH session to every host on every poll** - VPN and route summary over netmiko each 300 s (`netcontrol/routes/monitoring.py:643-723`). Give the CLI part its own slower cadence, as `route_full_interval_seconds` does. *Done 2026-11: new setting `cli_poll_interval_seconds` (default 900); the polls between carry the last VPN and route values. A host whose SNMP did not answer, a failed read and a manual poll read the CLI at once.*
- [x] **H [S-M]: N+1 queries in availability and port utilization** - three queries per host (`routes/db/metrics.py:1551-1665`) and three full sample fetches per interface (`:1760-1820`). Use `DISTINCT ON` and `percentile_disc` in single queries; `get_outage_history` (`:1710`) has the shape to reuse. *Done 2026-11: the availability summary is two queries and the utilization summary one `GROUP BY` with a nearest-rank p95 in SQL.*
- [x] **M [S-M]: Config diffs run on the loop** - the hourly drift check re-diffs unchanged configs (`netcontrol/routes/config_drift.py:738-760`, `:414-433`), about 1 s at 30k lines. Skip when the baseline and snapshot ids are unchanged, and give `_compute_config_diff` one thread wrapper in `netcontrol/routes/shared.py:829` for all its callers. *Done 2026-11: `shared.compute_config_diff_async` for every caller; the drift check reuses a host's diff while the baseline and snapshot ids and text digests are unchanged.*
- [x] **M [M]: New TLS context and client per outbound request** - `send_request` builds a transport and client each call (`netcontrol/routes/outbound_http.py:86`, `:199-205`); SIEM sinks reconnect per event (`netcontrol/routes/siem_forwarder.py:470-549`); new clients per Meraki org and per OPNsense poll (`netcontrol/routes/meraki_alerts.py:339-372`, `netcontrol/routes/opnsense_health.py:186`). Cache `SSLContext`s and reuse the client-cache pattern in `netcontrol/integrations/cisco_fdm/collector.py:34-99`. *Done 2026-11: TLS contexts are cached per bundle (`outbound_http.cached_ssl_context`); `send_request` shares a connection pool per host, port, approved addresses and TLS context and still guards and pins every request; TCP/TLS SIEM sinks keep one stream per sink; Meraki alert and OPNsense poll clients are cached per source (`netcontrol/client_cache.py`).*
- [x] **M [S-M]: Long blocking work shares the default executor with login hashing** - SSH polls, whole Ansible runs and the CloudWatch Insights wait all use the 32-thread pool (`netcontrol/app.py:1757-1762`). Give long work dedicated executors, following `netcontrol/routes/flow_collector.py:87`. *Done 2026-11: `netcontrol/executors.run_long_blocking` with `ssh`, `ansible` and `cloud` pools, used by the SSH poll, Ansible runs and the CloudWatch Insights wait.*
- [x] **M [M]: Cloud pullers build SDK clients on the loop every cycle** - `session.client(...)`, new sessions and lazy SDK imports (`netcontrol/routes/cloud_flow_pullers.py:151-205`, `netcontrol/routes/cloud_metric_pullers.py:172`). Create clients in the thread, cache sessions, and merge the duplicated `_build_boto3_session` / `_boto3_client_config` helpers. *Done 2026-11: `netcontrol/cloud_sdk.py` holds the one session builder and client config; sessions and clients are built in threads, cached per puller and account, and rebuilt on a credential change or after 45 minutes.*
- [x] **M [M]: Topology discovery follow-up runs one host at a time** - (`netcontrol/routes/topology.py:1136-1206`). Run the per-host block under `state.device_op_semaphore()`. *Done 2026-11: `_discovery_follow_up` per host under `state.device_op_semaphore()`, each host catching its own errors.*
- [x] **M [S each]: Row-at-a-time writes in loops** - DHCP leases (`routes/db/ipam.py:2991-3039`), interface addresses (`routes/db/network_objects.py:804-828`), graph templates with a commit per row (`routes/db/graphs.py:604-658`), `upsert_snmp_data_source` per interface (`routes/db/graphs.py:1475-1530`), bulk MAC acknowledge (`routes/db/mac_tracking.py:590-605`). Use `executemany` or set-based statements. *Done 2026-11: `executemany` for DHCP snapshots and interface addresses, one `unnest` insert for graph templates (now all-or-nothing), bulk `upsert_snmp_data_sources`, one `UPDATE ... RETURNING` for the MAC acknowledge.*
- [x] **M [S-M]: Metric rollups aggregate in Python** - raw samples fetched and percentiled per metric (`routes/db/metrics.py:294-311`, `netcontrol/routes/metrics_engine.py:768-799`). Do it in one `INSERT ... SELECT` with `percentile_cont`, following `_SLA_HOURLY_ROLLUP_SQL` (`routes/db/monitoring.py:1631`). *Done 2026-11: `rollup_metric_samples` is one `INSERT ... SELECT` with `percentile_cont(0.95)`, skipping periods already rolled up.*
- [x] **M [S-M]: CPU-heavy work inline in handlers** - bulk config zip with a query and decrypt per row (`netcontrol/routes/config_backups.py:488-510`), report rendering (`netcontrol/routes/reporting.py:1188-1260`), CSV/YAML export (`netcontrol/routes/inventory.py:1734-1761`). Move to `to_thread` and add a bulk backup read. *Done 2026-11: the bulk zip reads 100 backups per query (`get_config_backup_downloads`, group scope applied again) and decrypts and deflates in a thread; report CSV, PDF, SVG and draw.io renders and the inventory CSV/YAML export run in `to_thread`.*
- [x] **M [M]: `/api/software/overview` runs about 11 sequential queries uncached** - (`netcontrol/routes/software.py:655-722`). `gather` the independent reads and cache the unscoped payload. *Done 2026-11: the reads run in one `gather`; the unrestricted payload is cached for 20 s and dropped on every software, advisory and lifecycle write.*
- [x] **M [M]: Interface tab gets raw samples capped at 2,000 rows** - no downsampling (`routes/db/metrics.py:426-451`, `netcontrol/routes/metrics_engine.py:2063`), sorted on the main thread (`pages/DeviceDetail/InterfaceTab.tsx:61-95`). On a 48-port switch the 7 d and 30 d charts show only the last few hours, so this is a correctness bug too. Bucket on the server. *Done 2026-11: the endpoint buckets on the server (raw for 1h/6h, 5 min for 24h, 30 min for 7d, 2 h for 30d), orders by interface then time, and returns `latest` per interface.*
- [x] **M [M]: Queries never cancel on navigation** - only one `queryFn` passes the abort signal (`api/client.ts:132`). Add a shared helper that forwards `signal` and convert the query hooks. *Done 2026-11: all 361 `queryFn`s forward `signal`; `api/querySignal.test.ts` scans the source for one that does not.*
- [x] **M [M]: Live log views copy and re-render the whole buffer per message** - (`pages/Jobs/JobOutputModal.tsx:94-104`, `components/JobStreamModal.tsx:90` which is unbounded, `pages/Monitoring/pollNowStore.ts:133`). One shared buffered-log hook with per-frame batching and a capped ring buffer. *Done 2026-11: `lib/logBuffer.ts` (5,000-line ring, one publish per frame) behind the job output, job stream and poll-now views, with a notice when earlier lines were dropped.*
- [x] **M [S-M]: Inventory search re-sorts every group per keystroke** - no debounce and an unmemoised sort (`pages/Inventory/Inventory.tsx:376`, `:716`). Use `lib/useDebouncedValue.ts`, memoise the sort and `memo` `GroupCard`. *Done 2026-11: the filter is debounced, the sort memoised and `GroupCard` is a `memo` with stable callbacks.*
- [ ] **L [S]: Batch 2 follow-ups** - return annotations on the remaining handlers (check each payload for `Decimal` and `datetime` values first: `/api/flows/*`, `/api/cloud/flow-logs/*` and `/api/cloud/traffic-metrics/*` have `SUM` aggregates, `/api/ipam/overview` is built in Python); SNMP paths that still take more than one engine per device: the discovery probe and the sync's interface-IP walk (two per device: they run in different phases, the walk once per deduplicated device after the whole scan, and in `/discovery/onboard` with no probe; sharing needs the walk inside the probe under the sync's confirmed-address rule, or engines held from probe to sync and bounded so a 4096-address scan cannot hold one socket per responder; `_snmp_get`, `_probe_discovery_target_snmp` and `_collect_interface_ips` take `engine=` already; the post-job reprobe in `jobs.py` is the same case), and the topology neighbour walk plus its follow-up (two per host: all of a group's walks end before the follow-ups); the monitoring poll creates and closes its engine by hand (`monitoring.py:310`, correct but not `device_snmp_engine`); a host with inferred topology has its MAC/ARP and data-source collections run twice per scheduled run (`_apply_inferred_topology`, then `_discovery_follow_up`); the engine build itself is 90 to 150 ms and has to stay on the loop thread (pysnmp's MIB loading changes `sys.argv` and `sys.modules`); add `netcontrol/prefix_index.py` to `pathtrace/offline.MODULES` and use it in `engine._holders` (check the bundled Pyodide runs Python 3.12 syntax); `get_interface_utilization_summary` stays on raw rows (nearest-rank p95, and averages filtered to samples with an inbound rate, which need per-bucket filtered aggregates in `interface_ts_rollups`), as do `query_interface_ts_multi` and `graph_export._fetch_metric_data` (they return samples; the latter still runs its own SQL in the route module); nearest-rank p95 is written three ways (`billing.calculate_95th_percentile`, `get_port_detail_ts`, `_nearest_rank_p95_sql`; a test now holds the first and the last equal); `cloud_collectors._collect_aws` keeps a third copy of the boto3 session and assume-role code, and the pullers still duplicate `_parse_auth_config`, `_parse_regions`, `_resolve_regions` and the cursor helpers; `flow_collector._decode_executor` could move to `netcontrol/executors.py`; `pages/Upgrades/CampaignViewerModal.tsx` keeps its own WebSocket setup beside `lib/useJobSocket.ts`; still on the loop: the `lab_drift` twin / production compare masking (`netcontrol/routes/lab_drift.py:152-155`, config-sized); `shared.opnsense_drift_form_async` and `redact_config_text_async` always take a thread and could use `config_visibility.mask_off_loop` and its size threshold; `config_backups._search_rows_to_mask` repeats `config_visibility.raw_hosts`. *Done 2026-11-29: return annotations on 15 more list handlers (backups, compliance, MAC tracking, cloud resources, drift events, DHCP leases, subnet utilization, vendor alerts, interface error events), each body checked against the encoder's; one SNMP engine per request in the hardware read, the neighbour walk, data-source discovery, the device identity read and STP discovery (engine builds per request 21, 15 and 10 down to 1; longest loop stall 2.7 s to 0.14 s); `interface_ts_rollups` (migration 0146) behind the 7 d and 30 d interface charts (329 ms to 136 ms and 752 ms to 249 ms on 4 hosts x 48 ports); `lib/useJobSocket.ts` behind `JobOutputModal` and `JobStreamModal`; `_insert_vrfs` is one statement; backup diff and detail masking, the report run CSV parse and the lab and risk change simulation run in threads (the simulation also lowercases each line once: 1.1 s to 0.24 s at 30,000 lines and 101 `no` commands); batch 5: one SNMP engine for the topology follow-up's three collectors and for the inferred-topology refresh's two (4 to 2 engines per host per scheduled run, 6 to 3 with inferred topology; the SNMP test and the monitoring poll were already one engine); `mask_config_rows`, `mask_config_record`, the baseline save path, the drift events summaries, lab twin masking and the backup search masking run through `config_visibility.mask_off_loop` (a thread from 8 KB of text; longest loop stall 4.5 s to 0.05 s on 20 events with 8,000-line diffs); `interface_ts_rollups` behind `get_top_interfaces_by_bandwidth` and `generate_interface_report_data` for a window covered for more than a day (30 d ranking 1.07 s to 0.34 s, 30 d report 0.97 s to 0.24 s on 300 interfaces; the stitching is one helper, `_interface_parts_sql`); `cli_poll_interval_seconds` and `route_full_interval_seconds` are on the Settings form.*

### Batch 3 - Structural

- [x] **H [S-M, medium risk]: Every statement in a write transaction gets its own savepoint** - a single INSERT costs about six round trips: BEGIN, SAVEPOINT, INSERT, RELEASE, COMMIT, pool reset (`routes/database.py:2637-2658`). Skip the savepoint for the first statement of a fresh transaction and for plain SELECTs; trim the pool reset query. `add_audit_event` adds an advisory lock under a process-wide lock on top (`routes/db/audit.py:213-249`). *Done 2026-11: the first statement of a fresh transaction runs without a savepoint, later ones reuse one (`RELEASE` and `SAVEPOINT` in one round trip), and a pooled connection skips the reset query unless a statement changed session state; a single INSERT takes 3 round trips (was 6), a read 1 (was 2), `add_audit_event` 5 (was 9, the advisory lock is transaction-scoped inside `atomic()`). Not done: a SELECT inside an open transaction still gets a savepoint (`tests/test_db_savepoint_elision.py`).*
- [x] **H [M]: Cache user, features and scope across requests** - non-admin requests still cost 5 to 20+ round trips before the handler. Short TTL cache keyed by user and session epoch, invalidated on every permission, membership, grant and group-tree write; reuse `netcontrol/bounded_map.BoundedDict` or `netcontrol/secrets_providers/base.TTLCache`. Authorization risk: a write path that misses the invalidation serves a revoked permission until the TTL ends. *Done 2026-11: `netcontrol/authz_cache.py` keeps the user row, features and scope grants for `APP_AUTHZ_CACHE_TTL` seconds (default 20, `0` off); every `routes/db` writer of the user, membership, access-group, scope-rule and inventory-group tables drops it after its commit, and a test fails when a new writer of those tables does not. A scoped user's request reads nothing before its handler on a hit (was 7 statements). Scope reach (hosts, tenants, sites) is not cached.*
- [x] **H [M]: One inventory-groups query in the frontend** - the full `/inventory?include_hosts=true` payload is cached under five keys (`api/inventory.ts:304`, `api/compliance.ts:200`, `api/dashboard.ts:408`, `api/floorPlan.ts:142`, `pages/Upgrades/CampaignFormModal.tsx:37`). Keep one hook and key family in `api/inventory.ts`, add a light host-options hook, and merge the three "flatten groups to host options" copies (`pages/Dcim/hooks.ts:15`, `pages/Routing/routingHooks.ts:25`, `pages/NetworkTools/TrafficAnalysis.tsx:81`). *Done 2026-11: one key family (`inventoryGroupKeys`) and hook in `api/inventory.ts`; `useHostOptions` selects from it; the compliance, dashboard, floor plan, risk analysis, settings, source import, routing, DCIM, upgrades and topology callers use it.*
- [x] **M [M]: Cut per-poll write volume** - eight metric rows per interface whether or not anything changed (`netcontrol/routes/metrics_engine.py:417-520`) and the full `if_details`, `vpn_details` and `route_snapshot` blobs on every poll row, kept 30 days (`netcontrol/routes/monitoring.py:1236-1241`, `routes/database.py:804-809`). Keep rates, drop raw counters, store blobs only on the newest poll or on change. Check which charts read the raw samples first. *Done 2026-11: the poll writes the four error and discard `_rate` samples per interface, not the raw counters (393 to 201 samples per poll on 48 ports; the error summary reads the newest counters from `interface_error_stats`); `monitoring_polls.details_digest` (migration 0143) keeps the detail blobs on the newest poll and on the first and last poll of each unchanged run; rollups, billing p95, SLA and availability are unchanged (`tests/test_poll_write_volume.py`).*
- [x] **M [M]: Merge the six `BaseHTTPMiddleware` layers into one ASGI middleware** - (`netcontrol/app.py:2106`, `:2141`, `:2226`, `:2240`, `:2264`, `:2317`). Keep the order of the short-circuits; reuse `session_precheck` in the CSRF check and fix the correlation-id ordering in the same change. *Done 2026-11: `netcontrol/http_middleware.PlexusHTTPMiddleware` runs the redirect, rate-limit and CSRF guards in the old order with one session check per request; the correlation id is set first and validated; about a third less time per request (`tests/test_http_middleware.py`).*
- [x] **M [M]: Flow dashboards re-aggregate raw records** - five to seven aggregates over `flow_records` per view (`routes/db/flows.py:90-234`). Read `flow_summaries` for multi-hour windows or stop writing them. *Done 2026-11: one `GROUPING SETS` scan per view behind `GET /api/flows/overview` and `GET /api/cloud/flow-logs/overview` (talkers tab 2 scans to 1, device interfaces 2 to 1, cloud tab 3 to 1); `flow_summaries` is no longer written and drains with retention.*
- [x] **M [M]: Rebuild the topology map only when the layout changes** - any data change destroys and recreates the vis-network instance (`pages/Topology/Topology.tsx:363-376`, `:956`). Diff into the existing DataSets and invalidate `['topology', groupId]` exactly instead of the prefix. *Done 2026-11: `pages/Topology/networkSync.ts` diffs nodes and edges into the existing DataSets and rebuilds only when the group or layout changes; writes invalidate the exact map keys. Not covered by a browser test: check canvas and physics behaviour by hand.*
- [x] **M [M]: Push paging and scope filters into SQL** - GraphQL loads whole tables then slices (`netcontrol/graphql_api/context.py:58-98`, `:163-175`); `filter_rows` is used at 62 call sites against 4 for `sql_condition` (`netcontrol/object_scope.py:829`); metrics queries return up to 50,000 raw rows (`netcontrol/routes/metrics_engine.py:1775-2012`). *Done 2026-11: GraphQL `hosts` and `ipAddresses` filter, scope and page in SQL and the prefix allocation loader scopes in SQL; the GraphQL DCIM host-record lists read the readable hosts, so the 5,000-row cap no longer applies before the scope (a scoped user could get a short page); the routing instance, peer group, peering, host graph and data source profile lists take a `scope_condition`; `sql_condition` refuses models with derived list keys; `GET /api/metrics/query` with `step=auto` buckets raw samples on the server up to 48 h (about 360 points per series, 20,000 rows at most) and reports `bucket_seconds`, `limit` and `truncated`. Left on `filter_rows`: small configuration tables and models keyed by derived lists (`tests/test_sql_scope_paging.py`).*
- [x] **M [L]: Timestamps are stored as TEXT** - about 29 bytes against 8 per value and per index entry, parsed per row in aggregates (`routes/database.py:234-236`). Migrate the large time-series tables to `timestamptz` one at a time. *Not done in Batch 3 (2026-11): left for a change of its own. Each table needs the compat layer to write and compare `timestamptz` values and to render them in the stored text form the API returns; `ALTER COLUMN ... TYPE` rewrites the table under an exclusive lock at upgrade, so a large table needs a new column filled in batches instead; start with `interface_ts.sampled_at` and `metric_samples.sampled_at`.* *Done 2026-11-27 for those two tables: `sampled_at` is `TIMESTAMPTZ` and the key `BIGSERIAL` (`flow_records` gets the 64-bit key and counters the same way). Migration 0144 swaps each table for a new one without copying a row, so the upgrade starts at once; `netcontrol/sample_history.py` moves the old rows in the background, newest first, and drops each old table when it is empty. The pool binds and reads `timestamptz` as PostgreSQL text (`routes/database.py`, `_init_pool_connection`), so callers see the same strings as before. Rollups, baselines, billing periods and scheduled interface reports wait for history that is still moving. On a scratch database of 600,000 old rows the migration took 126 ms and the move 24 s; the two sample tables went from 225 MB to 92 MB (part of that is rows past retention that were not moved). Not done: the other time-series tables (`flow_records` times, `monitoring_polls`, `trap_syslog_events`, `cloud_traffic_metrics` and the rest) still store TEXT; the start through the container health check was timed in a script, not in a container.*
- [x] **L [S-M]: Conditional responses and one shared TTL cache** - no `ETag` handling; cached dashboard and topology payloads are re-serialized on each hit. The single-flight TTL cache is copied five times (`netcontrol/routes/topology.py:1471`, `:1937`, `netcontrol/app.py:2509`, `netcontrol/routes/metrics_engine.py:246`, `netcontrol/routes/meraki_topology.py:295`); extract one helper and cache bytes plus a hash. *Done 2026-11: `netcontrol/payload_cache.py` replaces six copies (topology graph and utilization, dashboard, vendor OIDs, cloud topology, software overview) with per-key single-flight, a size bound and a generation counter; the dashboard, topology, cloud topology and software overview keep their JSON body, send a weak `ETag` with `Cache-Control: private, no-cache` and answer `304` (a 2.1 MB topology hit: 23 ms to 12.6 ms, 3.5 ms on a 304); sign-out sends `Clear-Site-Data: "cache"`. The Meraki snapshot cache is not a TTL cache and stays.*
- [x] **L [S-M]: Bring `style.css` into the Vite build** - 166 KB, render-blocking, unminified and unhashed (`netcontrol/static/frontend/index.html:12`). Import it through Vite and preload `inter-latin.woff2`. *Done 2026-11: imported from `main.tsx`, minified and hashed (170 kB to 108 kB, 21 kB gzip); `inter-latin.woff2` is preloaded; the Docker frontend stage copies `css`, `fonts` and `img`.*
- [x] **L [S-M]: Lazy-load tabs** - Settings ships 36 tab imports in one 282 KB chunk and Monitoring eight in 186 KB (`pages/Settings/Settings.tsx`, `pages/Monitoring/Monitoring.tsx:8-16`). *Done 2026-11: 22 Settings tabs and 8 Monitoring tabs load on first use (Settings chunk 289 kB to 18.6 kB, Monitoring 190 kB to 5.5 kB).*
- [x] **L [S]: Smaller items** - topology utilization SSE stays open in hidden tabs (`api/topology.ts:418-455`); two Dashboard charts re-create their instance instead of using `lib/useEChart.ts` (`pages/Dashboard/OverviewPanels.tsx:57-100`, `TopTalkersPanel.tsx:92-140`); the drift list sends every `diff_text` (`netcontrol/routes/config_drift.py:1225-1235`); the 300 s loops start together without jitter and several loops wake only to poll a DB flag (`netcontrol/app.py:1637`, `netcontrol/routes/webhooks.py:665-682`); `Set-Cookie` is re-signed on every authenticated response (`netcontrol/app.py:1028-1037`). *Done 2026-11: the utilization SSE closes in a hidden tab (`lib/pageVisibility.ts`); both Dashboard charts use `useEChart`; the drift list sends `diff_size` and `diff_key` in place of `diff_text`; the 300 s loops start with 0 to 30 s of jitter; the session cookie is re-issued at most once a minute (always on the heartbeat). Not done: the loops that wake to poll a flag read in-memory flags, not the database, and were left.*
- [ ] **L [S]: Batch 3 follow-ups** - a SELECT inside an open transaction still takes a savepoint, and a single write still runs in an explicit transaction; `authz_cache.py` and `payload_cache.py` each keep a generation counter; a non-admin dashboard view is serialized per request (a second `PayloadCache` in `netcontrol/app.py` keyed by user, features and the dashboard cache generation would reuse its body, `ETag` and gzip); `app._cached_user_row` repeats `authz_cache.user_row` and should call it; `payload_cache.GZIP_MINIMUM_SIZE` and `GZIP_LEVEL` repeat the `GZipMiddleware` settings of `app.py`, and the middleware still compresses a plain body for a client that sent `gzip;q=0` (it tests for the substring); the Meraki `_SNAPSHOT_CACHE` and `metrics_engine._HOST_IP_CACHE` stay separate caches; `pages/Settings/Settings.tsx` keeps its own `lazy` wrappers beside `lib/lazyNamed.ts`; other group-to-host flattens with a filter of their own remain; the topology map change has no browser test; `custom_fields.lookup_objects` reads a fixed number of rows before the scope filter, and the GraphQL `prefixes`, VM, cable and circuit lists and the config-sized DCIM lists still page in Python; `group_ids_condition` and `list_bgp_peerings(host_ids=)` overlap `scope_condition`; `_minute_bucket_expr` (`routes/database.py`) is a second bucketing style beside `_epoch_bucket_sql`; `api/deviceDetail.ts` repeats the metric query types of `api/dashboard.ts`; `graph_template_items.transform` is never applied; `get_interface_error_trending` matches `labels_json` with `LIKE '%"if_index": N,%'` (unindexed, and right only while the label order holds); the counter-delta and rate logic is in both `metrics_engine` and `topology.py`; `flow_summaries` and `cleanup_old_flow_summaries` can be dropped once the old rows have aged out. *2026-11-27: the `collected_at` queries of the graph export and the baselines are fixed (they read `sampled_at`).* *Done 2026-11-29: `caller_is_admin` and the WebSocket scope read the user row through the auth path's cache entry (`authz_cache.user_row`); a cached `200` keeps its gzip body (14.4 ms of compression per hit on a 1.9 MB body to none); Monitoring `ConfigureTab` and the Jobs, Cloud Visibility, Configuration and Device Detail tabs load on first use through `lib/lazyNamed.ts` (ConfigureTab chunk 120 kB to 16 kB); one `useAddHost` (it also refreshes the topology maps); the utilization stream sends `group_id`; `MetricsQueryResponse` has `bucket_seconds`, `limit` and `truncated`; the dead `billing.get_billing_rollups_for_period` is removed (billing reads `interface_ts` by integer `if_index`, held by `tests/test_billing_interface_match.py`); interface samples are kept 35 days and a billing period whose samples begin after its start is marked (`billing_periods.partial_from`, migration 0147).*
- [x] **M [S]: Flow counters and ids were 32-bit** (was an unverified lead) - `flow_records.bytes`, `packets`, the AS numbers and the interface indexes were `INTEGER`, and one record over 2^31-1 failed the insert of the whole flushed batch (up to 5,000 records, already taken out of the buffer). *Done 2026-11-27: the columns and the key are 64-bit (new databases by the schema, existing ones by the swap of migration 0144); a record that still fits no column is dropped by itself and counted in the log (`routes/db/flows.py`, `create_flow_records_batch`); sums are read as integers; `flow_exporters.packets_received` and `sampling_rate` are `BIGINT` (migration 0145), so an exporter's lifetime packet count no longer stops its row from updating.*
- [x] **M [M]: Monitoring lists stopped at 200 rows** (was an unverified lead) - the Devices and Alerts tabs read 200 rows and searched them in the browser, and the dashboard computed device health from the first 200 hosts by name. *Done 2026-11-27: `GET /api/monitoring/polls` and `/alerts` take `q`, `offset` and `with_total` (and `metric`), with the list and its count built from one WHERE, object scope included (`routes/db/monitoring.py`); both tabs search and page on the server; the dashboard reads every polled host and counts every open critical alert (`critical_open_alerts`); its device tiles and health table render 500 and 200 rows with Show more.*
- [ ] **L [S-M]: Follow-ups from 2026-11-27** - the Monitoring tab tests cannot type or click (no DOM test environment in the frontend); `graph_export._fetch_metric_data` and `baseline_alerting.compute_baselines_for_host` run their own SQL instead of a `routes/db` function; a sample table moved by migration 0144 is described in two places (`routes/db/metrics.py` `SAMPLE_TABLE_MOVES`, `netcontrol/sample_history.py` `MOVES`); `cloud_visibility._FLOW_TYPE_BY_PROVIDER` repeats the provider list of `routes/db/flows.py`; `get_monitoring_alerts_in_range` compares `created_at <= end` against a whole-second text bound and so leaves out the alerts of the end second (stored times carry a fraction and `+00`; `_alerts_where` shows the bounds that hold). *Done 2026-12-06: the 32-bit `SERIAL` keys of the append-heavy tables (`trap_syslog_events`, `monitoring_polls`, the MAC, interface error, cloud traffic, audit, job event, IPAM history, SLA and route snapshot tables and more; 28 in all, `netcontrol/key_widening.py`) are 64-bit: new databases create them so, migration 0177 widens the small ones at startup and the rest are widened in the background, one locked rewrite at a time (no swap: only the key changes).* *Done 2026-11-29: `chunked_delete` finds each chunk's rows by address (`chunked_delete_sql`, a TID scan: 19.4 ms to 5.2 ms per chunk on an indexed cutoff; the hash semi join was not reproduced, and the keep-newest `EXISTS` deletes measured no faster); one LIKE-escape module (`routes/db/like.py`); `lib/useFilterOffset.ts` in the Hardware tabs, `SecurityTab` and `ChangelogPanel`; the AI tool `list_alerts` applies its window in SQL before the row cap.*

### Leads checked 2026-11-29

- [x] `flow_type LIKE 'cloud_%'` did fall back to a sequential scan under a collation other than C, the default of the Postgres image (113 ms against 15 ms over 30 days of test rows). *Done: the cloud flow views match the three cloud flow types by equality (`routes/db/flows.py` `_CLOUD_FLOW_TYPES_SQL`).*
- [x] `get_ipam_overview` took 5.7 s on 19,900 hosts, most of it a rescan of every host per duplicate address and an `ip_network` per host. *Done: 0.39 s, same output.* `get_auth_setting` costs about 0.3 ms a call and runs only for MCP tool calls (two reads) and GraphQL (one); not cached, since the setting writes do not all pass one place that could drop it.
- [x] Trap BER decode ran on the loop per datagram (`netcontrol/routes/metrics_engine.py`): 0.9 ms for a v2c trap with 5 varbinds, 3.9 ms with 30, so a burst of 1,000 traps a second held the loop. *Done 2026-11-29: a decode budget on the loop (0.2 s of each second, `_TRAP_DECODE_BUDGET_SECONDS`); past it, a bounded backlog decoded by a one-worker spawn process pool (`executors.run_in_process("trap_decode")`, codec in `netcontrol/snmp_trap_codec.py`), drops counted (`trap_decode_dropped`); a trap at a full event queue is not decoded. Loop share at 1,000 v2c traps a second from many sources: 85-91% to 10-11%. Left: one worker handles about 1,000 small (about 250 thirty-varbind) traps a second and the rest is dropped and counted; the batch being decoded when the receiver stops is lost uncounted; while a backlog exists an SNMPv3 datagram of a source can be queued ahead of its earlier deferred v2c traps; the bounded backlog with a batch drain repeats the flow collector's decode queue (`flow_collector._drain_loop`).*
