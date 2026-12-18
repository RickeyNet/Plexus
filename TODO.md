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

- [ ] **Distributed polling agents** - add lightweight remote poller component that can be deployed at each hospital campus/building; pollers collect SNMP/flow/syslog locally and forward metrics to the central Plexus instance via authenticated API; central instance aggregates and presents unified view. *Why: hospital campuses span multiple buildings, sometimes across a city. A single central poller can't reach devices behind WAN links reliably, and bandwidth for SNMP across WAN is wasteful.* *Partly done 2026-11-30: remote pollers poll the SNMP and ping part of the monitoring poll of the groups and hosts assigned to them and send the results to central over an authenticated HTTPS API, stored and alerted on as central polls, with a poller offline alert (`docs/remote-pollers.md`). Flow, syslog (UDP) and trap relay at the poller and probes and path tests from a poller: done 2026-12-14 (MP-12). Still open: SSH / CLI reads from the poller (VPN sessions, route tables, DHCP pools); hardware components, wireless controllers and QoS for remotely polled hosts; the topology / API vendor collectors at a poller; buffered results stored at their own poll time (central keeps only the newest per host).*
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
  - [x] Phase 6 - **finding overrides** - built: `audit_rule_overrides` is read and written (`/api/audit/overrides`, `netcontrol/routes/audit.py`), per host or global, mute or accept-risk, with an expiry; a run filters overridden findings out and keeps their counts (`suppressed_total`, by rule and by mode); the Audit page lists, adds and deletes overrides; `tests/test_audit_overrides.py`.
  - [ ] Phase 7 - **PDF/CSV export** - per-run export so findings can be handed to auditors as a compliance artifact. PDF should group by category + severity (matching the UI). Reuse the existing report-rendering machinery.
  - [ ] Phase 8 - **per-host drill-down** - new `/audit/host/:id` route showing every finding for one device across runs, with a sparkline of severity counts over time. Pure frontend on top of `findings?host_id=…`.
  - [ ] Phase 9 - **trending charts** - "findings count by severity over the last 30 days" panel on the `/audit` page, sourced from the existing `audit_runs` rows. Pairs with Phase 5 so scheduled runs actually produce a meaningful series.
  - [ ] Phase 10 - **audit drift against the intended configuration** - the Jinja2 templates are built (`config_templates`, intended configuration: `docs/intended-config.md`). Left: `ConfigDriftRule` (`netcontrol/routes/audit.py`) still grades a host only against its captured baseline; a host with an intended configuration should be graded against that, so a fleet without hand-captured baselines is graded.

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
- [ ] **Network path testing (traceroute/MTR as a service)** - run scheduled or on-demand traceroute/MTR between monitored endpoints; store hop-by-hop results over time; alert on path changes, new asymmetric routing, or latency increases at specific hops; display path overlay on topology map. *Why: "the network is slow" is the hardest complaint to troubleshoot. Stored traceroute history shows exactly when and where a path changed, turning a 2-hour investigation into a 2-minute lookup.* *Partly done 2026-11-30: path tests (`docs/path-tests.md`) run a scheduled or on-demand `icmp` / `udp` traceroute from the Plexus server, store every run with its hops (named after the inventory host that owns each address), confirm a path change over two runs and alert on an unreachable destination, a path change and the destination round trip time. Still open: runs only from the central server (no device-sourced traceroute, no path between two monitored endpoints); no asymmetric routing detection; no per-hop latency or loss alert; (path overlay on the topology map: done 2026-12-15, MP-06); no MTR-style continuous runs; no reverse DNS names for hops; Linux only (unprivileged ICMP datagram and UDP sockets; an `icmp` test needs the Plexus group inside `net.ipv4.ping_group_range`); the IPv6 engine path was not checked on a real network.*
- [ ] **Synthetic monitoring probes** - schedule HTTP, ICMP, DNS, and TCP port checks from Plexus to critical endpoints (EHR portals, imaging servers, cloud services, VPN concentrators); measure reachability, latency, and certificate expiry from the network's perspective; integrate results into SLA dashboards. *Why: SNMP tells you the switch is up. Synthetic probes tell you the service behind the switch is actually reachable and responding. The distinction matters when troubleshooting application complaints.* *Partly done 2026-11-30: scheduled HTTP, TCP (with TLS), DNS and ICMP probes from the Plexus server, guarded by the outbound address check, with stored checks, daily rollups, certificate expiry, `probe_down` / `probe_latency` / `probe_cert_expiry` alerts and services that use them (`docs/service-monitoring.md`). Still open: probes run from the central server only (no remote pollers); no HTTP authentication headers, custom headers or POST bodies; no DNSSEC or answer comparison beyond "contains"; the TLS certificate of a TCP or https target is read but its chain and name are only checked when `verify_tls` is on; no jitter.*

### Later - Advanced Analytics

- [ ] **Network path failure simulation (what-if analysis)** - model the impact of link, device, or circuit failures using discovered topology and routing data; answer "what happens if this link goes down?" by computing alternate paths and identifying single points of failure; display affected services and expected failover paths; support batch simulation for resilience audits. *Why: resilience testing today means pulling cables in maintenance windows. Simulation using live topology data lets operators validate redundancy designs without risking production traffic.*
- [ ] **Alert lifecycle follow-ups (2026-11-30)** - (narrowed 2026-12-12 by MC-16: baseline deviation and integration-entity SLA alerts resolve, one resolve statement, one `_counter_delta`.) Left: `/api/metrics/names` and the metric pickers of graph templates and dashboards do not list `custom_<metric_name>` metrics; the alert rule `consecutive` count and the custom OID counter readings are per server process; the health checks' empty-table memory is not saved, so a check that merges an empty table with another raises and resolves nothing for three polls after a restart; an SLA alert of an integration entity with no inventory device goes straight to the notification channels (`deliver_alert` without a subject), so it is not listed and its recovery sends nothing. *Why: the same rule for every alert source, and one copy of each helper.*
- [ ] **Interface alert follow-ups (2026-11-30)** - per-interface rules and critical interfaces cover SNMP-polled inventory hosts only: the API-collected entities (Meraki ports and uplinks, Cato links, AWS / Azure network interfaces) have no per-interface rule metrics; an interface critical only through its neighbor link raises nothing when it leaves the interface table (the neighbor table may spell a port the table does not have); critical interface and interface alerts are not tied to a down neighbor host (`host_down` root cause); the per-interface streaks are kept in memory, so `consecutive` starts again after a restart; a new CDP / LLDP link is seen by the automatic mode only when the 5-minute cache expires; no per-interface baseline or percentile metric (only the rate of the last poll interval).
- [ ] **User-defined alert correlation rules** - allow operators to define correlation rules (e.g., "if interface X goes down AND BGP peer Y drops within 5 minutes, create single incident instead of two alerts"); support suppression (child alerts suppressed when parent device is down) and deduplication windows. *Why: alert fatigue kills operational effectiveness. A single link failure can generate 50+ alerts across dependent devices. Correlation reduces noise so operators focus on root cause, not symptoms.* *Partly done 2026-11-30: a down host is one `host_down` alert on the root cause and quiet `host_unreachable` rows for the hosts behind it, from the stored CDP / LLDP / MAC-table links (`docs/monitoring.md#host-down-and-unreachable-hosts`). Done 2026-11-30 too: manual "depends on" parents of a host and of a group; root cause for API-collected entities over each vendor's hierarchy and the inventory host matched to an entity; the neighbors' routing / interface alerts tied to a dead device's host down alert in the alert correlation (`docs/monitoring.md#down-root-cause-of-collected-entities`). Still open: user-defined correlation rules; a host whose poll raises or times out keeps its last availability state; the vendor relations the snapshots do not hold (Known gap 12 of `docs/vendor-monitoring-coverage.md`).*

---

## Monitoring Parity Backlog (2026-12-12, from MC-22)

What the monitoring feature still lacks against SolarWinds NPM, Catalyst
Center Assurance and NetBrain, and the work MC-01 to MC-21 (`DONE.md`) left over, most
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

**Second review (2026-12-12).** Five read-only audits of the code (collection,
alerting, user interface, troubleshooting, reliability and scale) added MP-15
to MP-67 below: bugs first, then scale, then the gaps MP-01 to MP-14 did not
name. A claim marked *unverified* was read from the code and not run; its
mission proves it with a failing test before changing anything, and ticks the
item "not a bug" with the test kept when the code was right.

**How the director works it.** One mission per item, in the run order below. A
mission reads this block, its own item and one guide
(`agent-index/backend/monitoring.md`; a user interface item
`agent-index/frontend/monitoring-ux.md`; a path item
`agent-index/backend/integrations.md`); it greps `agent-index/generated/` for
anything else and does not read the other items. An item's finish line is its
**Finish** sentence; MP-01 to MP-14 have none: theirs is everything the item
names, built, tested and in its user guide. Every item ends the same way: the
covering tests pass as CI runs them (run-tests-locally skill), `python
tools/verify.py --strict <changed paths>` passes, the guides and user docs it
touched are true, a schema change has its migration, and the item is ticked
with `*Done <date>: what changed; files: ...*`. Work left over is written
into the item as `Left:`, never dropped. A prerequisite item that is not
ticked stops the mission: it says so and changes nothing. The vendor parity
standard and the no-live-data rule of `AGENTS.md` hold throughout.

Run order: bugs MP-15 to MP-25; scale MP-26 to MP-33; check MP-34; alerting
MP-03, MP-35 to MP-39, MP-05, MP-40 to MP-42, MP-02, MP-01; collection MP-43,
MP-44, MP-07, MP-08, MP-45 to MP-49, MP-12; check MP-50; troubleshooting
MP-51, MP-09, MP-52 to MP-54, MP-06, MP-55, MP-56, MP-11; user interface
MP-04, MP-57 to MP-64, MP-10, MP-13, MP-14; close MP-65. MP-66 and MP-67 are
not queued (each needs a choice first).

- [x] **MP-01 [M]: Baseline rules in the UI and the band on charts** -
  `/api/baseline-rules` and `/api/baselines/{host_id}/{metric}/chart` exist
  and the poll raises baseline deviation alerts, but no frontend file calls
  them and no user guide names them: a rule can be made only through the API
  and no chart shows the learned normal band. Add the rules as a Kind of
  Configure > Rules and draw the band on the device Overview chart and the
  alert detail of a deviation. *Why: SolarWinds and Catalyst Center show
  "normal for this hour" next to the value; built but unreachable is lost.*
  Extends: **Interface alert follow-ups (2026-11-30)** (no per-interface
  baseline either).
  *Done 2026-12-14: Configure > Rules has Kind Baseline rules (list, create,
  edit, enable / disable, delete, open alerts by `baseline_<metric>`); the
  chart route returns the band of the covering rule per hour of the week
  (`bands`, as the alert reads it); the device Overview's CPU, memory,
  response time and packet loss charts and a baseline alert's chart shade
  it with a caption; rule fields are validated and a `PUT` can clear the
  scope; user guide "Baseline rules". Left: a disabled or deleted rule
  leaves its alerts open (`agent-index/known-issues.md`); no per-interface
  baseline. Files: netcontrol/routes/baseline_alerting.py,
  tests/test_baseline_chart.py, netcontrol/static/frontend/src/api/baselines.ts,
  src/lib/baselineBand.ts, src/lib/baselineBand.test.ts,
  src/lib/useBaselineBand.ts, src/lib/echart.tsx,
  src/pages/Monitoring/BaselineRulesTab.tsx, BaselineRulesTab.test.tsx,
  baselineRules.ts, baselineRules.test.ts, RuleSettingsFields.tsx,
  ConfigureRulesTab.tsx, configureTabs.ts, ConfigureTab.test.tsx,
  AlertDetail.tsx, AlertDetail.test.tsx, alertDetailParts.ts,
  alertDetailParts.test.ts, src/pages/DeviceDetail/DeviceDetail.tsx,
  DeviceDetail.test.tsx, docs/monitoring.md, CHANGELOG.md,
  agent-index/frontend/monitoring-ux.md, agent-index/known-issues.md,
  .claude/skills/verify-plexus/features/monitoring-tabs.md.*
- [x] **MP-02 [M]: Alerts carry the exact link to what they are about** -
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
  *Done 2026-12-14: `GET /api/monitoring/alerts` and acknowledge-matching
  take `subject_kind` + `subject_ref` (probe, path test, service, feed
  entry by id; an entity by key with its state, SLA and Meraki / vendor
  feed alerts; an AP by id to its alert keys; a certificate by key to
  `tlscert:<id>`); the probe, path test, service, AP and certificate
  details and the entity view link there (chip **About:**), never by name;
  the entity view's related alerts use the entity filter; a certificate
  reason carries its key and opens `?cert=` on the Hardware tab; feed
  entries and Cato check findings carry `entity_key` and open the entity
  view. Files: routes/db/monitoring.py, netcontrol/routes/monitoring.py,
  netcontrol/routes/vendor_alerts.py, netcontrol/routes/meraki_alerts.py,
  netcontrol/routes/cato_egress_check.py, netcontrol/wireless_health.py,
  netcontrol/host_health.py, netcontrol/cert_inventory.py,
  tests/test_alert_subject_filter.py; frontend api/monitoring.ts,
  api/vendorAlerts.ts, api/merakiAlerts.ts, lib/healthReason.ts,
  lib/devicePath.ts, pages/Monitoring/{helpers,serviceMonitoring,wireless,
  certificates,alertFeed}.ts, AlertsTab, AlertFeedPanel, CatoCheckPanel,
  TopologyEntityDetail, ProbeResultsModal, PathTestDetailModal,
  ServiceDetailModal (.tsx) and their tests, new CatoCheckPanel.test.tsx;
  docs monitoring.md, api-reference.md, certificate-monitoring.md,
  service-monitoring.md, path-tests.md, path-trace.md, cato-topology.md;
  agent-index/frontend/monitoring-ux.md.*
- [x] **MP-03 [M]: Every alert is a row with a recovery** - left by MC-07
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
  *Done 2026-12-13: subject kinds `service` and `entity`; service status and
  SLA alerts, topology SLA alerts of an entity with no host and Cato check
  findings with no host are alert rows (listed, acknowledged, notices on
  the timeline); a service alert is read by whoever reads the service
  (`_alert_scope_condition`, `require_alert_service`). Every resolve by the
  source sends a recovery notice, host alerts included (named by the host,
  to the rule's channels); mutes, rule removal, entities gone, hosts no
  longer polled, a worse certificate tier, a service disabled or deleted
  close without one (`notify=False`). Degraded to down replaces the
  service's warning with a critical alert; SLA warn to breach escalates.
  The timeline cannot be backfilled before migration 0191 (documented).
  Files: routes/db/monitoring.py, netcontrol/routes/services.py,
  netcontrol/routes/topology_availability.py, netcontrol/routes/topology_sla.py,
  netcontrol/routes/cato_egress_check.py, netcontrol/routes/monitoring.py,
  netcontrol/routes/notification_channels.py, netcontrol/routes/vendor_alerts.py,
  netcontrol/routes/host_monitor.py, netcontrol/poll_staleness.py,
  netcontrol/syslog_rules.py, frontend src/lib/healthReason.ts,
  src/pages/Monitoring/helpers.ts, src/pages/Monitoring/topologyEntities.ts,
  tests (test_services, test_hostless_alerts, test_cato_egress_check,
  test_cato_shared_host_check, test_topology_availability, test_link_metrics,
  AlertsTab.test.tsx, healthReason.test.ts),
  docs (alert-notification-channels, service-monitoring, sla-monitoring,
  monitoring, cato-topology), agent-index guides, CHANGELOG.md.*
  Left: still channel-only with no device: the topology tracker's state,
  failover and expiry alerts of an entity with no inventory host (the
  tracker also resolves no state alert on recovery), and the AP planner,
  DHCP pool, IPAM fill and wireless alerts with no device; scoped callers
  do not see service alerts in the bulk acknowledge by id, GraphQL, ChatOps
  or MCP alert lists (fail closed).
- [x] **MP-04 [L]: Health over time** - host health (`ok`, `warning`,
  `critical`, `down`) is worked out per request and never stored; only up /
  down transitions are kept (`/api/availability/transitions`). Store the
  health state changes with their top reason, chart them on the device
  Overview and roll them up per group and site. *Why: Catalyst Center's
  Device 360 and site health show the health line over the last day or week;
  "was it bad last night" has no answer today.* Extends: **Network uptime
  reports by clinical segment**.
  *Part 1 of 3 done 2026-12-15: each poll sweep stores the health state
  changes of the polled hosts with their top reason
  (`host_health_transitions`, migration 0222; `netcontrol/health_history.py`),
  compared with the stored state, so repeated polls and restarts add
  nothing. Files: netcontrol/health_history.py, netcontrol/routes/monitoring.py,
  routes/db/host_health.py, routes/database.py,
  routes/migrations/0222_host_health_transitions.py,
  tests/test_health_history.py, docs/monitoring.md, DATA_RETENTION.md,
  CHANGELOG.md, agent-index/backend/monitoring.md.*
  *Part 2 of 3 done 2026-12-15: the device Overview draws the line
  (`HealthLineCard`) over the chosen time range from
  `GET /api/monitoring/hosts/{id}/health-history`: the state carried in from
  before the left edge, "No history" before the first stored change, "Not
  tracked" after the host left polling (up to its newest poll), a `service`
  reason the caller may not read blanked. Files: netcontrol/health_history.py,
  netcontrol/routes/monitoring.py, routes/db/host_health.py,
  tests/test_health_history.py, tests/test_host_health.py,
  netcontrol/static/frontend/src/api/deviceDetail.ts,
  src/pages/DeviceDetail/healthLine.ts, healthLine.test.ts,
  HealthLineCard.tsx, HealthLineCard.test.tsx, DeviceDetail.tsx,
  DeviceDetail.test.tsx, docs/monitoring.md, docs/api-reference.md,
  CHANGELOG.md, agent-index/backend/monitoring.md.*
  *Part 3 of 3 done 2026-12-15: `GET /api/monitoring/health-rollup?by=group|site`
  rolls the stored health up per inventory group or site (devices per state
  now, worst state, share of device time per state over the window), counting
  only the hosts the caller reads; hosts with no site are one bucket. Tested
  with two groups and two sites, and a restricted user on the route. Files:
  netcontrol/health_history.py, netcontrol/routes/monitoring.py,
  routes/db/host_health.py, tests/test_health_history.py,
  tests/test_host_health.py, docs/monitoring.md, docs/api-reference.md,
  CHANGELOG.md, agent-index/backend/monitoring.md.*
  Left: no screen shows the roll-up yet (MP-57 draws it); time polling was off
  (or a host was unconfirmed or in mode Source / Off) before it came back is
  drawn as the state before it, as only the end of the window can be "Not
  tracked"; a host that left polling is left out of the roll-up, not shown as
  not tracked.
- [x] **MP-05 [L]: One incident for one event** - correlation groups a down
  host with the hosts behind it and shows deployments and drift near one
  alert, but alerts on many devices from one cause (a site's WAN, a power
  cut, a core switch's interfaces) stay separate rows; there is no incident
  record (no `incident` table or route). Group alerts by root cause, site
  and time window into one incident with its own page, count and notice.
  *Why: Catalyst Center Issues and SolarWinds alert grouping keep a
  50-alert outage to one line.* Extends: **User-defined alert correlation
  rules**.
  *Done 2026-12-13: `monitoring_incidents` (migration 0206) and
  `monitoring_alerts.incident_id`; each new alert is grouped when it is
  created (`db.set_alert_grouping_hook`, `netcontrol/incidents.py`): a down
  root cause's host down, the host unreachable alerts behind it
  (`root_host_id` from `_evaluate_host_reachability`) and neighbors'
  interface / routing alerts about it share one incident whenever they come,
  under the root cause's site (else the root cause); alerts of one site within
  `incident_window_minutes` (default 10) share one. It opens with the second
  alert (the first behind a down host); its `event: incident` notice replaces
  the opening alert's own, joining alerts send none unless worse; it resolves
  in the escalation pass once all its alerts are resolved; resolved ones are
  pruned at `retention_days`. `GET /api/monitoring/incidents[/{id}]` (object
  scope by the hosts of its alerts), the alert detail's `incident`; an
  Incidents card on Monitoring > Alerts (open count, Open / Resolved), an
  **Incident N** link on each alert, **Part of incident** on the alert page,
  the incident page `/monitoring/incidents/:id`; Settings > Monitoring
  **Group alerts into incidents** and **Incident window (min)**. Files:
  `routes/database.py`, `routes/migrations/0206_monitoring_incidents.py`,
  `routes/db/incidents.py`, `routes/db/monitoring.py`,
  `netcontrol/incidents.py`, `netcontrol/app.py`,
  `netcontrol/routes/monitoring.py`, `netcontrol/routes/notification_channels.py`,
  `netcontrol/routes/state.py`, `tests/test_incidents.py`, frontend
  `src/api/monitoring.ts`, `src/api/settings.ts`, `src/App.tsx`,
  `src/lib/pageLoaders.ts`, `pages/Monitoring/{incidents.ts,IncidentsPanel.tsx,IncidentDetail.tsx,IncidentDetail.test.tsx,AlertsTab.tsx,AlertViewsTab.tsx,AlertDetail.tsx,alertDetailParts.ts}`,
  `pages/Monitoring/{monitoringRules,MonitoringSubTabs}.test.tsx`,
  `pages/Settings/MonitoringTab.tsx`, `docs/monitoring.md#incidents`,
  `docs/alert-notification-channels.md`, `docs/administration.md`,
  `CHANGELOG.md`, `agent-index/backend/monitoring.md`,
  `agent-index/frontend/monitoring-ux.md`.
  Left: alerts with no inventory host (a probe, path test or integration
  entity no host matched) are in no incident; an incident sends no notice of
  its own when it resolves (each alert's recovery notice goes out as before);
  no user-defined grouping rules (the Extends item).*
- [x] **MP-06 [M]: Path analysis from where the problem is** - Path Mode on
  the topology page reads no URL parameter (`pages/Topology/Topology.tsx`
  keeps only `?sources`), so no alert, path test, probe or device page can
  open a trace between two addresses; a path test's hops are not drawn on
  the map. Give the trace a URL (`?trace_src=&trace_dst=`), link it from a
  path test detail, a probe and the device page, and overlay a run's hops.
  *Why: NetBrain's A-to-B path and SolarWinds NetPath start from the
  problem, not from an empty form.* Extends: **Network path testing
  (traceroute/MTR as a service)**.
  *Done 2026-12-15: `/topology?trace_src=&trace_dst=&trace_traffic=` opens
  Path Mode on the trace and follows the open one; `?path_test=&path_run=`
  draws a run's hops with a card listing them; Trace path on a path test and
  a probe detail, Trace from / to here on the device page, Show on map on a
  path test. The source is the poller's last address or the software setting
  `connectivity_source_address`. Files: netcontrol/trace_source.py,
  netcontrol/host_health.py, netcontrol/routes/{path_tests,
  synthetic_probes}.py, routes/db/path_tests.py, src/lib/tracePath.ts,
  src/components/TracePathLink.tsx, src/api/{serviceMonitoring, monitoring,
  meraki}.ts, src/pages/Topology/{Topology.tsx, traceUrl.ts, runHops.ts,
  RunOnMapCard.tsx, paths.ts, pathTrace.ts}, src/pages/Monitoring/
  {PathTestDetailModal, ProbeResultsModal}.tsx,
  src/pages/DeviceDetail/DeviceDetail.tsx and their tests; docs/path-trace.md,
  path-tests.md, service-monitoring.md, monitoring.md, software-versions.md,
  api-reference.md. Left: an alert's page does not link to a trace.*
- [x] **MP-07 [M]: From a busy interface to who is using it** - the device
  Flow tab (`pages/DeviceDetail/FlowTab.tsx`) keeps its sub-tab and interface
  in component state, so an interface utilization alert, the interface row
  detail (`?if=`) and Capacity cannot open the top talkers of that
  interface. Put the flow view's interface and window in the URL and link
  them from those three. *Why: SolarWinds NPM links an interface to NTA's
  top talkers in one click.* Extends: **Interface alert follow-ups
  (2026-11-30)**.
  *Done 2026-12-14: the Flow tab keeps its view, window and interface in
  the URL (`?view=`, `?window=`, `?if=` / `?if_index=`; each Interfaces row
  opens its talkers); `GET /api/flows/overview` takes `if_name` / `if_index`
  (raw records only: the window is cut to them and the page says so); the
  alert detail names its `interface`; Top talkers links on the interface
  detail, an interface utilization / traffic alert and Capacity's Top
  Dropping QoS Classes. Files: routes/db/flows.py,
  netcontrol/routes/flow_collector.py, netcontrol/routes/monitoring.py,
  netcontrol/interface_rules.py, netcontrol/routes/topology_monitoring.py,
  src/api/networkTools.ts, src/api/monitoring.ts, src/lib/devicePath.ts,
  src/pages/DeviceDetail/{FlowTab.tsx, flowView.ts, InterfaceDetail.tsx,
  DeviceDetail.tsx, FlowTab.test.tsx, flowView.test.ts},
  src/pages/Monitoring/{AlertDetail.tsx, alertDetailParts.ts,
  QosTopDropsPanel.tsx}, tests/test_flow_summary_reads.py,
  tests/test_host_health.py, docs/flow-collector.md, docs/monitoring.md,
  docs/network-tools.md, agent-index/frontend/monitoring-ux.md. Left: a
  flow alert rule of kind interface (Traffic Analysis rules) does not link
  its interface's talkers yet.*
- [x] **MP-08 [M]: Interface capacity estimates** - Monitoring > Capacity
  estimates CPU, memory, routes, interfaces up and tunnels per host
  (`CAPACITY_METRICS`, `pages/Monitoring/capacity.ts`); no interface's
  utilization trend or days to its threshold is estimated. *Why: link
  exhaustion is the capacity question SolarWinds' capacity forecasting
  answers first.* Extends: **Interface alert follow-ups (2026-11-30)** (no
  percentile metric per interface).
  *Done 2026-12-14: new `GET /api/metrics/interface-capacity` fits a line
  per interface through the daily tier's utilization (p95, avg or max) in
  SQL (`db.interface_utilization_trends`, `regr_slope`) over the Capacity
  history and group, and lists the interfaces it takes to a threshold
  (default 80%) soonest first, those already over it as reached; Capacity
  shows them in Interface Utilization Estimates with a reason line and a
  link to the interface's detail (`?if_stat=`, `?if_threshold=`); the
  capacity range and host parsing are shared helpers now. Files:
  routes/db/interface_history.py, netcontrol/routes/metrics_engine.py,
  tests/test_interface_history_tiers.py, netcontrol/static/frontend/src/
  {api/monitoring.ts, lib/invalidateMetricQueries.ts,
  pages/Monitoring/{capacity.ts, capacity.test.ts, CapacityTab.tsx,
  CapacityTab.test.tsx, InterfaceCapacityPanel.tsx,
  InterfaceCapacityPanel.test.tsx, monitoringRules.test.tsx}},
  docs/monitoring.md, CHANGELOG.md,
  agent-index/backend/monitoring.md, agent-index/frontend/monitoring-ux.md.
  Left: no alert on a per-interface percentile or on an interface's
  estimate (the extended item's percentile metric).*
- [x] **MP-09 [M]: Run what to check** - what to check
  (`pages/Monitoring/WhatToCheck.tsx`) is text and a tab link; nothing runs
  the read-only show commands on the device from the alert or keeps their
  output with it. Add per-entry show commands (per driver) that a user with
  the jobs feature runs from the alert page, the output stored on the alert,
  optionally run when the alert is raised. *Why: NetBrain's triggered
  diagnosis and Catalyst Center's suggested actions collect the evidence at
  alert time, before the state changes.* Extends: **Alert-triggered
  auto-remediation**.
  *Done 2026-12-15: the alert page has a **Show commands** section (`jobs`;
  `jobs.write` to run): each what-to-check entry names topics, each CLI
  driver the allow-listed commands of a topic, with the alert's interface put
  in. Runs are `command_runs` with `alert_id` (migration 0217), deleted with
  the alert. Settings > Monitoring runs them when an alert is raised (off by
  default, by severity, service credential, limited per device). Files: new
  `netcontrol/alert_commands.py`, `netcontrol/routes/alert_commands.py`,
  `routes/migrations/0217_command_run_alert.py`,
  `tests/test_alert_commands.py`, frontend
  `src/pages/Monitoring/AlertCommands.tsx`,
  `src/pages/Jobs/RunCredentialField.tsx`; changed
  `netcontrol/drivers/{show_commands.py,CLAUDE.md}`,
  `netcontrol/routes/{command_runs,state}.py`,
  `netcontrol/{app,incidents,object_scope}.py`, `routes/database.py`,
  `routes/db/{command_runs,monitoring}.py`, frontend
  `src/api/{commandRuns,settings}.ts`,
  `src/pages/Jobs/{CommandRunView,RunCommandsModal}.tsx`,
  `src/pages/Monitoring/{AlertDetail.tsx,AlertDetail.test.tsx,monitoringRules.test.tsx}`,
  `src/pages/Settings/MonitoringTab.tsx`,
  `docs/{monitoring,command-runner,api-reference,administration,object-permissions}.md`,
  `AUTHORIZATION_MATRIX.md`, `DATA_RETENTION.md`, `CHANGELOG.md`,
  `agent-index/frontend/monitoring-ux.md`,
  `agent-index/backend/jobs-and-playbooks.md`, the skills
  `add-playbook-or-driver` and `verify-plexus`
  (`features/alerts-and-alert-detail.md`). Left: devices only a remote poller
  reaches are not read (as MP-51).*
- [x] **MP-10 [M]: Reports a NOC hands on** - report types are
  availability, compliance, interface, network documentation and IPAM
  (`netcontrol/routes/reporting.py`); schedules exist only through the API
  (`docs/reports.md`: "The web UI has no schedule editor") and nothing mails
  a run. Add the schedule editor, delivery by a notification channel or
  email, and SLA, alert (count, MTTR, top talkers of alerts) and capacity
  report types. *Why: scheduled availability, SLA and alert reports are
  core in SolarWinds NPM.* Extends: **Scheduled report delivery (email)**.
  *Slice 1 done 2026-12-15: the **Schedules** tab on Reports (create, edit,
  disable, delete; `PUT /api/reports/{id}`; `docs/reports.md`).
  Slice 2 done 2026-12-15: a scheduled run is delivered through the
  notification channel named by `channel_id` in the report's parameters
  (`_deliver_report_run`; result in `report_runs.delivery_*`, migration 0223;
  a failed delivery never fails the run; files:
  `netcontrol/routes/reporting.py`, `routes/db/reporting.py`,
  `routes/database.py`, `routes/migrations/0223_report_delivery.py`,
  `tests/test_report_delivery.py`, `docs/reports.md`, `CHANGELOG.md`).
  Slice 3 done 2026-12-15: an email channel attaches the run's files
  (`_report_mail_files`, 8 MB cap, `attachments` on
  `notification_channels.deliver`); checked against a local SMTP sink in
  `tests/test_report_delivery.py`.
  Slice 4 done 2026-12-15: the **SLA** report type (`generate_sla_report_data`,
  per-host uptime, latency, jitter, loss, `sla_target_status` and window; scoped
  callers see readable hosts; `tests/test_report_sla.py`).
  Slice 5 done 2026-12-15: the **Alerts** report type
  (`generate_alert_report_data`, per-source count, MTTR, unresolved, top 50;
  scoped callers see readable hosts only; `tests/test_report_alerts.py`).
  Slice 6 done 2026-12-15: the **Capacity** report type
  (`_capacity_report_rows`: per-interface daily p95 line and time to
  `threshold_pct`, reusing `interface_capacity_estimate`; scoped callers see
  readable hosts; `tests/test_report_capacity.py`).
  Left: a channel picker in the Schedules editor (the channel list is
  admin-only, so it needs a list a `reports` user may read), delivery
  shown in History.*
- [x] **MP-11 [L]: Wireless client view** - wireless shows APs and a client
  count; there is no client endpoint or page (`netcontrol/routes/wireless.py`
  serves controllers, APs and AP history), signal is read only in
  `netcontrol/integrations/meraki/radios.py`, and onboarding failures
  (association, 802.1X, DHCP) are not collected. Add a client search that
  joins the wired port (MAC tracking) and the AP, with signal and failures
  where the vendor gives them. *Why: Catalyst Center Client 360 is the
  wireless half of Assurance.* Extends: **Wireless: rogue APs, interference
  and AP map**.
  *Slices 1-3 done 2026-12-15: `GET /api/monitoring/wireless/clients` (Meraki
  clients with AP and wired port, port lookup limited to the caller's groups,
  `signal_dbm`).
  Slice 4 done 2026-12-15: `failures` per client (association, authentication,
  DHCP over 24 h, latest failure) from each wireless network's Meraki failed
  connections read; `null` when not read, zeros only when it was (migration
  0225; files: `netcontrol/integrations/meraki/{wireless,collector,clients,sample}.py`,
  `routes/db/meraki.py`, `netcontrol/routes/wireless.py`,
  `routes/migrations/0225_meraki_client_failures.py`,
  `tests/test_wireless_health.py`, `docs/monitoring.md`,
  `docs/meraki-topology.md`, `docs/vendor-monitoring-coverage.md`,
  `CHANGELOG.md`).
  Done 2026-12-16: **Monitoring > Devices > Wireless clients**
  (`/monitoring/devices/clients`) searches the clients and shows AP, wired
  port, signal and failed joins, unknowns named as such (files under
  `netcontrol/static/frontend/src/`: `api/wireless.ts`,
  `pages/Monitoring/{WirelessClientsTab,DeviceViewsTab,Monitoring}.tsx`,
  `pages/Monitoring/{wireless,monitoringTabs}.ts`,
  `pages/Monitoring/{WirelessClientsTab,MonitoringSubTabs,monitoringRules}.test.tsx`;
  `docs/monitoring.md`, `agent-index/frontend/monitoring-ux.md`,
  `.claude/skills/verify-plexus/features/{wireless,README}.md`,
  `CHANGELOG.md`).
  Left: a device that only ever failed (absent from Meraki's client list) is
  not listed; the signal and failure reads are not checked against a live
  organization; controller APs (Cisco, Aruba) list no clients; the demo
  organization has no signal to show.*
- [x] **MP-12 [L]: Remote pollers do the rest** - a remote poller runs the
  SNMP and ping poll only (`netcontrol/remote_poller.py` has no probe, path
  test, syslog, trap or flow part); probes and path tests run from the
  central server. *Why: SolarWinds additional polling engines run every
  check from the site, so "slow from the clinic" is measured at the
  clinic.* Extends: **Distributed polling agents**.
  *Done 2026-12-14: probes and path tests take a `poller_id` (migration
  0215, **Run from** in their forms); the poller runs them on their interval
  and central stores and alerts on the results as its own, with the
  poller's failover applied (`CheckPlan`); the agent listens for its site's
  syslog, traps and flows (`--syslog-port`, `--trap-port`, `--netflow-port`,
  `--sflow-port`) from its hosts only and relays them (flows decoded at the
  site). Left: syslog over TCP / TLS and streaming telemetry at a poller;
  informs are not answered by a poller; `poller_offline` is raised only for
  a poller with hosts. Files: `netcontrol/remote_poller.py`,
  `netcontrol/remote_poller_relay.py` (new), `netcontrol/remote_poller_protocol.py`,
  `netcontrol/remote_pollers.py`, `netcontrol/routes/remote_pollers.py`,
  `netcontrol/routes/synthetic_probes.py`, `netcontrol/routes/path_tests.py`,
  `netcontrol/routes/metrics_engine.py`, `netcontrol/routes/flow_collector.py`,
  `routes/database.py`, `routes/db/synthetic_probes.py`, `routes/db/path_tests.py`,
  `routes/db/remote_pollers.py`, `routes/migrations/0215_remote_checks.py` (new),
  frontend `src/api/serviceMonitoring.ts`, `src/pages/Monitoring/RunFromField.tsx`
  (new), `ProbeFormModal.tsx`, `PathTestFormModal.tsx`, `ProbesTab.tsx`,
  `PathTestsTab.tsx`, `probes.ts`, `pathTests.ts` and their tests,
  `tests/test_remote_poller_checks.py` (new), `tests/test_remote_pollers.py`,
  `docs/remote-pollers.md`, `docs/service-monitoring.md`, `docs/path-tests.md`,
  `docs/api-reference.md`, `agent-index/backend/monitoring.md`, `CHANGELOG.md`.*
- [x] **MP-13 [M]: Geographic site map** - sites store `lat` / `lng` and
  `GET /api/geo/overview` counts their devices up and down
  (`routes/db/geolocation.py`), but nothing draws them: the topology and
  floor plans place devices, no page places sites on a map with their
  health state (the up / down counts read `hosts.status`, not
  `host_health`), and a site opens no list of its flagged devices. *Why: SolarWinds'
  worldwide map is the NOC's first screen for multi-site networks.* Extends:
  **Geolocation and floor plan mapping**.
  Part 1 of 3 done 2026-12-16: `GET /api/geo/overview` states each site by the
  health of its readable hosts (`health_state`, `health_counts`; the pin counts
  follow it); files: `netcontrol/routes/geolocation.py`,
  `routes/db/geolocation.py`, `tests/test_geolocation.py`, `docs/floor-plan.md`,
  `CHANGELOG.md`.
  Part 2 of 3 done 2026-12-16: **Floor Plans > Site map** (`/floor-plan/map`)
  draws located sites in their health state over a rough built-in outline and
  lists the unlocated ones; files: `netcontrol/static/frontend/src/`
  `pages/FloorPlan/SiteMap.tsx`, `siteGeography.ts`, `worldOutline.ts`,
  `SiteMap.test.tsx`, `FloorPlan.tsx`, `api/floorPlan.ts`,
  `lib/breadcrumbs.ts`, `App.tsx`, `docs/floor-plan.md`, `CHANGELOG.md`.
  *Done 2026-12-16 (part 3 of 3): a site's marker or listed name opens its
  down, unreachable, critical and warning devices (`?site=<id>`), from
  `GET /api/geo/sites/{site_id}/flagged-hosts`, which evaluates health as the
  map counts do and includes reasons only with Monitoring access. The same
  permission gates links to the device and the reason; files: `netcontrol/routes/geolocation.py`,
  `routes/db/geolocation.py`, `tests/test_geolocation.py`,
  `netcontrol/static/frontend/src/` `pages/FloorPlan/SiteFlaggedModal.tsx`,
  `SiteMap.tsx`, `siteGeography.ts`, `SiteMap.test.tsx`, `api/floorPlan.ts`,
  `lib/clickable.ts`, `components/Modal.tsx` (focus returns to the marker),
  `docs/floor-plan.md`, `agent-index/frontend/monitoring-ux.md`, `CHANGELOG.md`.*
  Left: the outline is hand-picked points; a detailed one needs a map data
  package (a dependency choice).
- [x] **MP-14 [S]: Drill-down remnants** - left by MC-06, MC-14, MC-18:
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
  *Part 1 of 4 done 2026-12-16: the Route Snapshots dialog links the device
  name to its Overview; files: `netcontrol/static/frontend/src/pages/Monitoring/`
  `RouteSnapshotsModal.tsx`, `monitoringRules.test.tsx`, `docs/monitoring.md`,
  `agent-index/frontend/monitoring-ux.md`, `CHANGELOG.md`.*
  *Part 2 of 4 done 2026-12-16: old Graph Templates, Host Templates and
  Graph Trees links scroll to their headings after the target and earlier
  lists settle; files: `netcontrol/static/frontend/src/App.tsx`,
  `pages/Monitoring/GraphsTab.tsx`, `configureTabs.ts`, `ConfigureTab.test.tsx`,
  `monitoringRoutes.test.tsx`, `pages/GraphTemplates/GraphTemplatesTab.tsx`,
  `HostTemplatesTab.tsx`, `GraphTreesTab.tsx`, `docs/graph-templates.md`,
  `agent-index/frontend/monitoring-ux.md`, `CHANGELOG.md`.*
  *Part 3 of 4 done 2026-12-16: the rules checks cover virtualized Inventory
  rows and the Meraki-only topology pane. In a running app, scrolling mounts
  the target host row, Enter opens its inventory panel and its name opens the
  device Overview with Monitoring access. Meraki's expanded view keeps its
  filter and returns focus on Escape; its entity link opens state, why and
  history. Files: `pages/Inventory/Inventory.tsx`, `pages/Topology/MerakiDetails.tsx`,
  `pages/Monitoring/monitoringRules.test.tsx` (under `netcontrol/static/frontend/src/`),
  `.claude/skills/verify-plexus/features/monitoring-drilldown.md`,
  `agent-index/frontend/monitoring-ux.md`, `docs/core-concepts.md`,
  `docs/meraki-topology.md`, `CHANGELOG.md`.*
  *Done 2026-12-16: part 4 of 4. Problems only checks live reasons on
  scoped host and group ids and fetches poll values only for the page.
  On 30,000 invented hosts (one poll each, 600 with a warning), median of
  five warm requests alternating old and new: `problems=true` 911 to 274 ms,
  with `all_hosts` and `with_total` 910 to 214 ms; scoped to 15,000 hosts
  at offset 150, 660 to 346 ms. Responses matched, including totals and
  order. The page costs one extra query, not one per host. The covering
  guidance scan distinguishes channel-only notices (including reports)
  from stored alerts. Files: `routes/db/monitoring.py`,
  `netcontrol/routes/monitoring.py`, `netcontrol/host_health.py`,
  `tests/test_host_health.py`, `tests/test_alert_guidance.py`, `docs/monitoring.md`,
  `agent-index/frontend/monitoring-ux.md`, `agent-index/known-issues.md`,
  `CHANGELOG.md`.*

### Bugs (second review)

- [x] **MP-15 [M]: IPFIX is decoded** - `parse_netflow_v9`
  (`netcontrol/routes/flow_collector.py`) takes only set ID 0 as a template
  set; IPFIX sends templates in set 2 and options templates in set 3, so no
  IPFIX template is stored and every IPFIX data set is skipped.
  `_nf9_store_template` adds the variable-length marker (65535) into the
  record length, and enterprise-bit field specifiers are not parsed.
  `docs/flow-collector.md` shows a `summary_retention_days` setting that does
  nothing. **Finish:** hand-built IPFIX packets (template set 2, a
  variable-length field, an enterprise field, an options set skipped cleanly)
  give flow records in `tests/test_flow_collector.py`; NetFlow v9 unchanged;
  the docs say what is decoded and the dead setting is gone or works.
  *Done 2026-12-12: IPFIX template sets (2) are cached and options template sets (3)
  read and skipped (they drop a flow template of their ID); variable-length fields
  decode per record (the marker counts 1 byte toward the minimum record); enterprise
  specifiers are parsed (4-byte PEN) and their values not kept; v9 vendor types
  above 32767 stay 4-byte specifiers; IPFIX rows are `flow_type` `ipfix`.
  `summary_retention_days` works (it drains the `flow_summaries` an older release
  wrote): kept, said so, and dropped from the PUT example. New section "What is
  decoded" and a Retention heading in the flow guide. Files:
  `netcontrol/routes/flow_collector.py`, `tests/test_flow_collector.py`,
  `tests/test_flow_collector_limits.py`, `docs/flow-collector.md`,
  `docs/network-tools.md`, `CHANGELOG.md`, `TODO.md`.*
- [x] **MP-16 [S]: A rule fires only on a value the poll read** -
  `_evaluate_alerts_for_poll` (`netcontrol/routes/monitoring.py`) triggers on
  `_metric_value_from_poll`, which gives 0 for `route_count`, `if_up`,
  `uptime`, `interface_down` and `vpn_down` the poll did not read; only the
  resolve path uses `_metric_read_from_poll`. The rule create and update
  endpoints accept an unknown `severity`, `escalate_to`, `rule_type` and
  `metric` (a misspelled metric never fires). **Finish:** a rule
  `route_count < 10` raises nothing on a failed poll or one without the CLI
  part, the per-interface rules hold the same, and a rule with an unknown
  metric, severity or type is refused with a 400 naming the field.
  *Done 2026-12-12: user rules fire and resolve on `_metric_read_from_poll`
  (per-interface rules already needed an interface table read; tested);
  `_validate_alert_rule_fields` refuses a metric `_is_rule_metric` does not
  know and a `severity` / `escalate_to` outside info, warning, critical or a
  `rule_type` other than threshold, 400 naming the field. Test poll fixtures
  that lacked `poll_status` / `routes_read` now carry them. Files:
  `netcontrol/routes/monitoring.py`, `tests/test_alert_lifecycle.py`,
  `tests/test_interface_rules.py`, `tests/test_monitoring_api.py`,
  `tests/test_monitoring.py`, `tests/test_apc_ups.py`,
  `tests/test_environment_health.py`, `tests/test_module_health.py`,
  `tests/test_synology_nas.py`, `docs/monitoring.md`,
  `agent-index/backend/monitoring.md`,
  `.claude/skills/add-monitoring-metric-or-alert/SKILL.md`, `CHANGELOG.md`.*
- [x] **MP-17 [S]: An escalation is heard** - `db.escalate_alert`
  (`routes/db/monitoring.py`) only updates the row; `_run_alert_escalation`,
  the warn-to-breach step of `_raise_sla_alert` and
  `ipam_snapshots.evaluate_fill_alerts` send nothing, and a channel's
  severity floor is checked only when the alert is created. **Finish:** an
  escalation sends an `escalated` notice to the alert's channels with the
  floor checked against the new severity, written to the alert's notice
  timeline, once per escalation; tested for all three callers.
  *Done 2026-12-12: `db.escalate_alert` changes a row only when it is not
  already escalated to that severity (returns whether it did) and hands the
  alert-created hook one `event: escalated` notice (new severity, which the
  channel floor checks; `previous_severity`; the rule's `channel_ids`); the
  channels record it on the notice timeline as `escalated` and title it
  ESCALATED (webhook `monitoring.alert.escalated`); the escalation pass
  counts only what it escalated; IPAM fill escalation passes its new text
  and no longer also sends a channel-only notice; the alert page timeline
  says "Escalation notice sent on". Files: `routes/db/monitoring.py`,
  `netcontrol/routes/notification_channels.py`,
  `netcontrol/routes/monitoring.py`, `netcontrol/ipam_snapshots.py`,
  `netcontrol/static/frontend/src/pages/Monitoring/alertDetailParts.ts`
  (+ `.test.ts`), `netcontrol/static/frontend/src/api/monitoring.ts`,
  `tests/test_alert_escalation_notice.py` (new),
  `tests/test_ipam_snapshot_schedule.py`, `docs/alert-notification-channels.md`,
  `docs/monitoring.md`, `docs/sla-monitoring.md`, `docs/ipam.md`,
  `agent-index/backend/monitoring.md`, `CHANGELOG.md`.*
- [x] **MP-18 [S]: Retention keeps open alerts** -
  `delete_old_monitoring_alerts` deletes on `created_at` alone, so an alert
  open or acknowledged-and-held for longer than `retention_days` is deleted
  and raised again (`tests/test_retention_latest_rows.py` asserts the
  delete). **Finish:** only resolved or cleared alerts are deleted, by the
  time they closed; the test asserts an open and a held alert survive.
  *Done 2026-12-12: retention deletes only closed alerts (acknowledged, and
  not held: an `auto_clear` alert needs `cleared_at`), aged by `cleared_at`
  for a source-cleared alert, else `acknowledged_at` (older rows fall back
  to `last_seen_at`, `created_at`); the test asserts open, held, recently
  closed and recently cleared alerts survive. Files: `routes/db/monitoring.py`,
  `tests/test_retention_latest_rows.py`, `docs/monitoring.md`,
  `agent-index/backend/monitoring.md`, `CHANGELOG.md`, `TODO.md`.*
- [x] **MP-19 [M]: Interface counters are never invented** - a counter column
  the walk did not return is stored as 0 (`_column_int`), so the next poll's
  delta is the whole counter; `_counter_delta` reads any drop below 2^32 as a
  32-bit wrap even for 64-bit counters; topology discovery writes 32-bit
  `ifInOctets` into the same `interface_stats` row; `compute_interface_rates`
  divides by the time the result was processed, not the time the counters
  were read. **Finish:** an unread column gives no rate and leaves the stored
  counter; a drop on a 64-bit counter is a reset (no rate that poll); the two
  writers cannot share a baseline; the poll result carries its read time and
  the rate uses it; each case tested in `tests/test_metrics_rate_calc.py`.
  *Done 2026-12-12: an unread counter is None (poll, remote poller protocol, topology
  walk), gives no rate and leaves the stored counter and its time; `_counter_delta`
  takes `bits` (64 for octets: a drop is a reset; 32 for errors); `interface_stats`
  gains `counter_source` (migration 0193): a writer change starts a new baseline, the
  poll rates only against its own rows, discovery leaves a poll row under an hour old;
  the poll result carries `read_at` (remote: its own or the entry's poll time), rates
  and stored `polled_at` use it. Files: `netcontrol/routes/metrics_engine.py`,
  `netcontrol/routes/monitoring.py`, `netcontrol/routes/topology.py`,
  `netcontrol/routes/snmp.py`, `netcontrol/remote_poller_protocol.py`,
  `netcontrol/routes/remote_pollers.py`, `routes/db/topology.py`, `routes/db/metrics.py`,
  `routes/database.py`, `routes/migrations/0193_interface_counter_source.py`,
  `tests/test_metrics_rate_calc.py`, `tests/test_billing_interface_match.py`,
  `tests/test_snmp_interface_join.py`,
  `docs/monitoring.md`, `agent-index/backend/monitoring.md`, `CHANGELOG.md`, `TODO.md`.*
- [x] **MP-20 [M]: A poll that did not happen is seen** - a poll that times
  out or raises in `_poll_target` writes no row, `_POLL_BACKOFF` then skips
  the host for up to 8 cycles, `host_health` has no stale reason and SLA
  counts stored rows only, so a hung host reads up. **Finish:** such a poll
  stores a row with its status, counts towards `host_down_after_polls` and
  SLA, and a host not polled for a set number of its intervals carries a "not
  polled since" health reason and one alert that resolves on the next good
  poll; hosts in mode `source` / `off` and remote-poller hosts are not
  flagged by the central server's absence.
  *Done 2026-12-12: a timed-out, failed or backoff-skipped poll stores a
  failed row (central and remote poller), counted by down detection and SLA;
  new `not_polled` alert (setting `not_polled_after_intervals`, default 3)
  shown as a health reason, resolved after a good poll, never for
  source/off/remote hosts; files: netcontrol/poll_staleness.py,
  netcontrol/routes/monitoring.py, netcontrol/remote_poller.py,
  netcontrol/alert_guidance.py, netcontrol/routes/state.py,
  routes/db/poll_intervals.py, frontend src/api/settings.ts and
  src/pages/Settings/MonitoringTab.tsx, tests/test_poll_staleness.py,
  docs/monitoring.md, docs/sla-monitoring.md, docs/api-reference.md,
  agent-index/backend/monitoring.md, CHANGELOG.md.*
- [x] **MP-21 [M]: CPU and memory are read right** - `_poll_host_monitoring`
  takes the first walked row (`next(iter(...))`): one CPU of many, the first
  `hrStorage` row whether or not it is RAM, used and size divided as bytes
  though they are allocation units. *Unverified:* Juniper `jnxOperating*`
  reads a chassis row (0%); Fortinet OIDs ending `.0` are walked and return
  nothing; an interface walk stops at `max_rows=500`. **Finish:** mocked
  walks per vendor family of `VENDOR_OID_DEFAULTS` prove each reading; CPU is
  the mean of the processor rows with the per-CPU values kept; memory is the
  RAM row times its allocation unit; a chassis with more than 500 interfaces
  is read whole or the cut is reported in the poll.
  *Done 2026-12-12: proved by invented walks, one test per family of
  `VENDOR_OID_DEFAULTS`: the first-row CPU and memory, the hrStorage first
  row and units, the Juniper chassis row (0%) and the Fortinet `.0` walks
  (nothing; also Cisco `avgBusy5`) were bugs. The 500-row cut held for
  SNMPv1 walks only (`_snmp_walk`'s `max_rows` counts GETBULK replies of up
  to 25 rows on v2c/v3). New `netcontrol/cpu_memory.py`: CPU is the mean of
  the processor rows (Juniper: Routing Engine rows), kept per row as
  `cpu_per_cpu` and metric `cpu_core_percent`; memory is the RAM row times
  its unit (Juniper Routing Engine buffer, Fortinet usage with capacity);
  `.0` scalars walked from their object OID. Interface columns read up to
  10,000 rows, a cut said in `poll_error` (Poll history: partial). Left:
  central refuses a remote poller's result above 4,096 interfaces
  (`MAX_INTERFACES`). Files: `netcontrol/cpu_memory.py`,
  `netcontrol/routes/monitoring.py`, `netcontrol/routes/metrics_engine.py`,
  `netcontrol/remote_poller_protocol.py`,
  `netcontrol/static/frontend/src/pages/DeviceDetail/PollHistory.tsx`,
  `tests/test_cpu_memory_reads.py`, `tests/snmp_health_fakes.py`,
  `tests/test_synology_nas.py`,
  `docs/monitoring.md`, `docs/vendor-monitoring-coverage.md`,
  `agent-index/backend/monitoring.md`, `CHANGELOG.md`.*
- [x] **MP-22 [M]: Baselines learn from data that exists** -
  `compute_baselines_for_host` (`netcontrol/routes/baseline_alerting.py`)
  reads `learning_days` (14) of raw `metric_samples`, which are kept 48 hours
  (`RAW_SAMPLE_RETENTION_HOURS`); `evaluate_baseline_alerts_for_poll` ignores
  group suppressions, passes no hostname and reads the host once per rule.
  **Finish:** baselines are learned from the hourly rollups over the whole
  window, a bucket with fewer than `min_samples` raises nothing, a group
  suppression holds, the notice names the host, one host read per poll.
  *Done 2026-12-13: baselines pool the hourly rollups of the window (new
  `metric_rollups.val_stddev`, migration 0194; a rollup without it reads its
  spread from p95) plus the raw hours not rolled up (`get_metric_hours`); a
  window longer than the 30-day hourly retention learns from those 30 days;
  `baseline_reading` takes the rule's `min_samples`; the poll passes its host
  row and suppressions (group and global suppressions hold, hostname on the
  alert, no host read). Files: `netcontrol/routes/baseline_alerting.py`,
  `netcontrol/routes/monitoring.py`, `routes/db/metrics.py`,
  `routes/database.py`, `routes/migrations/0194_metric_rollup_stddev.py`,
  `tests/test_baseline_learning.py`, `docs/monitoring.md`, `CHANGELOG.md`.*
- [x] **MP-23 [S]: Suppression, SLA alerts and MTTR agree** - *unverified:*
  `_raise_sla_alert` passes no `hold_acknowledged` or cooldown, so an
  acknowledged breach may open a new alert each SLA cycle;
  `netcontrol/routes/services.py` and `netcontrol/hardware_lifecycle.py`
  raise without a suppression check; `get_sla_summary` measures MTTR to
  `acknowledged_at`; `docs/monitoring.md` says maintenance windows apply to
  `qos_class_drops` (they silence nothing until MP-35). **Finish:** an
  acknowledged SLA breach stays one alert while the breach lasts; both
  producers honour suppressions; MTTR runs to the clear time and MTTA to the
  operator acknowledgement; the doc line is true.
  *Done 2026-12-13: confirmed by failing tests first. `_raise_sla_alert` passes
  `hold_acknowledged` (an acknowledged breach counts on its alert until met);
  service status and SLA alerts check `alert_suppressed` (global, by metric;
  a silenced status alert is sent after the suppression ends); the lifecycle
  check matches `suppression_active` by host, group and metric and reports
  `suppressed` (the producer is `netcontrol/routes/hardware_lifecycle.py`;
  `lifecycle_hosts` returns `group_id`); `get_sla_summary` and
  `get_sla_host_detail` share `_alert_response_columns`: MTTR to the clear
  time (or the closing acknowledgement of an alert nothing clears), new
  `mtta_minutes` to an operator acknowledgement, shown on the SLA tab;
  `docs/monitoring.md` no longer says maintenance windows silence
  `qos_class_drops`. Files: `netcontrol/routes/monitoring.py`,
  `netcontrol/routes/services.py`, `netcontrol/routes/hardware_lifecycle.py`,
  `routes/db/monitoring.py`, `routes/db/hardware_lifecycle.py`,
  `netcontrol/static/frontend/src/api/monitoring.ts`,
  `netcontrol/static/frontend/src/pages/Monitoring/SlaTab.tsx`,
  `SlaTab.test.tsx`, `tests/test_sla_evaluation.py`, `tests/test_services.py`,
  `tests/test_hardware_lifecycle.py`, `tests/test_sla_summary.py`,
  `docs/monitoring.md`, `docs/sla-monitoring.md`, `docs/service-monitoring.md`,
  `docs/hardware-lifecycle.md`, `docs/api-reference.md`, `CHANGELOG.md`.*
- [x] **MP-24 [S]: One open alert per key** - `create_monitoring_alert` does
  a SELECT then an INSERT and `idx_monitoring_alerts_open_dedup` is not
  unique, so two processes (or two coroutines) can open the same alert and
  notify twice. **Finish:** a migration merges existing duplicates and makes
  the open-key index unique; a concurrent create of one key gives one row and
  one notice (tested).
  *Done 2026-12-13: migration 0195 keys open alerts that had no dedup key,
  merges the open duplicates of a key into the newest (summed count,
  earliest start; the others closed `auto-resolved (duplicate of alert
  <id>)`) and makes the index unique (unique in the base schema too).
  `create_monitoring_alert` always sets the key, counts occurrences in the
  UPDATE, and a create that loses the race (unique violation on its insert
  or cooldown reopen) rolls back and counts on the open alert without a
  notice (`_bump_or_continue_alert`). Coroutines in one process share a
  serialized connection, so the lost race is tested by a lookup made to miss
  the open row; files: `routes/db/monitoring.py`, `routes/database.py`,
  `routes/migrations/0195_alert_open_key_unique.py`,
  `tests/test_alert_open_key_unique.py`, `docs/monitoring.md`,
  `agent-index/backend/monitoring.md`, `CHANGELOG.md`.*
- [x] **MP-25 [S]: Dashboard panel bugs, write controls, stale docs** - a
  `$host` panel asks for `host=$host` until a host is picked (the variable's
  default is never applied), `PanelModal.tsx` drops a panel's `group` on
  save, custom panels never refresh (`Panel.tsx`); Poll Now, Acknowledge and
  the rule buttons show to a user without `monitoring.write` (known-issues
  row); `docs/graph-templates.md` names three removed sub-tabs;
  `docs/path-trace.md` says learned routes are not collected (true of API
  sources only); the audit Phase 6 and 10 items, **Chart-axis timestamp
  shift** and **Topology export** are partly done. **Finish:** each fixed
  with a vitest where it is code, the known-issues row deleted, the stale
  items reworded to what is left.
  *Done 2026-12-13: a dashboard variable takes its default until one is
  picked and an unknown `$name` gives every host; an edit keeps the panel's
  group and grid place (and a modal mounted open now seeds its form);
  custom panels and their markers refresh every 60 s; the monitoring write
  controls (Poll Now, Acknowledge, Suppress, metric / syslog / trap rule and
  suppression controls, Create rule) hide without `monitoring.write`; the
  known-issues row deleted; `docs/graph-templates.md` names the Graphs
  sections, `docs/path-trace.md` says learned routes are missing from API
  sources only; audit Phase 6 and Chart-axis timestamp shift ticked (built),
  audit Phase 10 and Topology export reworded to what is left; files:
  `pages/Dashboard/{helpers.ts,Panel.tsx,PanelModal.tsx,DashboardViewer.tsx,customPanels.test.tsx}`,
  `pages/Monitoring/{AlertsTab,AlertDetail,DevicesTab,RulesTab,SyslogRulesTab,TrapRulesSection,SyslogActivitySection,SuppressionsTab}.tsx`,
  `pages/Monitoring/{AlertsTab,AlertDetail,DevicesTab,RulesTab}.test.tsx`,
  `pages/Monitoring/ruleWriteControls.test.tsx` (under `netcontrol/static/frontend/src/`),
  `docs/dashboard.md`, `docs/monitoring.md`, `docs/graph-templates.md`,
  `docs/path-trace.md`, `agent-index/known-issues.md`, `CHANGELOG.md`,
  `TODO.md`.*

### Scale and operation (second review)

- [x] **MP-26 [M]: Plexus reports its own poller** - nothing stores how long
  a sweep took, how many hosts were due, late, failed or backed off, or when
  each background loop last finished; `/api/health` probes the database
  only. **Finish:** per-sweep figures and a heartbeat per loop are stored, a
  System health view (Settings or Monitoring > Configure) shows them with the
  receiver drop counts and queue depths, an admin-readable API returns them,
  and an alert is raised when the poll loop has not finished a sweep in a set
  number of intervals. *Why: SolarWinds' polling engine status and Catalyst
  Center's system health say when monitoring itself is behind.*
  *Done 2026-12-13: every sweep (scheduled or manual) stores its duration and
  host counts (targets, due, polled, failed, backed off, late, not due, remote)
  in `poll_sweeps`; the poll loop, escalation, SLA rollup, baseline, watchdog
  and every `run_on_schedule` loop store a heartbeat in `loop_heartbeats`
  (`poller_health.timed_pass`), and every lifespan task's state is listed;
  Settings > System > System health shows them with the receiver drop counts
  and the delivery queue depths; `GET /api/admin/system-health` (admin);
  `poller_watchdog_loop` raises one critical `poller_behind` alert (subject
  `system`) after `poll_behind_after_intervals` (default 3) intervals without a
  finished sweep. Files: `netcontrol/poller_health.py`, `routes/db/poller_health.py`,
  `routes/migrations/0196_poller_health.py`, `routes/database.py`,
  `routes/db/monitoring.py`, `netcontrol/routes/monitoring.py`,
  `netcontrol/routes/state.py`, `netcontrol/routes/admin.py`,
  `netcontrol/routes/flow_collector.py`, `netcontrol/schedule_wake.py`,
  `netcontrol/app.py`, `netcontrol/alert_guidance.py`, `tests/test_poller_health.py`, frontend
  `src/api/systemHealth.ts`, `src/api/settings.ts`,
  `src/pages/Settings/{SystemHealthSection.tsx,SystemHealthSection.test.tsx,systemHealth.ts,Settings.tsx,Settings.test.tsx,MonitoringTab.tsx}`,
  `src/lib/healthReason.ts`, `src/pages/Monitoring/helpers.ts`, `docs/monitoring.md`,
  `docs/api-reference.md`, `DATA_RETENTION.md`, `CHANGELOG.md`,
  `agent-index/backend/monitoring.md`, `.claude/skills/add-background-loop/SKILL.md`.
  Left: the other background loops (discovery, collectors, syncs, drift,
  backups, compliance, metrics downsampling, FDM poll) report only their task
  state, in the process that started them; they store no pass heartbeat until
  each wraps its pass in `timed_pass`.*
- [x] **MP-27 [L]: The poller keeps its interval** - `poll_concurrency` (16)
  and the per-host timeout are not in `_sanitize_monitoring_config`
  (`netcontrol/routes/state.py`), so no admin can set them; results are
  processed one at a time (`_run_monitoring_poll_once`); the loop sleeps the
  interval after the sweep; retention deletes run inside the sweep and one
  failure skips the rest for an hour. Needs MP-26. **Finish:** both are
  settings with bounds; results are processed by several workers with the
  per-host order kept; the next sweep is timed from the start of the last;
  retention has its own loop and one failed table does not stop the others;
  a test with 2,000 simulated hosts shows the sweep inside its interval, the
  measured figures in the Done note.
  *Done 2026-12-13: `poll_concurrency` (default 16, 1 to 256) and
  `per_host_timeout_seconds` (default 90, 5 to 3600) are bounded settings
  (`_sanitize_monitoring_config`, Settings > Monitoring **Devices polled at
  once**, **Device poll timeout (s)**; the remote poller's bounds); results go
  to up to 8 workers (`_result_worker_count`), a host always to the same one,
  and `_HOST_STORE_ORDER` keeps a host's results in poll order across the
  scheduled sweep and Poll Now; `_poll_sleep_seconds(elapsed)` times the next
  sweep from the start of the last (0 after an overrun); retention is
  `_monitoring_retention_loop` (300 s after start, then hourly, claimed once
  per interval across processes, polling on or off), one `try` per table in
  `run_retention_cleanup`. Measured (`test_a_2000_host_sweep_stays_inside_its_interval`,
  this Windows box, 2,000 hosts, 50 ms poll, 10 ms store, 64 at once, 10 s
  interval): 4.06 s with 8 workers, 31.5 s with 1 (the old serial store);
  polls alone 1.56 s. Files: `netcontrol/routes/monitoring.py`,
  `netcontrol/routes/state.py`, `netcontrol/app.py`, `tests/test_poll_intervals.py`,
  `tests/test_retention_latest_rows.py`, `tests/test_topology_availability.py`,
  `tests/test_monitoring_api.py`, `tests/test_poll_engine_and_cli_cadence.py`,
  `tests/test_host_address_collection_paths.py`, frontend `src/api/settings.ts`,
  `src/pages/Settings/{MonitoringTab.tsx,MonitoringTab.test.tsx}`,
  `docs/monitoring.md`, `docs/api-reference.md`, `DATA_RETENTION.md`,
  `CHANGELOG.md`, `agent-index/backend/monitoring.md`.
  Left: the SSH thread pool and the default executor are sized from
  `poll_concurrency` at start only, so a raise applies to SSH reads after a
  restart.*
- [x] **MP-28 [M]: Notices survive a restart** - each channel's queue is in
  memory (`netcontrol/routes/notification_channels.py`): lost on restart and
  when a channel is edited (`apply_channels`), oldest dropped when full
  whatever its severity, drops not in `monitoring_alert_notifications`, and
  one dead endpoint holds its channel about a minute per alert. **Finish:** a
  stored outbox claimed by row, highest severity first, several sends per
  channel at once, every drop and give-up on the alert's timeline; a restart
  mid-delivery sends each notice once.
  *Done 2026-12-13: notices wait in a stored outbox (`notification_outbox`,
  migration 0197, queries in `routes/db/notification_outbox.py`), one row per
  notice and channel; each channel's sender claims rows with a lease
  (`claimed_by`, `claimed_until`, `FOR UPDATE SKIP LOCKED`), highest severity
  first, and sends up to `concurrency` (1-16, default 4) at once; a failed
  send frees its row until its backoff is due, so it no longer holds the
  channel; a full channel drops its lowest-severity oldest notice; a channel
  edit keeps its notices, a removed channel drops them; every drop is a
  timeline row (`attempts` 0, the alert page says "dropped on"); a stopped
  sender frees the rows it held, so a restart mid-delivery sends each notice
  once (test). `_config_changed` now also compares `name`, `relay_url` and
  `relay_token` (a relay edit was not applied until restart). Left: a
  process that dies between a send and the row's removal sends that notice
  again after the 5-minute lease; a floor-filtered notice stays a counter,
  not a timeline row; `concurrency` is an API field, not in the channel form.
  Files: `netcontrol/routes/notification_channels.py`,
  `routes/db/notification_outbox.py`, `routes/migrations/0197_notification_outbox.py`,
  `routes/database.py`, `tests/test_notification_channels.py`,
  `netcontrol/static/frontend/src/pages/Monitoring/alertDetailParts.ts` (+ test),
  `netcontrol/static/frontend/src/api/settings.ts`,
  `netcontrol/static/frontend/src/pages/Settings/DeliveryTargets.tsx` and
  `NotificationsTab.tsx` (queue size help), `CHANGELOG.md`,
  `docs/alert-notification-channels.md`, `agent-index/backend/monitoring.md`.*
- [x] **MP-29 [M]: A remote poller's outage is backfilled** - the results
  route (`netcontrol/routes/remote_pollers.py`) keeps the newest result per
  host and counts the rest `superseded`; `create_monitoring_poll` stamps the
  central server's time; every batch runs the whole fleet's
  `_evaluate_host_reachability`. **Finish:** every buffered result is stored
  under the poller's read time, in order, with rates and availability worked
  out from those times; reachability is evaluated once per interval;
  `docs/remote-pollers.md` Limits is true.
  *Done 2026-12-13: the results route stores every result of a host oldest
  first through `_process_poll_result(backfill=True)`: poll row
  (`create_monitoring_poll(polled_at=)`), availability transitions,
  metric samples and `interface_ts` under the read time; rates were already
  read-time based. Only the newest result per host is evaluated for alerts
  (`evaluate=`); a result not newer than the host's newest stored poll, or
  older than `MAX_BUFFER_PER_HOST` + 1 intervals, is `stale`;
  `superseded` now counts a duplicate poll in one request. The route runs
  `evaluate_host_reachability_if_due` (once per global interval).
  `MAX_BUFFER_PER_HOST` moved to the protocol module. Files:
  `netcontrol/routes/remote_pollers.py`, `netcontrol/routes/monitoring.py`,
  `netcontrol/routes/metrics_engine.py`, `netcontrol/remote_poller.py`,
  `netcontrol/remote_poller_protocol.py`, `routes/db/monitoring.py`,
  `routes/db/metrics.py`, `routes/db/poll_intervals.py`,
  `tests/test_remote_pollers.py`, `docs/remote-pollers.md`,
  `docs/api-reference.md`, `agent-index/backend/monitoring.md`,
  `CHANGELOG.md`.*
- [x] **MP-30 [M]: SLA uptime is time** - host SLA is successful polls over
  total polls (`get_sla_host_metrics`), so unpolled time counts for nothing,
  a manual poll adds weight, a changed interval re-weights the window and the
  figure disagrees with the Availability summary; "jitter" is the spread of
  round-trip time across polls. Needs MP-20. **Finish:** host uptime is
  time-weighted from `availability_transitions` as a topology entity's is,
  time with no data is shown as unknown and left out, both views give one
  figure for one host and window, and the guide's SLA table and
  `docs/sla-monitoring.md` say so.
  *Done 2026-12-13: host uptime is time-weighted from the host's
  `availability_transitions` by one shared function (`time_weighted_uptime`,
  moved from the topology module, which keeps `topology_uptime` as its
  alias; `get_host_uptime` / `host_state_history` in `routes/db/metrics.py`),
  read by the SLA summary, the SLA targets, the per-day SLA detail, the
  Availability summary and the availability report, so they give one figure
  (tested side by side); poll counts stay. Unknown time (before the first
  state, and a host flagged `not_polled`: `poll_staleness.mark_unknown`
  records an `unknown` transition one interval after its last poll) is left
  out and returned as `unknown_seconds`, shown in a new Unknown column of the
  SLA and Devices tables; no known state gives `uptime_pct` null (target
  `no_data`, averages over the known hosts). `get_down_host_states`, the service
  member state and the Devices current state skip `unknown` rows, so a down
  host not polled stays down (an up one reads unknown, "not polled"). The Availability
  summary also stops treating the time before a window's first change as up
  when the window opened in an outage. Jitter stays the spread across polls
  (said in the doc). Left: a host of a remote poller that is offline gets
  no unknown time (its results are backfilled when it reconnects); an
  outage interrupted by unknown time counts as two outages. Files:
  `routes/db/metrics.py`, `routes/db/monitoring.py`, `routes/db/reporting.py`,
  `routes/db/topology_availability.py`, `routes/db/services.py`,
  `netcontrol/poll_staleness.py`, `netcontrol/service_status.py`,
  `tests/test_services.py`, `docs/service-monitoring.md`,
  `netcontrol/static/frontend/src/api/monitoring.ts`,
  `netcontrol/static/frontend/src/pages/Monitoring/helpers.ts`,
  `netcontrol/static/frontend/src/pages/Monitoring/AvailabilityTab.tsx`,
  `netcontrol/static/frontend/src/pages/Monitoring/AvailabilityTab.test.tsx`,
  `netcontrol/static/frontend/src/pages/Monitoring/SlaTab.tsx`,
  `tests/test_sla_evaluation.py`, `tests/test_poll_staleness.py`,
  `tests/test_metrics_set_based_queries.py`, `docs/sla-monitoring.md`,
  `docs/monitoring.md`, `agent-index/backend/monitoring.md`, `CHANGELOG.md`.*
- [x] **MP-31 [M]: Receivers under load, hot queries** - traps and syslog
  share one 10,000-event buffer that drops the newest
  (`_TRAP_EVENT_BUFFER_MAX`), so a syslog flood drops link-down traps;
  `MAX_TRACKED_SOURCES` (4,096) is below a large fleet. *Unverified (no
  EXPLAIN run):* `get_down_host_states` orders by `id` on an index that
  cannot serve it and `get_last_availability_states` groups over 400 days of
  transitions twice per host per poll. **Finish:** traps and syslog have
  their own buffers and drop counts, the source table scales with the
  inventory, and the two queries have an EXPLAIN on a seeded scratch database
  before and after in the Done note, with an index or a last-state table
  where the plan was a scan.
  *Done 2026-12-13: traps and syslog queue in `_trap_event_buffer` and
  `_syslog_event_buffer` (10,000 each) with their own drop counts
  (`trap_events_dropped`, `syslog_events_dropped`, `*_events_pending`; the
  Syslog & Traps settings show both); the rate-limit table holds one bucket per
  inventory address plus `MAX_TRACKED_SOURCES` (`tracked_sources_cap`,
  `max_tracked_sources`). EXPLAIN (ANALYZE, BUFFERS) on a seeded scratch
  database (2,000 hosts, 2.4 million transitions over 400 days, 100 polls
  each, warm cache), before -> after index `idx_avail_transitions_entity`
  (`host_id, entity_type, entity_id, id`, migration 0198):
  `get_down_host_states` 546 ms, 411,562 buffers, a bitmap heap scan of all
  200 host transitions per host plus a top-N sort -> 41 ms, 11,233 buffers,
  an index scan backward reading the newest entry per host;
  `get_last_availability_states` host 0.36 ms, 208 buffers (bitmap heap
  scan of all 200 rows) -> 0.11 ms, 8 buffers, and interface 0.57 ms, 233
  buffers (bitmap heap scan of 1,000 rows) -> 0.37 ms, 210 buffers (an
  index-only scan, no heap rows; the rest are the 50 newest rows). Query
  text unchanged; a last-state table was not needed. Files:
  `netcontrol/routes/metrics_engine.py`, `netcontrol/listener_sources.py`,
  `routes/database.py`, `routes/migrations/0198_availability_entity_index.py`,
  `netcontrol/static/frontend/src/pages/Settings/EventReceiversTab.tsx`,
  `netcontrol/static/frontend/src/api/settings.ts`,
  `tests/test_availability_state_index.py`, `tests/test_listener_sources.py`,
  `tests/test_event_receivers_config.py`, `tests/test_syslog_stream.py`,
  `tests/test_opnsense_filterlog.py`, `tests/test_trap_authentication.py`,
  `docs/administration.md`, `docs/snmp-traps.md`,
  `agent-index/backend/monitoring.md`, `CHANGELOG.md`.*
- [x] **MP-32 [L]: Two servers are safe** - the poll, escalation, retention,
  SLA, baseline and downsampling loops claim nothing, so a second process on
  one database doubles polls, transitions and notices; there is no standby.
  Needs MP-24. **Finish:** each loop claims its pass or its hosts in the
  database (`claim_scheduled_run`, row claims), a test runs two loop
  instances on one database and gets one set of rows, and
  `deploy/DEPLOYMENT.md` says how to run an active and a standby server.
  *Done 2026-12-13: the sweep claims each due host in `monitoring_poll_claims`
  (`db.claim_poll_hosts`, held its interval less 10 s; a manual poll claims
  outright) and runs the fleet checks only where it claimed hosts; escalation,
  SLA, baseline and retention passes and the hourly, daily, retention and
  minute passes of the downsampling loop take `claim_scheduled_run` with
  `schedule_wake.claim_gap`; `tests/test_standby_server.py` runs two servers'
  state on one database (one set of polls and transitions, takeover after the
  active stops, one escalation, one pass per loop); the deployment guide has
  "Active and standby servers". Retention's claim gap is unchanged for its
  intervals. Files: `netcontrol/routes/monitoring.py`,
  `netcontrol/routes/metrics_engine.py`, `netcontrol/schedule_wake.py`,
  `routes/db/poll_intervals.py`, `routes/database.py`,
  `routes/migrations/0199_monitoring_poll_claims.py`,
  `tests/test_standby_server.py`, `tests/test_poll_intervals.py`,
  `tests/test_monitoring_api.py`, `tests/test_poll_engine_and_cli_cadence.py`,
  `tests/test_remote_poller_failover.py`, `deploy/DEPLOYMENT.md`,
  `agent-index/backend/monitoring.md`,
  `.claude/skills/add-background-loop/SKILL.md`, `CHANGELOG.md`.*
  Left: the cloud sync loops (flow logs, traffic metrics, discovery) and the
  other collectors outside monitoring still claim nothing and run on both
  servers (the deployment guide says so).
- [x] **MP-33 [L]: Interface history tiers** - `interface_ts` and its rollups
  end at 35 days (`INTERFACE_TS_RETENTION_DAYS`), hold no 95th percentile,
  are not partitioned, and every retention period is a constant
  (`run_retention_cleanup`). **Finish:** detail, hourly and daily tiers with
  admin settings (defaults keep today's disk use near), a p95 per interface
  per tier, `interface_ts` partitioned by time with partitions dropped not
  deleted, the migration tested on a seeded table, the retention table of
  the guide true.
  *Done 2026-12-13: settings `interface_detail_retention_days` (35),
  `interface_hourly_retention_days` (60), `interface_daily_retention_days`
  (400) under Settings > Monitoring > Interface history; `interface_ts_tiers`
  hourly/daily rows rolled up from the samples with count, avg, max and p95
  per rate; `interface_ts` partitioned by UTC day (migration 0200 swaps it
  catalog-only and the 0144 history mover brings the rows back), past days
  dropped, only the cutoff day and the default partition deleted row by row;
  `/api/metrics/interfaces` ranges `90d`/`365d` read the tiers and every
  range returns a per-interface `p95`. Other 0144-era metric retentions
  (`metric_samples` 48 h/30 d/365 d, trap events 30 d) stay constants: not
  interface history. Left: the device page's charts offer ranges up to 30 d
  only (the shared time range presets), so the 90 d / 365 d ranges and the
  p95 line are API-only. Files: `netcontrol/interface_history.py`,
  `routes/db/interface_history.py`,
  `routes/migrations/0200_interface_history_tiers.py`, `routes/database.py`,
  `routes/db/metrics.py`, `netcontrol/routes/metrics_engine.py`,
  `netcontrol/routes/state.py`, `netcontrol/sample_history.py`,
  `netcontrol/routes/billing.py`, `netcontrol/static/frontend/src/api/settings.ts`,
  `netcontrol/static/frontend/src/api/deviceDetail.ts`,
  `netcontrol/static/frontend/src/pages/Settings/MonitoringTab.tsx`,
  `tests/test_interface_history_tiers.py`, `tests/test_sample_timestamptz.py`,
  `tests/test_poll_write_volume.py` (unknown time compared within the poll gap),
  `docs/monitoring.md`, `DATA_RETENTION.md`, `deploy/DEPLOYMENT.md`,
  `agent-index/backend/monitoring.md`, `CHANGELOG.md`.*
- [x] **MP-34 [M]: Check of MP-15 to MP-33** - run every CI step covering
  the files those items changed, fix failures at the root, review the
  authorization of each new or changed route against
  `agent-index/generated/api-routes/` (finding details stay out of the
  repository), walk the monitoring journeys in the running app (verify-plexus
  skill), make guides and generated index true. **Finish:** all of it holds
  and every item is ticked or carries its `Left:`.
  *Done 2026-12-13: MP-15 to MP-33 all ticked (MP-21, MP-26 to MP-28, MP-30,
  MP-32 and MP-33 with their `Left:`). On the files they changed: `ruff
  check .`, `mypy netcontrol templates`, bandit, `build_agent_index.py
  --check`, `check_rules.py`, `build_wiki.py --check`, the 45 covering pytest
  files (1076 passed, 2 skipped), frontend lint, typecheck and `vitest
  related` (683 passed) all clean; full suite, coverage gate, pip-audit,
  upgrade check and `npm run build` left to CI. The one new route
  (`GET /api/admin/system-health`, admin only) and the four changed ones
  hold their gates. Journeys walked: monitoring-tabs, every
  monitoring-drilldown journey, system-health (admin and reader) and alerts;
  all pass. Found and fixed: a probe's **Recent failed checks** keyed rows by
  the second, so two checks in one second gave a duplicate React key; guide
  `agent-index/backend/monitoring.md` checked true. Files:
  `netcontrol/static/frontend/src/pages/Monitoring/ProbeResultsModal.tsx`,
  `CHANGELOG.md`, `TODO.md`.*

### Alerting (second review)

- [x] **MP-35 [M]: A maintenance window silences and is excused** -
  maintenance windows gate deployments only; a planned change needs a
  hand-made one-shot suppression and SLA still counts the outage;
  suppressions cannot recur. **Finish:** a window can be set to silence the
  alerts of its hosts or groups and to leave its time out of SLA and
  availability, a suppression can recur (daily, weekly, monthly), the device
  header already shows either in force, both guides say so. *Why:
  SolarWinds' scheduled unmanage and mute, Catalyst Center's maintenance
  mode.*
  *Done 2026-12-13: a window has `silence_alerts` (while open, a
  suppression of every metric for its groups, global with none, added by
  `get_active_alert_suppressions` so every reader and the device health
  header see it) and `exclude_from_sla` (its open time is left out of host
  uptime as `maintenance_seconds`: SLA values, targets, per-day uptime,
  Availability summary, availability report); windows and suppressions
  repeat daily, weekly or monthly (`netcontrol/maintenance_schedule.py`,
  one schedule rule and the suppression match); repeating suppressions are
  never expired; migration 0201; window form check boxes, suppression
  **Repeat**. Topology-only entities (no inventory host) are not covered by
  windows: they keep the topology mute. files:
  netcontrol/maintenance_schedule.py, netcontrol/routes/maintenance_windows.py,
  netcontrol/routes/monitoring.py, netcontrol/routes/topology_monitoring.py,
  routes/database.py, routes/db/maintenance.py, routes/db/monitoring.py,
  routes/db/metrics.py, routes/db/reporting.py,
  routes/migrations/0201_maintenance_silence_and_recurring_suppressions.py,
  netcontrol/static/frontend/src/api/maintenanceWindows.ts,
  netcontrol/static/frontend/src/api/monitoring.ts,
  netcontrol/static/frontend/src/pages/MaintenanceWindows/MaintenanceWindowModal.tsx,
  netcontrol/static/frontend/src/pages/MaintenanceWindows/MaintenanceWindows.tsx,
  netcontrol/static/frontend/src/pages/Monitoring/SuppressionsTab.tsx,
  netcontrol/static/frontend/src/pages/Monitoring/helpers.ts,
  netcontrol/static/frontend/src/pages/Monitoring/helpers.test.ts,
  tests/test_maintenance_windows.py, tests/test_monitoring_api.py,
  tests/test_metrics_set_based_queries.py, docs/maintenance-windows.md,
  docs/monitoring.md, docs/sla-monitoring.md, agent-index/backend/monitoring.md,
  CHANGELOG.md.*
- [x] **MP-36 [L]: Rules with levels, reset and duration** - a rule is one
  metric, operator, value and severity; it resolves when the trigger is
  false; `consecutive` counts polls in memory. **Finish:** a rule can carry a
  warning and a critical level, a reset level apart from the trigger, a
  "held for N minutes" condition kept in the database, a no-data condition
  and a rate-of-change condition; a **Test** action shows when it would have
  fired over the stored history; existing rules behave as before (migration
  tested). *Why: SolarWinds' trigger and reset conditions.*
  *Done 2026-12-13: a whole-host rule carries `critical_value` (raises or escalates
  to critical), `reset_value` (an open alert resolves only back past it),
  `duration_minutes` (start stored in the new `alert_rule_holds`) and `rule_type`
  `rate_of_change` / `no_data`; `POST /api/monitoring/rules/test` replays a rule over
  the last 1 to 48 hours of `metric_samples` and the rule form has the fields and
  **Test rule**; migration 0202, existing rules unchanged (tested). Files:
  netcontrol/alert_rule_conditions.py, netcontrol/routes/monitoring.py,
  routes/db/monitoring.py, routes/database.py,
  routes/migrations/0202_alert_rule_levels_and_holds.py, tests/test_alert_lifecycle.py,
  tests/test_monitoring_api.py, frontend src/api/monitoring.ts,
  src/pages/Monitoring/RulesTab.tsx, RuleTestResults.tsx, ruleConditions.ts,
  ruleConditions.test.ts, RulesTab.test.tsx, monitoringRules.test.tsx, docs/monitoring.md, docs/api-reference.md,
  agent-index/backend/monitoring.md, CHANGELOG.md.*
  Left: per-interface rules stay plain thresholds (levels, reset, duration and the
  Test are refused for them); the Test replays raw samples only (48 hours), not the
  hourly rollups.
- [x] **MP-37 [M]: Compound conditions and wider scope** - needs MP-36. A
  rule cannot combine metrics and is scoped to one host or group. **Finish:**
  AND / OR groups of conditions in one rule, scope by site, tag or device
  type as well, and an active schedule (hours and days) per rule, in the API
  and the rule editor.
  *Done 2026-12-13: a rule's `conditions` (JSON: groups of comparisons on other
  whole-host metrics, each group and the whole joined by all / any, an unread
  metric unknown so it neither fires nor resolves), `site_id`, `tag_id` and
  `device_type` narrowing host and group (resolved to host ids once per poll
  cycle), and an active schedule (weekday mask, HH:MM hours across midnight,
  IANA time zone; outside it the rule is paused, open alerts stay), in the poll,
  the API, the Test replay and the rule editor and card; migration 0203. Files:
  netcontrol/alert_rule_conditions.py, netcontrol/routes/monitoring.py,
  routes/db/monitoring.py, routes/database.py,
  routes/migrations/0203_alert_rule_compound_scope_schedule.py,
  tests/test_alert_lifecycle.py, tests/test_monitoring_api.py, frontend
  src/api/monitoring.ts, src/pages/Monitoring/RulesTab.tsx, RuleExtraFields.tsx,
  ruleConditions.ts, ruleConditions.test.ts, RulesTab.test.tsx,
  docs/monitoring.md, docs/api-reference.md, agent-index/backend/monitoring.md,
  CHANGELOG.md.*
  Left: a compound rule has no reset level; conditions compare whole-host
  metrics only (no per-interface rule takes them); the alert detail page does
  not yet show a rule's extra conditions, scope or schedule.
- [x] **MP-38 [M]: Escalation chains and repeats** - needs MP-17 and MP-28.
  Escalation is one severity bump; the hook fires on a new row only.
  **Finish:** a policy of steps (notify these channels, after N minutes
  those), repeat while open and unacknowledged, an on-call rotation a step
  can name, applied per rule or by default, each step on the alert's
  timeline.
  *Done 2026-12-13: escalation policies (1-10 steps of channels and/or an
  on-call rotation, minutes after the raise, repeated up to 10 times after
  the last step) run in the claimed escalation pass on open, unacknowledged
  alerts; a rule's `escalation_policy_id` else the `is_default` policy;
  on-call rotations (members with a channel, shifts from a first handover);
  each step kept in `alert_escalation_steps` and on the alert timeline, its
  notices as `policy_step`; Settings > Notifications section, rule picker;
  migration 0204. Files: routes/database.py,
  routes/migrations/0204_escalation_policies.py,
  routes/db/escalation_policies.py, routes/db/monitoring.py,
  netcontrol/escalation_policies.py, netcontrol/routes/escalation_policies.py,
  netcontrol/routes/monitoring.py, netcontrol/routes/notification_channels.py,
  netcontrol/app.py, netcontrol/object_scope.py,
  tests/test_escalation_policies.py, frontend src/api/escalation.ts,
  src/api/monitoring.ts, src/pages/Settings/EscalationPoliciesSection.tsx,
  src/pages/Settings/escalationPolicies.ts (+ .test.ts),
  src/pages/Settings/NotificationsTab.tsx, src/pages/Monitoring/RulesTab.tsx
  (+ .test.tsx), src/pages/Monitoring/alertDetailParts.ts (+ .test.ts),
  src/pages/Monitoring/AlertDetail.tsx, docs/alert-notification-channels.md,
  agent-index/backend/monitoring.md, agent-index/frontend/monitoring-ux.md.*
- [x] **MP-39 [M]: Alert lifecycle** - `acknowledged` serves as both
  acknowledged and resolved; no note, owner or acknowledgement expiry.
  **Finish:** open, acknowledged and resolved are distinct states (migration
  keeps today's rows right, every `acknowledged = 0` query checked), an
  alert has notes, an owner and an acknowledgement that can expire, and
  Alerts filters by state and owner.
  *Done 2026-12-13: `monitoring_alerts.state` (open, acknowledged, resolved),
  `owner`, `ack_expires_at`, `resolved_at`, `resolved_by` and the
  `monitoring_alert_notes` table (migration 0205 backfills today's rows);
  `acknowledged` stays the "not open" flag (0 exactly when open), so every
  `acknowledged = 0` query and the open-key indexes were checked and kept;
  every state write is in `routes/db/monitoring.py`. Acknowledge takes an
  expiry and a note, `expire_alert_acknowledgements` reopens expired ones in
  the escalation pass, resolve / bulk-resolve / owner / notes routes, Alerts
  filters by state and owner, the alert page's Handling section. MTTR still
  ends an alert no source clears at its acknowledgement (unchanged). Files:
  `routes/database.py`, `routes/migrations/0205_alert_lifecycle.py`,
  `routes/db/monitoring.py`, `netcontrol/routes/monitoring.py`,
  `netcontrol/mcp/tools/monitoring.py`, `netcontrol/chatops/commands.py`,
  frontend `src/api/monitoring.ts`, `pages/Monitoring/{AlertsTab,AlertDetail,
  AlertLifecyclePanel}.tsx`, `helpers.ts`, `alertDetailParts.ts` and their
  tests, `tests/test_alert_lifecycle.py`, `tests/test_monitoring_api.py`,
  `docs/monitoring.md`, `docs/api-reference.md`, `DATA_RETENTION.md`,
  `agent-index/backend/monitoring.md`, `CHANGELOG.md`.*
- [x] **MP-40 [M]: Routing and storm control** - needs MP-28. Channels are
  chosen by rule or default and a severity floor; syslog and trap rules
  apply to every host and name no channel; notice text is fixed. **Finish:**
  routing rules by group, site, severity and source; syslog and trap rules
  take a host or group scope and channels; a notice template with variables
  per channel; a per-channel rate limit that folds a storm into a digest.
  *Done 2026-12-14: Settings > Notifications > Routing rules (ordered; inventory
  groups, sites, severities, sources = alert types; Stop; added to the rule's
  channels, defaults stay the fallback; `PUT /api/admin/notification-routes`);
  syslog and trap rules, built-in (Scope on the row) and custom, take
  `host_id` / `group_id` / `channel_ids` (migration 0207; recoveries and
  escalations follow by metric); per-channel title and text templates with
  `{variable}`s (unknown ones refused); per-channel rate limit that holds the
  rest in the outbox and sends one digest when the window allows (timeline:
  "in a digest of N notices"). The rate count is per process (documented).
  Files: `netcontrol/routes/notification_channels.py`,
  `netcontrol/routes/admin.py`, `netcontrol/routes/state.py`,
  `netcontrol/app.py`, `netcontrol/syslog_rules.py`,
  `netcontrol/routes/syslog_rules.py`, `routes/db/syslog_rules.py`,
  `routes/migrations/0207_event_rule_scope_channels.py`, frontend
  `src/api/{settings,syslogRules}.ts`, `pages/Settings/{NotificationsTab,
  NotificationRoutesSection}.tsx`, `notificationRoutes.ts` (+ test),
  `pages/Monitoring/{RuleSettingsFields,SyslogRulesTab,TrapRulesSection}.tsx`,
  `syslogRules.ts`, `alertDetailParts.ts` and their tests,
  `monitoringRules.test.tsx`, `tests/test_notification_channels.py`,
  `tests/test_syslog_rules.py`, `tests/test_trap_custom_rules.py`,
  `tests/test_alert_guidance.py`, `docs/alert-notification-channels.md`, `docs/syslog-rules.md`,
  `docs/snmp-traps.md`, `docs/api-reference.md`,
  `agent-index/backend/monitoring.md`, `CHANGELOG.md`.*
- [x] **MP-41 [M]: Tickets and paging** - no ServiceNow incident or Jira
  issue, no Opsgenie, no inbound acknowledgement, and alerts are not
  forwarded as syslog or traps (the SIEM forwarder sends audit events only).
  **Finish:** ServiceNow incident and Jira issue channels that open, update
  and close with the alert, an inbound route (signed, behind the outbound
  address guard's rules) that acknowledges or resolves from PagerDuty,
  ServiceNow and Jira, an Opsgenie channel, alerts as a SIEM forwarder
  source; each tested against a local sink.
  *Done 2026-12-14: channel types `servicenow` (Table API incident: create,
  work note / urgency on escalation, state 6 + close code on recovery),
  `jira` (issue in a project, comments, resolve transition, default Done)
  and `opsgenie` (alert by dedup-key alias, note + priority on escalation,
  close on recovery; region us/eu); the ticket per alert and channel is kept
  in `alert_external_tickets` (migration 0208). Inbound
  `POST /api/notifications/inbound/{pagerduty,servicenow,jira}`: no session,
  HMAC-SHA256 of the body with the channel's `inbound_secret`
  (`X-PagerDuty-Signature` v1, Jira `X-Hub-Signature`, or
  `X-Plexus-Signature`), the sender address checked by the outbound address
  guard's rules (`validate_outbound_host`; read as: the guard's refusals
  apply to the inbound sender), replays answered once; acknowledges or
  resolves through the operator paths with a note and an audit event. SIEM
  sinks take `sources` `audit` and/or `alerts`; every notice through
  `on_alert_created` goes to alert sinks as CEF / ECS JSON (MSGID `alert`).
  Tests run each against a local HTTP sink. Left: an alert that joins an
  open incident quietly reaches the SIEM only as the incident's event; an
  operator's resolve in Plexus sends no notice, so it does not close a
  ticket (as for PagerDuty). Files: `netcontrol/alert_tickets.py`,
  `netcontrol/routes/alert_inbound.py`,
  `netcontrol/routes/notification_channels.py`,
  `netcontrol/routes/siem_forwarder.py`, `netcontrol/routes/admin.py`,
  `netcontrol/app.py`, `netcontrol/secret_fields.py`,
  `routes/db/alert_tickets.py`, `routes/database.py`,
  `routes/migrations/0208_alert_external_tickets.py`, frontend
  `src/api/settings.ts`, `src/pages/Settings/{NotificationsTab,SiemTab}.tsx`,
  `tests/test_alert_tickets.py`, `docs/alert-notification-channels.md`,
  `docs/audit-log.md`, `docs/api-reference.md`,
  `agent-index/backend/monitoring.md`, `CHANGELOG.md`, `TODO.md`.*
- [x] **MP-42 [M]: Event viewer** - `GET /api/metrics/events` filters by
  type, host and severity only; 30 days is hard-coded. **Finish:** text
  search, a time range, paging, saved searches, a volume chart by severity
  and sender, and a retention setting, with Monitoring > Events using them.
  *Done 2026-12-14: `GET /api/metrics/events` gains `q` (message, sender,
  hostname, OID, facility), `since` / `until`, `offset` and `with_total`;
  new `GET /api/metrics/event-volume` (per hour or day and severity, top ten
  senders) and per-user saved searches `GET|POST /api/metrics/event-searches`,
  `DELETE .../{id}` (migration 0209 `event_saved_searches`, monitoring read
  access enough); setting `event_retention_days` (default 30, 1 to 3650)
  used by the metrics retention pass; Monitoring > Events searches, ranges
  and pages on the server, charts the volume and keeps saved searches;
  Settings > Monitoring has the retention field. Files: `routes/db/metrics.py`,
  `routes/database.py`, `routes/migrations/0209_event_saved_searches.py`,
  `netcontrol/routes/metrics_engine.py`, `netcontrol/routes/event_viewer.py`,
  `netcontrol/routes/state.py`, `netcontrol/app.py`, `netcontrol/object_scope.py`,
  `tests/test_event_viewer.py`, frontend `src/api/monitoring.ts`,
  `src/api/settings.ts`, `src/pages/Monitoring/events.ts`, `events.test.ts`,
  `EventsTab.tsx`, `EventsTab.test.tsx`, `EventSavedSearches.tsx`,
  `EventVolumeChart.tsx`, `src/pages/Settings/MonitoringTab.tsx`; docs
  `docs/monitoring.md`, `docs/administration.md`, `DATA_RETENTION.md`,
  `CHANGELOG.md`, `agent-index/backend/monitoring.md`.*

### Collection (second review)

- [x] **MP-43 [M]: Status poll and interface choices** - one sweep reads
  status and counters together, so a down host is seen after two full
  intervals; every `ifTable` row is polled with no choice; no bandwidth
  override, no `ifAlias`, `ifType`, CRC / FCS or broadcast and multicast
  counters, no 32-bit fallback. Needs MP-19. **Finish:** a status poll (ping
  and oper status) on its own shorter interval; per interface a monitored
  flag with a rule by type and name, a bandwidth override in and out, alias
  and type shown; the added counters stored and charted; a device without
  64-bit counters still gets rates.
  *Done 2026-12-14: a status poll (ping + one `ifOperStatus` walk, own
  interval `status_poll_interval_seconds`, default 60 s) re-polls a host
  in full on a change and while it stays silent until reported down; skip
  rules by `ifType` and name / alias pattern in Settings > Monitoring and a
  per-interface Always / Never / By rules choice with a bandwidth in and
  out (device page, Interfaces > Polling choices); a row not monitored
  leaves the result before storage; alias and type read and shown; CRC /
  FCS, broadcast and multicast counters stored as rates, rule metrics and
  charted; 32-bit `ifInOctets` / `ifSpeed` fallback (`counter_source`
  `poll_32`); migration 0210. Files: `netcontrol/status_poll.py`,
  `netcontrol/interface_choices.py`, `netcontrol/app.py`,
  `netcontrol/routes/monitoring.py`, `netcontrol/routes/metrics_engine.py`,
  `netcontrol/routes/state.py`, `netcontrol/routes/topology.py`,
  `netcontrol/routes/interface_errors.py`, `routes/database.py`,
  `routes/db/metrics.py`, `routes/migrations/0210_interface_choices.py`,
  frontend `src/api/{monitoring,settings,deviceDetail}.ts`,
  `src/pages/DeviceDetail/{InterfaceTab,InterfaceChoicesCard,ErrorChart}.tsx`,
  `src/pages/DeviceDetail/{interfaceChoices,interfaceParts}.ts`,
  `src/pages/Settings/{MonitoringTab,SkipTypesField}.tsx`,
  `src/pages/Settings/skipTypes.ts`, `src/pages/Monitoring/interfaceRules.ts`,
  `src/pages/GraphTemplates/helpers.ts`, tests `test_interface_choices.py`,
  `test_status_poll.py`, `test_poll_write_volume.py`, `test_snmp_interface_join.py`,
  `test_interface_rules.py` and the frontend tests beside them;
  `docs/monitoring.md`, `agent-index/backend/monitoring.md`.*
  Left: the status poll does not run on remote pollers (their hosts keep
  full-interval down detection), and an interface change on an interface
  left out still triggers its re-poll.
- [x] **MP-44 [L]: Flow depth** - needs MP-15. No IPv6 flow fields, no
  sampling rate for NetFlow v9, no NBAR application name (element 95),
  applications named by port only, DSCP and AS stored and never shown, raw
  records only (48 hours), no flow alert. **Finish:** IPv6 and sampled flows
  decoded, application names from the exporter's options data with custom
  definitions, hourly summaries that carry the views past 30 days, DSCP and
  AS views, and a threshold alert on a talker, application or interface.
  *Done 2026-12-14: NetFlow v9 / IPFIX decode IPv6 (27/28), DSCP (5/195)
  and the application ID (95); options templates (v9 set 1, IPFIX set 3)
  give application names (95/96/94) and sampler rates (34/305/50 with
  48/302); records are scaled by their rate (v5 header rate too); sFlow
  decodes IPv6 samples and the DSCP. Top Applications names by exporter,
  custom definition (admin, protocol and port range) or port; DSCP and AS
  tabs; hourly per-exporter top-50 summaries (`flow_hourly`, written by the
  hourly cycle, 90-day default) serve windows past the raw retention (time
  bar up to 30 days, API to 9600 h); flow alert rules (talker, application,
  interface; Mbps over a window, evaluated every minute, `flow` alerts,
  subject kind `flow` with no host). Writes to definitions and rules are
  admin only (traffic-analysis has no write key). Migration 0211. Files:
  netcontrol/routes/flow_collector.py, routes/db/flows.py, routes/database.py,
  routes/migrations/0211_flow_depth.py, routes/db/monitoring.py,
  netcontrol/alert_guidance.py, netcontrol/routes/state.py,
  netcontrol/static/frontend/src/api/networkTools.ts, api/monitoring.ts,
  pages/Monitoring/helpers.ts, pages/NetworkTools/TrafficAnalysis.tsx,
  FlowDepthViews.tsx, FlowApplicationsTable.tsx, formatting.ts,
  formatting.test.ts, pages/DeviceDetail/FlowTab.tsx, docs/flow-collector.md,
  DATA_RETENTION.md, CHANGELOG.md, agent-index/backend/monitoring.md,
  tests/test_flow_depth.py, tests/test_flow_summary_reads.py,
  tests/test_flow_collector.py.*
  Left: the MCP `get_top_talkers` tool's application rows carry the
  application key but not the resolved name.
- [x] **MP-45 [L]: Custom pollers** - `netcontrol/custom_oids.py` reads
  scalar numbers only. **Finish:** table OIDs with a row label, a transform
  expression (a safe evaluator, no `eval`), text and enumerated values,
  assignment by host or group, the values in the metric pickers, run by
  remote pollers too, an SNMP walk tool, and MIB upload so OIDs are picked
  by name.
  *Done 2026-12-14: a profile entry may be a walked table column (rows
  named by a `label_oid` column, at most 200; a rule compares the rows'
  `aggregate`, each row is a sample labelled `row`), carry a `transform`
  (`netcontrol/safe_expr.py`: an `ast` whitelist of arithmetic on `x`), be
  `enum` (number plus names) or `text` (shown on the device only); profiles
  are assigned to hosts or groups (`host_ids_json`, `group_ids_json`);
  remote pollers get each host's entries in their work and send
  `custom_metrics` / `custom_values`, rebuilt by `custom_oids.clean_remote`;
  an admin SNMP walk (`POST /api/oid-profiles/walk`) names rows from
  uploaded MIBs; MIB upload (`netcontrol/snmp_mibs.py`, `snmp_mibs`,
  `snmp_mib_objects`) resolves names in `oid` / `label_oid` and fills enum
  names; the latest values per host (`custom_oid_values`) show as Custom OID
  values on the device Overview; custom metrics are offered in the alert
  rule, baseline rule, graph template and dashboard panel pickers, and
  baseline rules read them; migration 0212; user guide "Custom OID
  profiles", "MIBs and the SNMP walk". Files: netcontrol/custom_oids.py,
  netcontrol/safe_expr.py, netcontrol/snmp_mibs.py,
  netcontrol/remote_poller.py, netcontrol/remote_poller_protocol.py,
  netcontrol/routes/{remote_pollers,metrics_engine,monitoring,baseline_alerting,reporting}.py,
  routes/database.py, routes/db/metrics.py,
  routes/migrations/0212_custom_pollers.py, frontend src/api/monitoring.ts,
  src/pages/Monitoring/{MibsPanel,OidWalkPanel,OidProfileModal,OidProfilesTab,BaselineRulesTab}.tsx,
  src/pages/Monitoring/{oidProfiles,useCustomMetricOptions}.ts,
  src/pages/DeviceDetail/{CustomValuesCard,DeviceDetail}.tsx,
  src/pages/Dashboard/PanelModal.tsx,
  src/pages/GraphTemplates/GraphTemplateItemModal.tsx, tests
  tests/test_oid_profile_poll.py, tests/test_safe_expr.py,
  tests/test_snmp_mibs.py, tests/test_remote_pollers.py and the vitest files
  oidProfiles, BaselineRulesTab, monitoringRules, DeviceDetail,
  customPanels; docs/monitoring.md, docs/api-reference.md,
  docs/remote-pollers.md, docs/graph-templates.md,
  agent-index/backend/monitoring.md. Left: the walk runs from central only
  (a host behind a remote poller may not answer it); a rule on a table
  metric compares one aggregate, not each row; text values raise no
  alerts; the MIB reader is a text parser (no SMI compiler), so a module
  whose objects hang from a parent no uploaded module defines leaves those
  objects out.*
- [x] **MP-46 [M]: Discovery crawl** - discovery scans address ranges; a
  CDP / LLDP neighbor outside the inventory is added by hand. **Finish:** a
  crawl from seed devices with a hop limit and address bounds, its finds
  listed for review before they are added, on a schedule or on demand.
  *Done 2026-12-14: Settings > Discovery > Discovery crawl walks the CDP /
  LLDP tables of seed groups or devices over SNMP out to a hop limit, inside
  address ranges only (the seed's SNMP settings go nowhere else), with a
  device limit, on demand or every 1 to 168 hours (claimed once across
  servers); Crawl finds lists devices outside the inventory to add to a group
  or dismiss (migration 0213). CDP / LLDP parsing now shared with topology
  discovery. Files: netcontrol/discovery_crawl.py,
  netcontrol/routes/discovery_crawl.py, routes/db/discovery_crawl.py,
  routes/migrations/0213_discovery_crawl.py, routes/database.py,
  netcontrol/routes/snmp.py, netcontrol/routes/state.py, netcontrol/app.py,
  frontend src/api/discoveryCrawl.ts, src/pages/Settings/DiscoveryCrawlSection.tsx
  (+ .test.tsx), src/pages/Settings/discoveryCrawl.ts, src/pages/Settings/DiscoveryTab.tsx,
  tests/test_discovery_crawl.py, docs/discovery.md, docs/administration.md,
  tools/coverage_gate.py, CHANGELOG.md, DATA_RETENTION.md.*
- [x] **MP-47 [M]: REST poller** - **Finish:** a user-defined poll of a JSON
  endpoint (the outbound address guard, a stored secret, a path expression
  to each value) whose values are metrics for rules and charts, as a custom
  OID's are. *Done 2026-12-14: REST pollers (Configure > OID Profiles > REST
  pollers; admin writes and Test, monitoring reads with the secret masked):
  a URL with `{address}` / `{hostname}`, a secret header stored encrypted
  (re-entry required when its destination changes), JSON paths (`$.a.b`,
  `[n]`, one `[*]` for rows with `label_path` and `aggregate`), gauge /
  counter / text with a transform; the central poll of each assigned device
  fetches through `outbound_http.send_request` (guard, pinning, no redirect,
  1 MiB, timeout) and merges the values into `custom_metrics` /
  `custom_values` after the custom OIDs, so rules, baselines, samples,
  charts, metric pickers and the device page's custom values take them;
  last fetch outcome in memory. Devices on remote pollers are not read
  (secret stays central). Files: netcontrol/rest_pollers.py,
  netcontrol/routes/rest_pollers.py, netcontrol/app.py,
  netcontrol/routes/monitoring.py, netcontrol/custom_oids.py,
  routes/database.py, routes/db/metrics.py,
  routes/migrations/0214_rest_pollers.py, frontend src/api/restPollers.ts,
  src/pages/Monitoring/RestPollersPanel.tsx (+ .test.tsx),
  RestPollerModal.tsx, restPollers.ts (+ .test.ts),
  useCustomMetricOptions.ts, RulesTab.tsx (+ .test.tsx), OidProfilesTab.tsx,
  monitoringRules.test.tsx,
  oidProfiles.ts, tests/test_rest_pollers.py, docs/monitoring.md,
  agent-index/backend/monitoring.md, CHANGELOG.md.*
- [x] **MP-48 [L]: Streaming telemetry** - no gNMI or model-driven telemetry
  receiver. **Finish:** a receiver for dial-out telemetry from Cisco IOS XE
  first (interface counters, CPU, memory), its samples in the same tables as
  the poll's, off by default, behind the listener source guard, with the
  vendor parity table saying which vendors are covered; a new dependency
  updates `ci.yml` and requirements.
  *Done 2026-12-14: a gRPC dial-out receiver (Cisco `mdt_dialout`, `grpc-tcp`,
  key-value GPB decoded by hand, no protobuf package) reads IOS XE interface
  counters, CPU and the Processor memory pool into `metric_samples`,
  `interface_ts`, `interface_stats` and `interface_error_stats` through the
  poll's own store functions (counter source `poll`, monitored interfaces
  only); off by default (`telemetry_enabled`, port 57500), every stream
  through the `telemetry` source guard with its own rate limit; Settings
  receiver and Listener Sources rows; vendor table in
  `docs/vendor-monitoring-coverage.md`; `grpcio==1.85.4` added (both locks,
  `ci.yml` checks it installs, coverage minimum). Files:
  netcontrol/telemetry_receiver.py, netcontrol/interface_choices.py,
  netcontrol/listener_sources.py, netcontrol/routes/metrics_engine.py,
  netcontrol/routes/state.py, netcontrol/routes/admin.py, netcontrol/app.py,
  src/api/settings.ts, src/pages/Settings/eventReceivers.ts (+ .test.ts),
  EventReceiversTab.tsx, listenerSources.ts, ListenerSourcesTab.tsx
  (+ .test.tsx), tests/test_telemetry_receiver.py,
  tests/test_listener_sources.py, tests/test_event_receivers_config.py,
  requirements.txt, requirements-lock.txt, requirements-cloud-lock.txt,
  .github/workflows/ci.yml, tools/coverage_gate.py, docker-compose.yml,
  deploy/DEPLOYMENT.md, deploy/FIREWALL.md, docs/monitoring.md,
  docs/administration.md, docs/vendor-monitoring-coverage.md,
  agent-index/backend/monitoring.md, agent-index/operations.md,
  CHANGELOG.md.*
  Left: TLS on the telemetry stream (`grpc-tls`); compact GPB
  (`encode-gpb`); IOS XR and NX-OS model paths; gNMI dial-in for Juniper,
  Arista and others; tested against encoded messages built in the tests,
  not a live IOS XE device.
- [x] **MP-49 [M]: IP SLA and sensor values** - IP SLA is read as up or down
  (`rttMonLatestRttOperSense`); temperature, voltage and current are pass or
  fail. **Finish:** round-trip time, jitter, loss and MOS per operation and
  the sensor values as series with rules and charts on the device page.
  *Done 2026-12-14: every SNMP poll reads each running IP SLA operation's
  round-trip time, jitter, loss and MOS (CISCO-RTTMON-MIB latest and jitter
  tables) and temperature, voltage and current sensors (CISCO-ENTITY-SENSOR-MIB,
  else ENTITY-SENSOR-MIB) as labelled series, rolled up, sent by remote
  pollers; whole-host rule metrics (`ip_sla_rtt_max_ms`, `ip_sla_jitter_max_ms`,
  `ip_sla_loss_max_pct`, `ip_sla_mos_min`, `sensor_temperature_max_c`,
  `sensor_voltage_min_v` / `_max_v`, `sensor_current_max_a`) in the rule form and
  Test; Overview charts IP SLA operations and Sensors, one line per item.
  Left: rules pick the device's worst item, not one operation or sensor; ICMP
  jitter statistics table, Juniper and Fortinet sensor values not read.
  Files: `netcontrol/measured_values.py`, `netcontrol/routes/monitoring.py`,
  `netcontrol/routes/metrics_engine.py`, `netcontrol/remote_poller_protocol.py`,
  `tests/test_measured_values.py`, frontend `src/api/deviceDetail.ts`,
  `src/pages/DeviceDetail/{DeviceDetail.tsx,MeasuredValuesSection.tsx,measuredValues.ts,measuredValues.test.ts}`,
  `src/pages/Monitoring/RulesTab.tsx`, `docs/monitoring.md`,
  `docs/vendor-monitoring-coverage.md`, `agent-index/backend/monitoring.md`.*

- [x] **MP-50 [M]: Check of the alerting and collection items** - as MP-34,
  for MP-01 to MP-03, MP-05, MP-07, MP-08, MP-12 and MP-35 to MP-49.
  *Done 2026-12-14: every item ticked (MP-01, MP-03, MP-05, MP-07, MP-08,
  MP-12, MP-36, MP-37, MP-41, MP-43 to MP-45, MP-48 and MP-49 with their
  `Left:`). On the tree: `ruff check .`, `mypy netcontrol templates`,
  bandit, `build_agent_index.py --check`, `check_rules.py`, `build_wiki.py
  --check`, the covering pytest files (a first run of 70: 1864 passed, 2
  skipped; after the fix below the object scope files and the changed
  tests, 47: 1230 passed; the 96 others `verify.py` names for the changed
  backend files: 3269 passed, 4 skipped), frontend
  lint (no error), typecheck and `vitest related` over the 189 frontend
  files they changed (1050 passed) all clean; full suite, coverage gate,
  pip-audit, upgrade check and `npm run build` left to CI. The 55 new routes
  and the changed ones hold their gates after one fix (the REST poller
  routes were not enrolled in the object scope check, so
  `tests/test_object_scope_api.py` failed; they and the custom OID profile
  lists now follow the caller's inventory groups, with second-user tests):
  admin writes, monitoring reads
  with object scope (alerts, incidents, interface choices, custom values,
  interface estimates, event volume; second-user tests), saved searches per
  user, inbound ticket webhooks signed, REST poller secrets masked. Journeys
  walked: monitoring-tabs, alerts, every monitoring-drilldown journey,
  device-page, system-health (admin and reader) and a new
  alerting-collection journey (incident card and page, event volume and a
  saved search, baseline rules, rule Test, interface estimates, custom
  pollers, polling choices, routing rule form, discovery crawl, telemetry
  receiver, monitoring settings); all pass. Found and fixed: the alerts
  journey still expected the old empty text ("No open alerts." now);
  Add Routing Rule was greyed out with no reason when no channel exists
  (the empty list now says to add one); the discovery crawl was in no area
  guide (a row in `other-subsystems.md`); `agent-index/backend/monitoring.md`
  checked true. Files:
  `netcontrol/static/frontend/src/pages/Settings/NotificationRoutesSection.tsx`
  (+ new `.test.tsx`), `docs/alert-notification-channels.md`,
  `agent-index/backend/other-subsystems.md`,
  `.claude/skills/verify-plexus/features/{README.md,alerts-and-alert-detail.md}`,
  new `.claude/skills/verify-plexus/features/{alerting-collection.md,alerting-collection.sql,alerting-collection-seed.py}`,
  `netcontrol/object_scope.py`, `netcontrol/routes/{rest_pollers,reporting}.py`,
  `tests/test_rest_pollers.py`, `tests/test_oid_profile_poll.py`,
  `docs/monitoring.md`, `docs/api-reference.md`, `CHANGELOG.md`, `TODO.md`.*

### Troubleshooting (second review)

- [x] **MP-51 [M]: Command runner** - nothing runs read-only show commands
  on many devices and keeps the output. **Finish:** a user with the jobs
  feature runs an allow-listed show command set (per driver, no
  configuration mode) on hosts or a group, the output is stored per host and
  two runs can be compared; a command outside the allow list is refused
  server-side. MP-09 builds on it.
  *Done 2026-12-14: Change > Delegator > Show Commands and
  `/api/command-runs`. Each CLI driver has an allow list and named sets
  (`Driver.show_commands`); it is checked when a run starts and again before
  a device is sent anything. Output per host and command in three tables
  (migration 0216), masked on reading, deleted with the job history; two runs
  compared per device and command with a diff. Files: new
  `netcontrol/drivers/show_commands.py`, `netcontrol/routes/command_runs.py`,
  `routes/db/command_runs.py`, `routes/migrations/0216_command_runs.py`,
  `tests/test_command_runs.py`, `docs/command-runner.md`, frontend
  `src/api/commandRuns.ts` and in `src/pages/Jobs/` `CommandsTab.tsx`,
  `CommandsTab.test.tsx`, `CommandRunView.tsx`, `CommandRunCompare.tsx`,
  `RunCommandsModal.tsx`, `HostTargetPicker.tsx`, `commandRuns.ts`, the
  journey `show-commands.md` (verify-plexus); changed the drivers with a
  command line and `drivers/base.py`, `netcontrol/app.py`,
  `netcontrol/object_scope.py`, `netcontrol/docs_catalog.py`,
  `netcontrol/routes/shared.py`, `routes/database.py`, frontend `App.tsx`,
  `Jobs.tsx`, `LaunchJobModal.tsx`, `breadcrumbs.ts`, `pageLoaders.ts`,
  `severity.ts`, and the docs, guides and skills that name them. Left: a run
  cannot be cancelled, and devices behind a remote poller are not reached.*
- [x] **MP-52 [M]: Before and after a change** - a deployment is verified by
  config drift, CPU, memory, loss and round-trip time only
  (`netcontrol/routes/deployments.py`). Needs MP-51. **Finish:** a state
  capture (routes, routing neighbors, interface states, MAC and ARP counts)
  before and after a deployment and on demand, the difference shown on the
  deployment and failing its verification by a set rule.
  *Done 2026-12-15: a deployment reads its devices just before the push and
  again in its verification; **State Before and After** in its details shows
  the difference, and a loss past its limits (`deployments.state_checks`,
  **State checks** in New Deployment) ends it `verification_failed`. On
  demand and any two compared: Change Management > State Captures,
  `/api/state-captures`. Commands per driver: `ShowCommands.state`
  (migration 0218). Files: new `netcontrol/device_state.py`,
  `netcontrol/routes/state_captures.py`, `routes/db/state_captures.py`,
  `routes/migrations/0218_state_captures.py`, `tests/test_device_state.py`,
  `tests/test_state_captures.py`, frontend `src/api/stateCaptures.ts`,
  `src/pages/StateCaptures/` and
  `src/pages/Deployments/DeploymentStateSection.tsx`, the journey
  `state-captures.md` (verify-plexus); changed
  `netcontrol/routes/deployments.py`, `command_runs.py` and `shared.py`,
  `netcontrol/drivers/show_commands.py`, `netcontrol/app.py`,
  `netcontrol/object_scope.py`, `routes/database.py`,
  `routes/db/topology.py`, `tests/test_deployment_credentials_reach_device_login.py`,
  frontend `deployments.ts`, `DeploymentDetailModal.tsx`,
  `NewDeploymentModal.tsx`, `ChangeManagement.tsx`, `breadcrumbs.ts`, and the
  docs and guides that name them. Left: a deployment that ends `failed` has
  no capture after it (compare one taken by hand); no OSPFv3 neighbors, no
  IOS-XR MAC table, ARP and EIGRP of the global table only on IOS; devices
  behind a remote poller are not reached; the parsers were checked against
  written sample output, not against real devices.*
- [x] **MP-53 [L]: Checks of running state** - compliance rules read config
  text only. Needs MP-51. **Finish:** a check that runs a show command or
  reads polled state and compares it with an expected value (neighbor count,
  an active gateway, a route present), on a schedule and when a named alert
  is raised, its failures as alerts and on the device header.
  *Done 2026-12-15: Monitoring > Configure > Rules, Kind **Running state
  checks** (`?kind=state`), `/api/monitoring/running-checks`. A check reads
  the routing neighbors up, the active HSRP or VRRP gateway, a route, the
  matching lines of an allow-listed show command, or a polled value, and
  compares it with an expected number; newest result per device (migration
  0219), one alert per check and device (`running_check_<id>`). A device that
  could not be read is `unread`: no alert raised or resolved. Files: new
  `netcontrol/running_checks.py`, `netcontrol/routes/running_checks.py`,
  `routes/db/running_checks.py`, `routes/migrations/0219_running_checks.py`,
  `tests/test_running_checks.py`, frontend `src/api/runningChecks.ts` and in
  `src/pages/Monitoring/` `RunningChecksTab.tsx`,
  `RunningCheckResultsModal.tsx`, `runningChecks.ts` and their tests; changed
  `netcontrol/device_state.py`, `host_health.py`, `alert_commands.py`,
  `alert_guidance.py`, `object_scope.py`, `app.py`, `routes/database.py`,
  `routes/db/monitoring.py`, frontend `configureTabs.ts`,
  `ConfigureRulesTab.tsx`, `alertOrigin.ts`, `healthReason.ts`,
  `notificationRoutes.ts`, and the docs and guides that name them. Left:
  devices behind a remote poller are not read live; no gateway reading on
  FortiOS, PAN-OS, ASA and ArubaOS-Switch (use a show command); the gateway
  parsers were checked against written sample output, not real devices.*
- [x] **MP-54 [M]: The trace says all it knows** - `longest_route`
  (`netcontrol/integrations/pathtrace/model.py`) follows the first of
  several equal-cost routes and says nothing of the rest; policy routes on
  inventory devices are a note; the trace stops at the gateway and shows no
  interface state. **Finish:** equal-cost paths are each followed or named
  with the verdict saying so, inventory route-maps decide the next hop where
  parsed, each end shows its access switch and port from the MAC and ARP
  data, and each hop shows its interface's utilization, errors and drops.
  *Done 2026-12-15: every equal-cost path is walked (up to 8 a direction),
  the verdict covers them all and the others are listed; route-maps of IOS,
  IOS-XE, NX-OS, ASA and FTD backups decide the next hop; an end that is one
  address carries `access` (switch, port, VLAN, MAC) and a hop through an
  inventory device `interfaces` (utilization, errors, drops). Files: new
  `netcontrol/integrations/pathtrace/policy_routes.py`,
  `netcontrol/routes/path_details.py`, `tests/test_path_trace_paths.py`;
  changed `tests/test_path_trace.py` and in `netcontrol/integrations/pathtrace/` `engine.py`, `model.py`,
  `ports.py`, `inventory.py`, `device_config.py`, `ios_config.py`,
  `asa_config.py`, `offline.py`; `netcontrol/integrations/meraki/`
  `forwarding.py`, `viewer_template.html`; `netcontrol/routes/meraki_topology.py`,
  `routes/db/ipam.py`; frontend `src/api/meraki.ts`,
  `src/pages/Topology/PathTracePanel.tsx`, `pathTrace.ts` and its test;
  `docs/path-trace.md`, `agent-index/backend/other-subsystems.md`, the
  `extend-topology-or-pathtrace` skill, `CHANGELOG.md`. Left: policy-based
  routing of EOS, AOS-CX, Junos, FortiOS, IOS-XR and PAN-OS is still a note;
  a device known only through an API source (Meraki, Cato, clouds) has no
  per-interface counters in a trace.*
  *FortiOS route priority, part 1 of 2 done 2026-12-16: the static routes of
  a saved FortiOS configuration carry their priority (an SD-WAN route its
  member's; unset: 0 before 7.0.3, 1 since), the lowest wins after the
  distance, and only routes equal in both are equal-cost paths; a static
  route out of an interface the configuration shuts down is not used (any
  platform). Files: `netcontrol/integrations/pathtrace/` `fortios_config.py`,
  `device_config.py`, `inventory.py`, `model.py`,
  `tests/test_path_trace_fortios.py`, `docs/path-trace.md`, `CHANGELOG.md`.
  Part 2 of 2 done 2026-12-16: a route table capture's priorities (the first
  number of `[1/0]` after a route) are read too, so a standby route a capture
  lists is not followed and routes equal in distance and priority each are;
  routes out of an interface without a gateway keep their distance and
  their second and later lines; a discard default route ranks with the
  other default routes (any platform). Files: `route_tables.py`,
  `fortios_config.py`, `inventory.py`, `model.py` there, `tests/test_path_trace_fortios.py`,
  `docs/path-trace.md`, `CHANGELOG.md`.*
- [x] **MP-55 [L]: Saved and past paths** - needs MP-06. A trace is run by
  hand against today's data. **Finish:** a trace can be saved, run on a
  schedule and alert when its verdict or hops change; a trace can be run as
  of a past date from the stored route history and config backups; two runs
  can be compared.
  *Done 2026-12-15: **Save path** keeps a trace that runs on a schedule and
  raises one `saved_path` alert while its verdict or hops differ from the
  expected run (**Accept as expected** moves it); `as_of` traces with the
  route tables, backups and source collections kept from a past date and
  names what is not kept; two runs of a saved path compare hop by hop.
  Retention keeps the route table and backup in force when the kept period
  starts. Files: new `netcontrol/trace_compare.py`,
  `netcontrol/routes/past_paths.py`, `netcontrol/routes/saved_paths.py`,
  `routes/db/saved_paths.py`, `routes/migrations/0220_saved_paths.py`,
  `tests/test_saved_paths.py`, frontend `src/api/savedPaths.ts`,
  `src/pages/Topology/` `SavedPathsModal.tsx`, `SavedPathFormModal.tsx`,
  `TraceComparison.tsx`, `savedPaths.ts` and their tests, the verify-plexus
  journey `saved-paths`; changed `routes/database.py`, `routes/db/`
  `monitoring.py`, `topology.py`, `meraki.py`, `netcontrol/` `app.py`,
  `object_scope.py`, `alert_guidance.py`, `alert_commands.py`,
  `integrations/pathtrace/engine.py`, `netcontrol/routes/`
  `meraki_topology.py`, `path_details.py`, `monitoring.py`,
  `tests/test_retention_latest_rows.py`, `tools/coverage_gate.py`, frontend
  `src/api/` `meraki.ts`, `monitoring.ts`, `src/lib/` `tracePath.ts`,
  `healthReason.ts`, `Topology.tsx`, `PathTracePanel.tsx`, `pathTrace.ts`,
  `src/pages/Monitoring/helpers.ts`, `notificationRoutes.ts`, and the docs
  and guides that name them. Left: past maps and cloud discovery are not
  kept, so a past trace uses today's links and skips cloud accounts; a past
  trace is not in the HTML export; users limited to inventory groups have
  no saved paths.*
- [x] **MP-56 [M]: Endpoint tracking** - MAC tracking rides on topology
  discovery and has no watch list. **Finish:** its own collection schedule,
  a watch list that alerts when an address appears or moves, an alert on an
  address never seen before in a chosen scope, and a free-port report per
  switch.
  *Done 2026-12-15: MAC and ARP tables are collected on their own schedule
  (**Settings > Discovery > MAC tracking**, off by default; topology discovery
  then leaves them alone); **Watch List**, **New Addresses** and **Free Ports**
  are tabs of MAC Tracking. Alerts (`watched_address`, `new_address`, subject
  kind `endpoint`) are judged after a whole collection, so an uplink is never
  taken for a move. Files: new `netcontrol/endpoint_tracking.py`,
  `netcontrol/endpoint_watch.py`, `netcontrol/routes/endpoint_tracking.py`,
  `routes/db/endpoint_tracking.py`, `routes/migrations/0221_endpoint_tracking.py`,
  `tests/test_endpoint_tracking.py`, frontend `src/api/endpointTracking.ts`,
  `src/lib/endpointPaths.ts`, `src/pages/NetworkTools/` `MacWatchList.tsx`,
  `NewAddressRules.tsx`, `FreePorts.tsx`, `EndpointFields.tsx`,
  `endpointTracking.ts`, `endpointTracking.test.tsx`, the verify-plexus journey
  `endpoint-tracking`; changed `routes/database.py`, `routes/db/`
  `mac_tracking.py`, `meraki.py`, `monitoring.py`, `netcontrol/` `app.py`,
  `object_scope.py`, `alert_guidance.py`, `alert_commands.py`,
  `netcontrol/routes/` `mac_tracking.py`, `state.py`, `topology.py`,
  `inventory_collection.py`, `meraki_topology.py`, `tools/coverage_gate.py`,
  `tests/test_mac_tracking.py`, `tests/test_mac_tracking_collect_permission.py`,
  frontend `MacTracking.tsx`, `DiscoveryTab.tsx`, `notificationRoutes.ts`,
  `src/pages/Monitoring/helpers.ts`, `src/api/monitoring.ts`,
  `src/lib/healthReason.ts` and tests, and the docs and guides that name them.
  Left: free ports count from the first read after the upgrade; Meraki switch
  ports are not in the free-port report; users limited to inventory groups
  have no watch list or rules.*

### User interface (second review)

- [x] **MP-57 [M]: Health score by site and role** - needs MP-04. The home
  page rolls health up by inventory group only. **Finish:** a network health
  figure and its trend, rolled up by site and device type, each opening its
  flagged devices.
  *Part 1 of 3 done 2026-12-16: the Dashboard's Network Health panel shows the
  share of polled devices that are `ok` now and, over the page's time range,
  the share of device time that was `ok`
  (`GET /api/monitoring/health-trend`), counting only the hosts the caller
  reads. Files: netcontrol/health_history.py, netcontrol/routes/monitoring.py,
  tests/test_health_history.py, tests/test_host_health.py,
  netcontrol/static/frontend/src/api/dashboard.ts,
  src/pages/Dashboard/Dashboard.tsx, NetworkHealthPanel.tsx,
  NetworkHealthPanel.test.tsx, docs/dashboard.md, docs/monitoring.md,
  docs/api-reference.md, CHANGELOG.md, agent-index/backend/monitoring.md.*
  *Part 2 of 3 done 2026-12-16: a **Site Health** panel on the Dashboard shows
  each site's share healthy now, its trend and its flagged devices, which open
  with their reasons; `health-rollup` buckets carry `points` and `flagged`, so
  count and list come from one response (tested for a restricted user).
  Files: netcontrol/health_history.py, netcontrol/routes/monitoring.py,
  routes/db/host_health.py, tests/test_health_history.py,
  tests/test_host_health.py, netcontrol/static/frontend/src/api/dashboard.ts,
  src/components/FlaggedHostItem.tsx, src/pages/Dashboard/Dashboard.tsx,
  SiteHealthPanel.tsx, SiteHealthPanel.test.tsx,
  src/pages/FloorPlan/SiteFlaggedModal.tsx, docs/dashboard.md,
  docs/monitoring.md, docs/api-reference.md, CHANGELOG.md,
  agent-index/backend/monitoring.md.*
  *Part 3 of 3 done 2026-12-16: a **Device Type Health** panel on the
  Dashboard shows each device type's share healthy now, its trend and its
  flagged devices (`health-rollup?by=device_type`); a type with nothing
  flagged shows 0 and opens no list. Checked with mixed types in the tests
  and in the running app. Files: netcontrol/health_history.py,
  netcontrol/routes/monitoring.py, routes/db/host_health.py,
  tests/test_health_history.py, tests/test_host_health.py,
  netcontrol/static/frontend/src/api/dashboard.ts, src/lib/deviceTypes.ts,
  src/pages/Dashboard/Dashboard.tsx, SiteHealthPanel.tsx,
  SiteHealthPanel.test.tsx, docs/dashboard.md, docs/monitoring.md,
  docs/api-reference.md, CHANGELOG.md, TODO.md.*
- [ ] **MP-58 [M]: Charts and time range** - charts have no zoom, export or
  statistics (`lib/echart-core.ts`), the device Overview and interface
  charts carry no alert or change marks, and the time range is in local
  storage with presets to 30 days. **Finish:** drag zoom, PNG and CSV
  export, minimum, average, maximum and 95th percentile per series, marks
  for alerts, config changes and deployments, the range in the URL with a
  custom range, 90 and 365 days and compare-with-previous.
  Slice 1 of 8 done 2026-12-16: the range is in the URL (`?range=`), with
  90d, 365d and custom dates; chart endpoints take `start`/`end`; files:
  `lib/timeRange.tsx`, `lib/timeRangeMap.ts`, `components/TimeRangeBar.tsx`,
  `routes/metrics_engine.py`, `routes/qos.py`,
  `DeviceDetail/InterfaceTab.tsx`. Left: drag zoom, PNG and CSV
  export, per-series statistics, chart marks; views
  that end now (health, top interfaces, flows, error counts) have no custom
  window.
  Slice 2 of 8 done 2026-12-16: **Compare with previous** (`?compare=previous`)
  on the device Overview and Interfaces line charts, the equal period before
  drawn dashed; files: `lib/compare.ts`, `lib/timeRange.tsx`,
  `lib/timeRangeMap.ts`, `components/TimeRangeBar.tsx`,
  `DeviceDetail/DeviceDetail.tsx`, `InterfaceTab.tsx`, `InterfaceDetail.tsx`,
  `QosTab.tsx`, `MeasuredValuesSection.tsx`, `routes/metrics_engine.py`,
  `routes/qos.py`. Compare left out: custom
  dashboard panels, the alert detail chart, flows and error trends do not compare.
  Slice 4 of 8 done 2026-12-17: **PNG download** on every shared line chart
  (`TimeSeriesChart`, button in its top right corner, twice the screen size on
  the page background); checked in a real browser: a 60-point chart gave a
  1200x600 PNG of 75,679 bytes with its axes, line and text drawn. Files:
  `lib/chartImage.ts`, `lib/chartImage.test.ts`, `lib/echart.tsx`,
  `docs/dashboard.md`. Left: drag zoom, CSV export, per-series statistics,
  chart marks on the device charts.
  Slice 5 of 8 done 2026-12-17: **CSV download** next to the PNG button on
  every shared line chart: one `Time (UTC)` column, one column per displayed
  series, blank cells for missing samples, unique headers, escaped text.
  Files: `lib/chartCsv.ts`, `lib/chartCsv.test.ts`, `lib/echart.tsx`,
  `lib/chartLayout.ts`, `docs/dashboard.md`. Left: drag zoom, chart marks on the device charts.
  Slice 6 of 8 done 2026-12-17: **Stats** button on every shared line chart
  opens minimum, average, maximum and 95th percentile (nearest rank) per
  series; empty series show No data. Files: `lib/chartStats.ts`,
  `lib/chartStats.test.ts`, `lib/echart.tsx`, `docs/dashboard.md`. Left: drag
  zoom, chart marks on the device charts.
  Slice 7 of 8 done 2026-12-17: **alert marks** on the device Overview and
  interface line charts: a dashed line at each alert event of that device
  inside the plotted span (edges kept; other hosts' and out-of-range alerts
  left out), from the device's own alerts
  (`GET /api/monitoring/hosts/{id}/alert-marks`, raised or cleared in the
  range). Files: `routes/db/monitoring.py`, `netcontrol/routes/monitoring.py`,
  `tests/test_monitoring_api.py`, `lib/alertMarks.ts`, `lib/alertMarks.test.ts`,
  `DeviceDetail/HostChart.tsx`, `HostChart.test.tsx`, `DeviceDetail.tsx`,
  `InterfaceTab.tsx`, `InterfaceDetail.tsx`, `api/dashboard.ts`,
  `docs/dashboard.md`, `CHANGELOG.md`.
  Slice 8 of 8 done 2026-12-17: **config change and deployment marks** on the
  same device charts: a line at each config change detected on that device
  (`GET /api/config-drift/hosts/{id}/change-marks`) and at the start of each
  deployment that targeted it (`GET /api/deployments/hosts/{id}/marks`), each
  answering only for a host the caller may read and a feature the caller
  holds. Files: `routes/db/topology.py`, `netcontrol/routes/config_drift.py`,
  `netcontrol/routes/deployments.py`, `tests/test_host_change_marks.py`,
  `lib/alertMarks.ts`, `alertMarks.test.ts`, `DeviceDetail/HostChart.tsx`,
  `HostChart.test.tsx`, `api/dashboard.ts`, `docs/dashboard.md`,
  `docs/api-reference.md`, `CHANGELOG.md`.
  Slice 3 of 8 done 2026-12-18: **drag zoom** on every shared line chart
  (drag selects a time stretch, **Reset zoom** returns to the selected outer
  range, kept across data refreshes). Files: `lib/chartZoom.ts`,
  `lib/chartZoom.test.ts`, `lib/echart.tsx`, `lib/echart-core.ts`,
  `docs/dashboard.md`, `CHANGELOG.md`. Left: nothing named; the parent stays
  open for a final review.
- [x] **MP-59 [L]: Metrics side by side** - needs MP-58. **Finish:** a page
  where metrics of several devices and interfaces share one timeline with a
  common cursor, a second axis and the marks of MP-58, its selection in the
  URL, opened from a device, an interface and an alert. *Why: SolarWinds
  PerfStack.*
  Slice 1 of 4 done 2026-12-18: **Compare Metrics** page (`/metric-compare`, Observe):
  device metrics and interface in, out and utilization of several devices on one
  timeline, added and removed one by one, series in the URL (`s=`), one chart per
  unit; files: `lib/metricCompare.ts`, `api/metricCompare.ts`,
  `pages/MetricCompare/MetricCompare.tsx`, tests beside them, `App.tsx`,
  `lib/pageLoaders.ts`, `lib/breadcrumbs.ts`, `lib/timeRangeMap.ts`,
  `components/Sidebar.tsx`, `docs/dashboard.md`, `CHANGELOG.md`. Left: second
  MP-58 marks, opened from a device, an interface and an alert.
  Slice 2 of 4 done 2026-12-18: **one cursor and a second axis**: charts share
  a cursor group and one time window (`lib/chartSync.ts`), and exactly two units
  can share one chart with a right axis (`axes=2`); files: `lib/echart.tsx`,
  `lib/chartSync.ts`, `lib/metricCompare.ts`, `MetricCompare.tsx`, tests beside
  them, `docs/dashboard.md`, `CHANGELOG.md`. Left: MP-58 marks, opened from a
  device, an interface and an alert.
  Slice 3 of 4 done 2026-12-18: **MP-58 marks on the page**: each chart marks
  the alerts, config changes and deployments of its devices inside the span it
  plots, titled with the device, from the device pages' own queries
  (`useCompareMarks`); files: `api/dashboard.ts`, `api/metricCompare.ts`,
  `lib/metricCompare.ts`, `MetricCompare.tsx`, tests beside them,
  `docs/dashboard.md`, `CHANGELOG.md`.
  Slice 4 of 4 done 2026-12-18: **opened from a device, an interface and an alert**:
  Compare metrics buttons fill the `s=` selection (`deviceCompareLink`,
  `interfaceCompareLink`, `alertCompareLink`); a link naming a removed device
  keeps the other lines; files: `lib/metricCompare.ts`, `DeviceDetail.tsx`,
  `InterfaceDetail.tsx`, `AlertDetail.tsx`, tests, `docs/dashboard.md`,
  `CHANGELOG.md`. Left: none.
- [x] **MP-60 [M]: Global search** - search is per feature. **Finish:** one
  box in the header finds devices, interfaces, addresses, MAC addresses,
  alerts, sites and integration entities, scoped to what the user may read,
  opened from the keyboard.
  Slice 1 of 4 done 2026-12-18: **header search for devices**: `GET /api/search?q=` (readable
  devices by name, address or model, scoped and feature gated) and a box in the header opened
  with Ctrl+K or /, arrow keys and Enter; files: `netcontrol/routes/global_search.py`,
  `routes/db/inventory.py`, `tests/test_global_search.py`, `components/HeaderSearch.tsx`,
  `api/search.ts`, `lib/headerSearch.ts`, `App.tsx`, `style.css`, `docs/dashboard.md`,
  `docs/api-reference.md`, `CHANGELOG.md`. Left: alerts, sites and integration entities.
  Slice 2 of 4 done 2026-12-18: **interfaces, IP addresses and MAC addresses**: kinds `interface`
  (monitoring), `address` (interface addresses with inventory, ARP entries with mac-tracking) and `mac`
  (mac-tracking), each row tested against its host's object scope in SQL; files:
  `netcontrol/routes/global_search.py`, `routes/db/inventory.py`, `routes/db/mac_tracking.py`,
  `tests/test_global_search.py`, `components/HeaderSearch.tsx`, `api/search.ts`, `docs/dashboard.md`,
  `docs/api-reference.md`, `CHANGELOG.md`. Left: alerts, sites and integration entities.
  Slice 3 of 4 done 2026-12-18: **sites and integration entities**: kinds `site` (feature
  `organization`, only readable sites, detail is region and address: no counts or tenant) and
  `integration` (tracked vendor entities from `topology_entity_state`, feature `monitoring`, only when
  matched to a readable host, opening their availability detail; and cloud accounts and discovered
  resources, `cloud-visibility`, hidden from callers limited to inventory groups); files:
  `netcontrol/routes/global_search.py`, `routes/db/geolocation.py`, `routes/db/cloud.py`,
  `routes/db/topology_availability.py`, `tests/test_global_search.py`, `components/HeaderSearch.tsx`, `api/search.ts`,
  `docs/dashboard.md`, `docs/api-reference.md`, `CHANGELOG.md`. Left: alerts.
  Slice 4 of 4 done 2026-12-18: **alerts**: kind `alert` (feature `monitoring`; message, metric, type or device
  name; only alerts of readable hosts, hostless alerts only for unrestricted callers; opens `/monitoring/alerts/<id>`);
  files: `netcontrol/routes/global_search.py`, `routes/db/monitoring.py`, `tests/test_global_search.py`,
  `components/HeaderSearch.tsx`, `api/search.ts`, `docs/dashboard.md`, `docs/api-reference.md`, `CHANGELOG.md`. Left: none.
- [x] **MP-61 [M]: Top lists and CSV** - the home page ranks five by CPU,
  memory, errors and peak rate. **Finish:** a top list page with a chosen
  count for utilization percent, loss, response time, flapping interfaces
  and most alerts, and CSV export of the Devices, Alerts, Events,
  Availability and SLA lists, filtered as shown.
  Slice 1 of 6 done 2026-12-18: **top list page with utilization percent**: page `/top-lists`
  (Observe, feature `dashboard`) with a count (5 to 100) and period (1h, 6h, 24h) in the address, and
  `GET /api/dashboard/top-interface-utilization` (average of the stored per-sample utilization, object
  scoped; order and limit tested with known values); files: `routes/db/metrics.py`,
  `netcontrol/routes/dashboards.py`, `tests/test_dashboard_top_interface_utilization.py`,
  `pages/TopLists/TopLists.tsx`, `lib/topList.ts`, `api/dashboard.ts`, `App.tsx`, `Sidebar.tsx`,
  `docs/dashboard.md`, `docs/api-reference.md`, `AUTHORIZATION_MATRIX.md`, `CHANGELOG.md`. Left:
  loss, response time, flapping interfaces and most alerts lists; CSV export of the five lists.
  Slice 2 of 6 done 2026-12-18: **loss and response time lists**: the page gains "Devices by packet loss"
  and "Devices by response time" (average and peak of the stored polls, `value` in percent or
  milliseconds; a poll with no measurement is skipped, a device with none is left out, a loss average of
  0 is left out; object scoped; ties by host id) from `GET /api/dashboard/top-device-loss` and
  `/top-device-response-time`; files: `routes/db/monitoring.py`, `netcontrol/routes/dashboards.py`,
  `tests/test_dashboard_top_device_loss_response.py`, `pages/TopLists/TopLists.tsx`, `lib/topList.ts`,
  `api/dashboard.ts`, `docs/dashboard.md`, `docs/api-reference.md`, `AUTHORIZATION_MATRIX.md`,
  `CHANGELOG.md`. Left: flapping interfaces and most alerts lists; CSV export of the five lists.
  Slice 3 of 6 done 2026-12-18: **flapping interfaces and most alerts lists**: the page gains "Flapping interfaces"
  (count of recorded up/down changes per interface in the period, first sighting from `unknown` not counted,
  last change shown, name from the period's samples) and "Devices with the most alerts" (alerts created in
  the period in any state, `open_count` and `critical_count` beside, hostless alerts not counted; ties by
  open count, then host id); object scoped; from `GET /api/dashboard/top-interface-flaps` and
  `/top-device-alerts`; files: `routes/db/monitoring.py`, `netcontrol/routes/dashboards.py`,
  `tests/test_dashboard_top_flaps_alerts.py`, `pages/TopLists/TopLists.tsx`, `lib/topList.ts`,
  `api/dashboard.ts`, `docs/dashboard.md`, `docs/api-reference.md`, `AUTHORIZATION_MATRIX.md`,
  `CHANGELOG.md`. Left: CSV export of the Alerts, Events, Availability and SLA lists.
  Slice 4 of 6 done 2026-12-18: **CSV export of the Devices list**: `GET /api/monitoring/polls/export` (feature
  `monitoring`, object scoped) takes the list's filters and returns every matching readable host, all pages, in the
  list's order, text cells guarded against formulas; **Export CSV** button on the Devices tab with the same filters;
  files: `netcontrol/routes/monitoring.py`, `tests/test_monitoring_list_paging.py`, `api/monitoring.ts`,
  `pages/Monitoring/DevicesTab.tsx`, `DevicesTab.test.tsx`, `docs/monitoring.md`, `docs/api-reference.md`,
  `CHANGELOG.md`. Left: CSV export of the Alerts, Events, Availability and SLA lists.
  Slice 5 of 6 done 2026-12-18: **CSV export of the Alerts and Events lists**: `GET /api/monitoring/alerts/export`
  and `GET /api/metrics/events/export` (feature `monitoring`, object scoped) take the list's filters and return every
  matching readable row, all pages, newest first; shared `csv_document` / `csv_cell` in `netcontrol/csv_cells.py`
  (the Devices export uses it too); **Export CSV** on the Alerts tab (state, severity, search, source, churn, owner,
  host, rule, subject) and on Events (type, severity, search, range, custom times); files: `netcontrol/csv_cells.py`,
  `netcontrol/routes/monitoring.py`, `netcontrol/routes/metrics_engine.py`, `tests/test_monitoring_list_paging.py`,
  `tests/test_event_viewer.py`, `api/monitoring.ts`, `pages/Monitoring/AlertsTab.tsx`, `EventsTab.tsx` and their tests,
  `docs/monitoring.md`, `docs/api-reference.md`, `CHANGELOG.md`. Left: CSV export of the Availability and SLA lists.
  Slice 6 of 6 done 2026-12-18: **CSV export of the Availability and SLA lists**: `GET /api/availability/summary/export`
  and `GET /api/sla/summary/export` (feature `monitoring`, object scoped) take the list's period (`days`, 1 to 365) and
  group, the SLA one also the device search (`q`), and return the readable devices in the list's order (an empty result is
  the header only; text cells guarded against formulas; the Availability list's outages table is not exported);
  **Export CSV** on the Availability and SLA tabs with the period, group and search shown; files: `netcontrol/routes/monitoring.py`,
  `tests/test_availability_sla_export.py`, `api/monitoring.ts`, `pages/Monitoring/AvailabilityTab.tsx`, `SlaTab.tsx` and their
  tests, `docs/monitoring.md`, `docs/sla-monitoring.md`, `docs/api-reference.md`, `CHANGELOG.md`. Left: none.
- [ ] **MP-62 [M]: Device and interface pages** - no per-device poll, no
  neighbors list, no link to the map from a device or an alert; the
  interface table has no search, sort, alias or trend; the interface detail
  has no utilization percent, optic levels or connected device. **Finish:**
  each of those, the write actions shown only to who may use them.
  Slice 1 of 6 done 2026-12-18: **per-device poll**: `POST /api/monitoring/hosts/{host_id}/poll-now` (feature
  `monitoring` write, object write on the device's group, `404` outside the read scope, not refused by a fleet poll,
  audited as `poll.manual_host`); **Poll now** in the device page header, hidden for read-only accounts and read-only
  groups; files: `netcontrol/routes/monitoring.py`, `tests/test_monitoring_api.py`, `api/monitoring.ts`,
  `pages/DeviceDetail/PollNowButton.tsx`, `PollNowButton.test.tsx`, `DeviceDetail.tsx`, `DeviceDetail.test.tsx`,
  `docs/monitoring.md`, `docs/api-reference.md`, `AUTHORIZATION_MATRIX.md`, `CHANGELOG.md`. Left: neighbors list, map
  link, interface search / sort / alias / trend, interface utilization percent, optic levels, connected device.
  Slice 2 of 6 done 2026-12-18: **neighbors list and map links**: `GET /api/monitoring/hosts/{host_id}/neighbors`
  (feature `monitoring`, object scoped; both ends of the CDP / LLDP links, a neighbor in an unreadable group left out,
  one outside the inventory kept by its announced name); **Neighbors** table on the device Overview linking each
  neighbor to its device page and `/topology?host=`; **Show on map** on the device header, alert details and alert
  list (hidden without the `topology` feature); files: `netcontrol/device_neighbors.py`, `netcontrol/routes/monitoring.py`,
  `tests/test_monitoring_api.py`, `api/deviceNeighbors.ts`, `lib/mapPath.ts`, `pages/DeviceDetail/NeighborsSection.tsx`,
  `DeviceDetail.tsx`, `pages/Monitoring/AlertsTab.tsx`, `AlertDetail.tsx`, `pages/Inventory/HostPanel.tsx`, `docs/monitoring.md`,
  `docs/api-reference.md`, `AUTHORIZATION_MATRIX.md`, `CHANGELOG.md`. Left: interface search / sort / alias / trend,
  interface utilization percent, optic levels, connected device.
  Slice 3 of 6 done 2026-12-18: **interface search, sort and alias**: search box on the device Interfaces tab (name, alias,
  status; every word must match), sortable headers on every interface table, **Alias** column; files:
  `pages/DeviceDetail/InterfaceTab.tsx`, `InterfaceTab.test.tsx`, `interfaceTable.ts`, `interfaceTable.test.ts`,
  `docs/monitoring.md`, `CHANGELOG.md`. Left: interface trend, utilization percent, optic levels, connected device.
  Slice 4 of 6 done 2026-12-18: **interface trend**: **Trend** column (in plus out, from the samples the tab holds, no request
  per row; a dash under two readings) on the physical, port-channel and tunnel tables; files: `pages/DeviceDetail/InterfaceTab.tsx`,
  `InterfaceTab.test.tsx`, `interfaceTrend.ts`, `interfaceTrend.test.ts`, `TrendCell.tsx`, `docs/monitoring.md`, `CHANGELOG.md`.
  Left: interface utilization percent, optic levels, connected device.
  Slice 5 of 6 done 2026-12-18: **interface utilization percent and optic levels**: interface detail shows speed (Unknown
  and no percent when the device reports none), utilization now and at its peak in the range, the in and out rates, and
  the open `optic_level_alarm` alerts of that interface (levels within thresholds are not collected, said in the section);
  files: `pages/DeviceDetail/InterfaceDetail.tsx`, `InterfaceDetail.test.tsx`, `interfaceLevels.ts`, `interfaceLevels.test.ts`,
  `docs/monitoring.md`, `CHANGELOG.md`. Left: connected device; a stored optic level reading for every optic (needs a
  collector and a table).
  Slice 6 of 6 done 2026-12-18: **connected device on interface detail**: **Connected device** section from the device's
  neighbors (port name matched short or long; a readable inventory neighbor links to its page, an unknown peer shows its
  announced name, an unreadable peer is left out by the server); files: `pages/DeviceDetail/InterfaceDetail.tsx`,
  `InterfaceDetail.test.tsx`, `interfaceLevels.ts`, `docs/monitoring.md`, `CHANGELOG.md`. Left: a stored optic level
  reading for every optic (needs a collector and a table).
- [x] **MP-63 [M]: The map has a URL** - group, layout, overlay and focus
  are component state; one `topology_node_positions` layout serves every
  user. **Finish:** the map state in the URL, named views per user with the
  shared layout kept as the default, and a link that opens a device with
  its neighbors.
  Slice 1 of 3 done 2026-12-18: **map state in the URL**: `?group=`, `?layout=`, `?overlay=`
  and `?host=` round-trip and survive a reload; a group the account cannot see or a device
  not on the map is dropped; files: `pages/Topology/mapUrl.ts`, `mapUrl.test.ts`, `Topology.tsx`,
  `api/topology.ts`, `docs/core-concepts.md`, `CHANGELOG.md`. Left: named views per user, the link with neighbors.
  Slice 2 of 3 done 2026-12-18: **named map views per user**: `topology_saved_views` (migration 0226), `GET|POST /api/topology/views`,
  `DELETE /api/topology/views/{id}` (own views only, read access to the map is enough), **Saved views** and **Save view** on the
  toolbar, the shared `topology_node_positions` layout left as the default; files: `netcontrol/routes/topology_views.py`,
  `routes/db/topology.py`, `pages/Topology/SavedViews.tsx`, `mapUrl.ts`, `tests/test_topology_saved_views.py`,
  `docs/api-reference.md`. Left: the link that opens a device with its neighbors.
  Slice 3 of 3 done 2026-12-18: **link with neighbors**: `/topology?host=<id>&neighbors=1` zooms in on the device and lights it
  with the devices linked to it by the drawn edges (what the account can see), the rest dimmed; the device page's **Show on map**
  uses it; a missing or filtered-out device is reported and the parameters dropped; files: `pages/Topology/mapUrl.ts`,
  `mapUrl.test.ts`, `Topology.tsx`, `lib/mapPath.ts`, `mapPath.test.ts`, `pages/DeviceDetail/DeviceDetail.tsx`,
  `docs/core-concepts.md`, `CHANGELOG.md`. Left: none.
- [x] **MP-64 [L]: Dashboards and graph templates** - needs MP-25. Custom
  panels are line, bar, gauge, heatmap and table of one metric; a dashboard
  is its owner's only; graph templates are stored and drawn nowhere
  (`docs/graph-templates.md`). **Finish:** top list, alert list, status and
  text panels, several metrics per panel, a metric picker, sharing by role,
  import and export, a wall mode (full screen, rotation) and the device page
  drawing its graph templates. Closes **NOC wall dashboard mode**.
  Slice 1 of 10 done 2026-12-18: **top list panel** (chart type Top list: hosts ranked by mean of the metric,
  Hosts shown 1-25, Rank, Host group scope; stored in `metric_query_json`, no migration); files:
  `pages/Dashboard/{Panel.tsx,PanelModal.tsx,helpers.ts,customPanels.test.tsx}`, `docs/dashboard.md`, `CHANGELOG.md`.
  Left: alert list, status and text panels, several metrics per panel, metric picker, sharing by role, import and
  export, wall mode, device page graph templates.
  Slice 2 of 10 done 2026-12-18: **alert list panel** (chart type Alert list: Severity, Alerts state, Alerts shown 1-25, host;
  reads `GET /api/monitoring/alerts`, so group scope is the server's; stored in `metric_query_json`, no migration; no host
  group field, the alerts list has no group filter); files: `pages/Dashboard/{Panel.tsx,PanelModal.tsx,helpers.ts,
  customPanels.test.tsx}`, `docs/dashboard.md`, `CHANGELOG.md`. Left: status and text panels, several metrics per panel,
  metric picker, sharing by role, import and export, wall mode, device page graph templates.
  Slice 3 of 10 done 2026-12-18: **status panel** (chart type Status: current health of the devices of one host and group,
  count per status and worst devices first, Devices shown 1-25; reads the Dashboard summary's device health, rated as the
  Devices panel rates it, so a polled device with no health known shows as Unknown and a never polled one is not listed; stored in `metric_query_json`, no migration); files:
  `pages/Dashboard/{Panel.tsx,PanelModal.tsx,helpers.ts,customPanels.test.tsx}`, `docs/dashboard.md`, `CHANGELOG.md`.
  Left: never polled devices in the status panel (the summary omits them), text panels, several metrics per panel, metric picker, sharing by role, import and export, wall mode, device
  page graph templates.
  Slice 4 of 10 done 2026-12-18: **text panel** (chart type Text: a note up to 2000 characters in `metric_query_json.text`, no migration; shown as plain
  React text with line breaks kept, so markup is inert and `$host` is not replaced; no metric, host or group fields); files:
  `pages/Dashboard/{Panel.tsx,PanelModal.tsx,helpers.ts,customPanels.test.tsx}`, `docs/dashboard.md`, `CHANGELOG.md`. Left: several metrics per
  panel, metric picker, sharing by role, import and export, wall mode, device page graph templates.
  Slice 5 of 10 done 2026-12-18: **metric picker** (panel editor Metric is a select of readable built-in names plus custom OID/REST metrics; a stored metric not in the list is appended so older panels keep it; no migration); files: `pages/Dashboard/{PanelModal.tsx,helpers.ts,customPanels.test.tsx}`, `docs/dashboard.md`, `CHANGELOG.md`. Left: sharing by role, import and export, wall mode, device page graph templates.
  Slice 6 of 10 done 2026-12-18: **several metrics per panel** (Line panels only: `metrics` list of up to 3 further metrics in `metric_query_json`, no migration, same host/group/range; series named host · metric; older panels have none; other types drop them on save); files: `api/dashboard.ts` (`useExtraMetricsQueries`), `pages/Dashboard/{Panel.tsx,PanelModal.tsx,helpers.ts,customPanels.test.tsx,panelLinks.test.tsx}`, `docs/dashboard.md`, `CHANGELOG.md`. Left: sharing by role, import and export, wall mode, device page graph templates.
  Slice 7 of 10 done 2026-12-18: **sharing by role** (`dashboards.shared_with`, migration 0227: a `{roles, groups}` rule as secret variables use, empty = private; **Share** for the owner and admins, view only for the rest; a non-admin owner picks only their own access groups; `GET /api/dashboards/{id}/share-options`; panel data stays scoped to the viewer; changes audited); files: `netcontrol/routes/dashboards.py`, `routes/db/metrics.py`, `tests/test_dashboard_sharing.py`, `api/dashboard.ts`, `lib/accessGroups.ts`, `components/{AccessRuleChecks,AccessGroupChecks}.tsx`, `pages/Dashboard/{ShareDashboardModal,DashboardViewer,CustomDashboards,dashboardSharing.test}.tsx`, `helpers.ts`, `docs/dashboard.md`, `AUTHORIZATION_MATRIX.md`, `CHANGELOG.md`. Left: import and export, wall mode, device page graph templates.
  Slice 8 of 10 done 2026-12-18: **import and export** (`GET /api/dashboards/{id}/export` for anyone who may open it; `POST /api/dashboards/import` makes a private dashboard of the caller's, all or nothing in one transaction; the whole file is checked first with a `detail.fields` answer, host and group ids checked for existence and the caller's read scope with one answer for both; audited `dashboard.import`; no migration); files: `netcontrol/routes/dashboards.py`, `routes/db/metrics.py`, `tests/test_dashboard_import_export.py`, `api/dashboard.ts`, `pages/Dashboard/{CustomDashboards,DashboardViewer}.tsx`, `dashboardFile.ts`, `dashboardFile.test.ts`, `dashboardSharing.test.tsx`, `docs/dashboard.md`, `AUTHORIZATION_MATRIX.md`, `CHANGELOG.md`. Left: wall mode, device page graph templates.
  Slice 9 of 10 done 2026-12-18: **wall mode** (**Wall** button on the viewer: full screen where allowed, else the window; rotation off or 15 s to 5 min over `GET /api/dashboards` so only dashboards the account may open; a missing current one goes to the first; Esc or **Exit wall** leaves; client only, no migration, rotation not saved); files: `pages/Dashboard/{DashboardViewer.tsx,wall.ts,wall.test.tsx}`, `css/style.css`, `docs/dashboard.md`, `CHANGELOG.md`. Left: device page graph templates.
  Slice 10 of 10 done 2026-12-18: **device page graph templates** (Overview card **Graph templates**: one chart per enabled device-scope host graph from `GET /api/host-graphs?host_id=` and the template's series, over the page range; metric with no samples named under the chart; no graphs shows an empty message; hidden on 403; client only, no migration); files: `pages/DeviceDetail/{GraphTemplatesSection.tsx,graphTemplateCharts.ts,GraphTemplatesSection.test.tsx,DeviceDetail.tsx,DeviceDetail.test.tsx}`, `api/graphTemplates.ts`, `docs/graph-templates.md`, `CHANGELOG.md`. Left: interface-scope host graphs on the interface page.

- [ ] **MP-65 [M]: Final check and close** - as MP-34 for everything since
  MP-50; then every MP item is ticked or carries its `Left:`, finished items
  move to `DONE.md`, and the final report holds one commit message per
  stage.
  Part 1 of 4 done 2026-12-18 (backend): `ruff check .` clean; `build_agent_index.py --check`,
  `check_rules.py` and `build_wiki.py --check` pass; the 77 pytest files covering
  the changed Python files ran against a scratch Postgres (2171 passed, 1 failed;
  the failing file passes after the fix, 16 passed); frontend `npm run lint`
  (0 errors), `typecheck` clean, `vitest related` 1233 passed (135 files).
  Fixed: day windows in `tests/test_interface_history_tiers.py` and
  `tests/test_report_capacity.py` that only held early in the UTC day; two
  prose comments in `netcontrol/environment_health.py` and
  `netcontrol/routes/export_templates.py` that older mypy read as type comments.
  Left: `bandit` (the local one crashes on Python 3.14), `mypy netcontrol
  templates` (48 local errors from missing stubs and an older mypy, none in files
  changed since MP-50), the full suite and coverage gate, pip-audit, secret scan
  and the Docker/systemd checks, all for CI; MP-58 and MP-62 are still unticked.
  Part 2 of 4 done 2026-12-18 (frontend): `npm run lint`, `typecheck`,
  `build` clean; `vitest related` on the 54 changed frontend files 1296
  passed (144 files). Walked in the running app on a scratch Postgres: sign-in
  and Dashboard, all seven Monitoring tabs and sub-tabs, a custom dashboard
  with Wall mode in and out, device page, Top Lists, Availability Export CSV
  (0 console and HTTP errors). Not walked (needs seeded data): Topology map
  with nodes and Path Mode, chart and panel content. `npm run audit:gate`
  and the full vitest suite left to CI.

### Not queued

- [ ] **MP-66 [L each]: Vendor deep views** - F5, Cisco Catalyst SD-WAN,
  ACI, Nexus vPC, Arista MLAG, ASA / FTD rule hit counts. Needs a choice of
  vendor and its API reference first.
- [ ] **MP-67 [S / L]: Time zone and languages** - a per-user time zone or
  UTC switch (small); translated text (large, needs a decision).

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

- [ ] **Topology export (Visio, richer diagrams)** - built: the Topology page exports PNG, SVG and JSON (`pages/Topology/exporters.ts`), and the network documentation report saves an SVG and a draw.io diagram of one group (`netcontrol/routes/reporting.py`). Left: Visio (vsdx); device metadata (model, IP, role) and link labels (speed, utilization) in the exported diagrams; VLAN annotations; filtered exports by site, L2 only and L3 only. *Why: network teams live in Visio diagrams for documentation, presentations, and change planning. Auto-generated editable diagrams from live discovery data save hours of manual drawing and stay current with the actual network state.*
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

- [x] **Chart-axis timestamp shift** - fixed at the chart boundary: the
  time-series chart turns every point and marker time into an instant with
  `chartTime` (`lib/chartLayout.ts`, `parseBackendDate`: a naive server time
  is UTC), so the axis and hover labels are local time for every caller;
  `lib/chartLayout.test.ts`. No other chart has a time axis.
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
- [ ] **M: Topology map device icons are squeezed sideways.** Reported 2026-12-18: on the live map (`/topology`) a device's icon is drawn narrower than its shape inside the node circle (seen on a firewall: a tall, thin shield), after map changes of the past few weeks. Find the change (node image sizing in `pages/Topology/Topology.tsx`, the icon files' aspect ratio, the Tidy tree restyle) and keep each icon's own proportions at every zoom level and in the HTML export.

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

## Topology map at 7,000 devices

Measured 2026-12-17 on a scratch database: an invented map of 70 inventory
groups of 100 devices each (2 core, 8 distribution, 90 access), 7,000 nodes
and 13,859 discovered links, tidy layout, monitoring off. Browser: headless
Edge 159, 1600x900 window, device pixel ratio 1, the live page served by the
Vite dev server (vis-network runs the same code as in the built bundle). One
machine, so read the times as ratios. A frame is one redraw of the map, timed
from inside the page; pan is a 60-step mouse drag, zoom 30 wheel steps.
"Zoomed in" is about 80 devices in view in both. The live map's canvas was
1268x487, the export's 1310x848 (the export draws more pixels).

| | Live map (`/topology`) | HTML export |
|---|---|---|
| Server response | `/api/topology`: 507 ms cold, 20 ms cached; 4.42 MB (210 kB gzip) | `/api/topology/export.html`: 9.0-16.4 s; 11.1 MB |
| Page load to first map frame | 2.3-2.5 s (data in at 1.2-1.4 s) | 0.5 s after the file is read |
| Load to map settled (no redraw for 2 s) | 4.0-4.1 s | 0.5 s |
| Longest task while loading | 1.05-1.08 s | 0.32 s |
| Frame while panning, whole map (median / p95) | 56-79 / 70-96 ms (13 fps) | 2.6 / 3.9 ms |
| Frame while zooming, whole map | 77-83 / 93-103 ms (11 fps) | 2.3 / 7.3 ms |
| Frame while panning, zoomed in | 22-24 / 27-29 ms | 1.2 / 1.7 ms |
| Frame while zooming, zoomed in | 22 / 24-30 ms | 1.5 / 2.4 ms |
| JS heap after load | 94 MB | 37 MB |

The same fixes tried on the running page (patched from the test script, no
product change), frame medians in ms:

| Variant | Pan, whole map | Zoom, whole map | Pan, zoomed in | Zoom, zoomed in |
|---|---|---|---|---|
| As shipped | 78.9 | 78.4 | 22.2 | 22.1 |
| Off-screen links skipped | 78.7 | 80.5 | 3.3 | 4.8 |
| + nodes drawn as plain dots | 49.7 | 46.5 | 3.1 | 4.3 |
| + no links while moving (upper bound only) | 21.8 | 23.4 | 1.6 | 2.0 |

### Causes

1. **Every link is drawn on every frame, in view or not.** vis-network skips
   nodes outside the view (`_drawNodes`,
   `netcontrol/static/frontend/node_modules/vis-network/standalone/esm/vis-network.js:16562`)
   but `_drawEdges` and `_drawArrows` (`:16607`, `:16623`) walk all 13,859
   links, each time working out its style (`Edge.getFormattingValues`,
   `getColor`, which parses the colour again) and its curve: the tidy layout
   gives every link a `cubicBezier` or `curvedCW` curve
   (`netcontrol/static/frontend/src/pages/Topology/Topology.tsx:977-984`).
   Zoomed in, link drawing was about 70% of the profile; skipping the off-screen
   ones took a frame from 22 ms to 3.3 ms. The export tests each link's box
   against the view first (`netcontrol/integrations/meraki/viewer_template.html:549`, `:561`).
2. **No lighter drawing when zoomed out.** At the whole-map scale (0.03)
   every device is still a `circularImage` (`Topology.tsx:727-728`): a save,
   clip, image draw and restore per node, 24% of the profile, and all links
   are drawn although each is under a pixel wide. The export switches to
   plain dots and leaves out the LAN links below scale 0.22
   (`viewer_template.html:548`, `:557`, `:500-503`). Dots alone took the
   whole-map frame from 79 ms to 50 ms.
3. **vis-network has a per-node cost of its own.** With dots and no links,
   7,000 nodes still took 22 ms a frame (style worked out per node per
   frame, `vis-network.js:23778`, `:24037`) against 2.6 ms in the export.
   Options cannot remove it: at that scale the map must draw the dots itself.
4. **The first draw is one long task.** `renderGraph`
   (`Topology.tsx:1028-1190`) works out the tidy tree, builds 7,000 vis
   nodes and 13,859 edges and draws the first frame (160 ms) in one 1.05 s
   task. 242 ms of it is `compareLabels` (`netcontrol/static/frontend/src/pages/Topology/layout.ts:161-166`):
   `localeCompare` with options builds a new collator on every comparison.
5. **The fit after loading costs 1.6 s.** The first fit is animated
   (`Topology.tsx:1351`, 300 ms), and vis-network counts the animation in
   frames, assuming 60 a second (`vis-network.js:39516`): 18-19 frames of
   60-170 ms each before the map settles.
6. **The export is slow on the server, not in the browser.** 8.0 s of its
   9 s is the detail of each device read one host at a time
   (`netcontrol/routes/meraki_topology.py:3490-3494`, `collected_sections`
   in `netcontrol/integrations/meraki/enrich.py:81`: several queries per
   host, 7,000 hosts in a row). The layout and page take under 1 s
   (`graph_to_snapshot` 0.48 s, `render_topology_html` 0.23 s). The live
   map's own API is not the bottleneck.

### Reuse the export's drawing code?

No, not the code; yes, its two ideas. `draw()` in `viewer_template.html`
draws the export's own snapshot (kinds, site boxes, routes) and has its own
hit testing, selection and search; the live page needs vis-network for
dragging and pinning nodes, selection, tooltips, the hierarchical and physics
layouts, the DataSet diffs of `networkSync.ts` and the Path Mode dimming.
The template is a standalone file with no imports, so nothing can be shared
as a module either. Bring its view test (skip what is off screen) and its
zoomed-out level of detail (dots, no per-link styling) into the live map's
renderer, a few dozen lines, as in the fixes below.

### Fixes, in order (one change each)

- [x] **Skip off-screen links.** For each new vis-network instance, replace
  the renderer's `_drawEdges` and `_drawArrows` with the same loop that first
  tests the link's box (its two ends, padded for the curve) against the view.
  It is a private vis-network API: pin the version and cover it with a test.
  Measured: zoomed-in frames 22 ms to 3.3 ms (pan), 22 to 4.8 ms (zoom).
  Done 2026-12-17: `src/pages/Topology/edgeCulling.ts`, applied in
  `networkSync.ts`; vis-network pinned to 10.1.5, and `edgeCulling.test.ts`
  checks the installed copy still has the two loops. Pads the box by half the
  link's span (curve), half its label width and 40 units. Same seed and
  script, on the shipped page; "before" puts vis-network's own loops back on
  the same instance, two rounds each, frame median / p95 in ms:

  | | Pan, whole map | Zoom, whole map | Pan, zoomed in | Zoom, zoomed in |
  |---|---|---|---|---|
  | Before | 78.9-84.8 / 102-109 | 79.3-79.6 / 96-101 | 21.2-21.8 / 24-27 | 22.0-22.4 / 28-30 |
  | After | 83.0-85.3 / 105-107 | 79.7-80.9 / 95-101 | 5.5-5.7 / 8-9 | 6.9-8.6 / 10-13 |

  Zoomed in, 97-334 of 13,790 links are drawn a frame instead of all. The
  whole map holds every link in view, so it is unchanged: the dots and
  batched links below are its fixes. Screenshots with and without the patch
  at nine views (three places, scales 0.25, 0.62, 1.5) match to within one
  colour level on at most 36 pixels; selecting and dragging a node work.
- [x] **Fit a large map without animation.** On the first draw of a map over
  `LARGE_MAP_NODES`, call `fit` with no animation (`Topology.tsx:1351`).
  Saves about 1.6 s before the map settles at 7,000 devices.
  Done 2026-12-17: also covers a map over the link limit, and the fit after
  a force or hierarchical layout. Same seed and script, three loads each;
  "before" is the same tree with the animated fit put back:

  | | Before | After |
  |---|---|---|
  | Page load to first map frame | 1.6-2.5 s | 1.7-2.2 s |
  | Load to map settled (no redraw for 2 s) | 3.1-4.2 s | 2.0-2.6 s |
  | Redraws while loading | 19 | 3 |

  The first view is now the one the **Fit** button gives. The animated fit
  ended zoomed in too far, with the bottom rows of devices outside the view.
  A 200-device map still animates.
- [ ] **One collator for label order.** `compareLabels` (`layout.ts:161`)
  uses one shared `Intl.Collator({ numeric: true, sensitivity: 'base' })`.
  About 240 ms off the 1.05 s first-draw task; same order.
- [ ] **Dots when zoomed out.** On a large map below a scale threshold
  (labels are not drawn there anyway), the renderer's node pass draws each
  node as a filled circle in its status colour, batched by colour, and the
  normal pass comes back above it. Measured with vis-network's own dots: 79
  to 50 ms; drawing them directly removes the per-node cost of cause 3.
- [ ] **Batched links when zoomed out.** Below the same threshold, draw the
  links as straight segments, one path per colour, instead of one styled
  curve each. Keeps the links on screen while moving (the choice noted at
  `Topology.tsx:1118`) at a fraction of the cost; hiding them altogether
  measured 50 to 22 ms, so expect close to that.
- [ ] **Export: read device detail in bulk.** Replace the per-host
  `collected_sections` loop with queries over all hosts at once (8.0 s of the
  9 s export at 7,000 devices).
