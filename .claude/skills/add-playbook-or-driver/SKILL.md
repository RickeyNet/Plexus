---
name: add-playbook-or-driver
description: Use when adding a Plexus playbook in templates/playbooks/ or an SSH device driver in netcontrol/drivers/, or adding vendor-specific device commands.
---

# Add a playbook or a device driver

## Inputs

- No `agent-index/generated/`? Run `python tools/build_agent_index.py` first.
- `agent-index/backend/jobs-and-playbooks.md`: "Job lifecycle", "Output streaming
  and redaction", "Secrets and credentials", "Playbooks", "Device drivers"
  (`agent-index/generated/sections/backend-jobs-and-playbooks.md`).
- Folder rules: `templates/playbooks/CLAUDE.md`, `netcontrol/drivers/CLAUDE.md`.
- Code: `templates/playbooks/_common.py`, `netcontrol/drivers/base.py`.

## A playbook

1. Read `templates/playbooks/template_configurator.py` (real device path) and
   `_common.py`; reuse `run_device_session`, `connect_device`,
   `pin_snmp_engine_id`, `simulate_connect`, `SESSION_INPUTS`.
2. Create `templates/playbooks/<name>.py` (no leading `_`); set
   `filename = "<name>.py"`; declare `parameters_schema` (include
   `*SESSION_INPUTS` for SSH playbooks); honour `dry_run` or set
   `supports_dry_run = False`.
3. Vendor-specific commands belong in the driver (a `Driver` method), not in
   `if device_type ==` chains.
4. Add it to `BUILTIN_PLAYBOOK_FILES` in `netcontrol/routes/playbooks.py`.
5. Tests: `tests/test_<name>_playbook.py` driving `execute_playbook` with a fake
   session (pattern: `tests/test_snmpv3_playbook.py`,
   `tests/test_playbook_device_session.py`); add `tests/test_jobs.py` if the
   queue is touched. Example addresses use documentation ranges only.

## A device driver

1. Copy the closest driver (`cisco_xr.py` is well commented);
   `@register_driver class XDriver(Driver)` with `device_types`, `vendor`,
   `display_name`; override only the capabilities it supports. A CLI platform
   also gets a `show_commands` allow list with its alert `topics` (`netcontrol/drivers/show_commands.py`).
2. Import the module in `netcontrol/drivers/__init__.py`.
3. Other device-type lists (grep an existing type such as `juniper_junos`):
   `_SSH_SESSION_TYPES` and type inference in `netcontrol/routes/inventory.py`,
   SNMP detection in `netcontrol/routes/snmp.py`, `DEVICE_TYPE_MAP` in
   `netcontrol/ansible_device_types.py` (with its collection in
   `requirements-ansible.yml` and `requirements-ansible-git.yml`, or an `UNSUPPORTED_DEVICE_TYPES` entry, and a
   row in `docs/jobs.md`; `python tools/check_ansible_collections.py`), `netcontrol/health_checks.py`,
   `netcontrol/module_health.py`, `netcontrol/hardware_components.py`,
   `netcontrol/integrations/pathtrace/platforms.py`, frontend
   `src/lib/deviceTypes.ts`.
4. Vendor parity: a version classifier in
   `netcontrol/integrations/software/versions.py`, an advisory source or a
   documented gap, a per-vendor doc, and `docs/vendor-monitoring-coverage.md`.
5. Tests: cases in `tests/test_drivers.py` (or a vendor file such as
   `tests/test_aruba_drivers.py`) built from invented sample output.

Finish: `python tools/verify.py` (it rebuilds the agent index).
