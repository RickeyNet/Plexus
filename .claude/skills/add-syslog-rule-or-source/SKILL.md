---
name: add-syslog-rule-or-source
description: Use when adding a Plexus built-in syslog alert rule or trigger for a vendor message form, a new vendor syslog format, a syslog receiver transport or setting (UDP/TCP/TLS), or SNMP trap naming or trap rules.
---

# Add a syslog rule, source or trap rule

## Inputs

- `agent-index/backend/monitoring.md`: "Key files", "Data flow", "Gotchas"
  (`agent-index/generated/sections/backend-monitoring.md`).
- Parity: `netcontrol/integrations/CLAUDE.md`; rows in
  `docs/vendor-monitoring-coverage.md` "Device syslog (inventory hosts)",
  "SNMP traps (inventory hosts)" and their rule pack tables.
- Code: `netcontrol/syslog_rules.py` (outline it), `syslog_vendor_formats.py`,
  `trap_rules.py`, `netcontrol/snmp_traps/`, `netcontrol/routes/metrics_engine.py`.
- Generic alert plumbing: the `add-monitoring-metric-or-alert` skill.

## Steps

1. Intake: `handle_syslog_message` (UDP, and TCP/TLS frames from
   `syslog_stream.py`) queues rows; `_flush_trap_syslog_batch` stores them in
   `trap_syslog_events` and maps source IP to host with
   `listener_sources.inventory_host_id`. Only inventory hosts reach the rules.
2. A message form: the tag is `%FAC-SEV-MNEMONIC` without the digit, the Junos
   tag, or `vendor_tag` (FortiOS `FGT-<logid>`, PAN-OS, AOS-CX, AOS-Switch);
   untagged lines match by program. A new vendor format adds a tag function in
   `syslog_vendor_formats.py`.
3. Built-in rule: add `_m(...)` (or `_p(...)` by program) matchers to the
   shared tuples (`INTERFACE_DOWN`, `MODULE_DOWN` ...) or a `BuiltinRule` in
   `BUILTIN_RULES`; name the vendor in `families`. Triggers: `CONFIG_CHANGE`,
   `repoll_reason`. Fixed patterns use Python `re`; custom rules run RE2.
4. Alerts: `apply_actions` calls `db.create_monitoring_alert` (type `syslog`
   or `trap`, metric `syslog_<key>`); a clear resolves only its own host and
   source. Custom rules and overrides: `syslog_alert_rules` via
   `routes/db/syslog_rules.py`; counters rebuilt by `restore_state`.
5. Traps: add the `TrapDef` to the vendor module in `netcontrol/snmp_traps/`
   (new vendor: list it in `TABLES`), then a `TrapRule` in `TRAP_RULES`.
6. Transport or setting: `EVENT_RECEIVER_DEFAULTS` in `state.py`,
   `EventReceiverConfigRequest`, `_apply_stream_listeners`; TLS client
   binding is `syslog_tls.peer_mismatch`. UI:
   `src/pages/Settings/EventReceiversTab.tsx`, `SyslogTlsSection.tsx`; rules: `src/pages/Monitoring/SyslogRulesTab.tsx`,
   `TrapRulesSection.tsx`, `SyslogActivitySection.tsx`. A new rule word may
   need a `related_rule` hint in `syslog_activity.py`.
7. Tests: add invented samples per vendor form to `SAMPLES` in
   `tests/test_syslog_vendor_rules.py` plus a near miss (host fw1,
   192.0.2.0/24); Cisco/Junos go in `tests/test_syslog_rules.py`, traps in
   `tests/test_snmp_traps.py` built from the MIB. Say no form was checked on a
   live device.
8. Docs: `docs/syslog-rules.md` or `docs/snmp-traps.md`, the coverage row,
   `CHANGELOG.md`.

Finish: `python tools/verify.py` (it rebuilds the agent index).
