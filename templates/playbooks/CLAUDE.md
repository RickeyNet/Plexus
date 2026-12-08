# Playbooks: rules for this folder

Guide: `agent-index/backend/jobs-and-playbooks.md`. Steps: the
`add-playbook-or-driver` skill.

- **Reuse the session helpers** in `_common.py` (`run_device_session`,
  `connect_device`, `SESSION_INPUTS`); do not open Netmiko sessions by hand.
- **Vendor commands live in drivers** (`netcontrol/drivers/`), not in
  `if device_type ==` chains here.
- **Secrets:** `{{secret.NAME}}` resolves at run time and the job log redacts the
  value; never log a resolved secret or credential yourself.
- **Dry run:** honour `dry_run`, or set `supports_dry_run = False`.
- **Examples and defaults use invented data:** documentation IP ranges
  (`192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`), `example.com`.
- **A new built-in playbook** is added to `BUILTIN_PLAYBOOK_FILES` in
  `netcontrol/routes/playbooks.py` and gets a `tests/test_<name>_playbook.py`.
