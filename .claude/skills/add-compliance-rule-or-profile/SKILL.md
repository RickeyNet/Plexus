---
name: add-compliance-rule-or-profile
description: Use when adding a Plexus compliance rule type, a built-in compliance profile or rule, or a Meraki compliance check, or changing compliance scans, assignments, results or export.
---

# Add a compliance rule, profile or check

## Inputs

- `agent-index/backend/other-subsystems.md`: "Key files", "Gotchas, one per
  subsystem".
- Folder rules: `netcontrol/routes/CLAUDE.md`, `routes/db/CLAUDE.md`,
  `routes/migrations/CLAUDE.md`, `netcontrol/integrations/CLAUDE.md`.
- Code: `netcontrol/routes/compliance.py`, `routes/builtin_compliance_profiles.py`,
  `netcontrol/integrations/meraki/compliance.py`, `netcontrol/routes/meraki_compliance.py`.

## Steps

1. Host rules: `_evaluate_rule` knows `must_contain`, `must_not_contain`
   (line-anchored, a `no ...` line is no match), `regex_match`, `regex_not_match`,
   `section_match` (each section `section`, `section_if` and
   `section_unless` select; a global command in `default_if` passes them
   all but those `default_unless` matches; RE2 via `routes/user_regex.py`:
   no lookarounds or backreferences) and `config_check`, a check of every
   neighbor or interface: a `@_check` function in
   `netcontrol/compliance_checks.py` (list it in `docs/compliance.md` and
   `ProfileModals.tsx`). A new type goes there and in `validate_regex_rules`.
2. Built-ins are tuples in `BUILTIN_PROFILES`. `routes/seed.py` creates them on
   first install only; `load_builtin_compliance_profiles` updates existing
   ones by name. A fix to a pattern users already hold needs a migration (see
   `0080_compliance_builtin_patterns_re2.py`). Examples use documentation
   ranges only.
   A built-in rule with `remediation` needs an entry (description, impact,
   risk, `remediation_needs_edit`) in `routes/builtin_compliance_guidance.py`
   (tested); stored copies get it at read time through
   `netcontrol/compliance_guidance.py`.
   Fixes: `netcontrol/routes/compliance_remediation.py`.
3. Host scans read the config through `get_device_config` (a fresh Config
   Backups record, else the device); `_evaluate_host_compliance` returns an
   `error` result whose reason `scan_error_reason` reads. Bulk and scan-now
   are background jobs; storage: `routes/db/topology.py`; export:
   `netcontrol/compliance_report.py`.
4. Meraki: a check is a `@_check` evaluator in `CHECKS` reading payloads
   named in `ENDPOINTS`; add sample data to `build_sample_compliance_raw`.
   Host scans skip rules of type `meraki`. No remediation. Storage:
   `routes/db/meraki_compliance.py`; export: `meraki/compliance_report.py`.
5. Frontend: `src/pages/Compliance/`, `src/api/compliance.ts`.
6. Tests: `tests/test_compliance_rules.py` (evaluator, built-ins compile),
   `tests/test_compliance_checks.py` (`config_check`),
   `tests/test_compliance_scan_jobs.py` (patch `_evaluate_host_compliance`),
   `tests/test_compliance_bulk_assign.py`, `tests/test_meraki_compliance.py`.
7. Docs: `docs/compliance.md` or `docs/meraki-compliance.md`.

Finish: `python tools/verify.py`.
