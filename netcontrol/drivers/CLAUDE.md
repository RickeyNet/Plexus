# Device drivers: rules for this folder

Guide: `agent-index/backend/jobs-and-playbooks.md`. Steps: the
`add-playbook-or-driver` skill.

- A driver overrides only the capabilities the platform supports; the base
  class raises `DriverCapabilityError` for the rest, so an unsupported vendor
  fails loudly instead of receiving Cisco syntax.
- `@register_driver` rejects duplicate device types; import a new module in
  `__init__.py`.
- `show_commands` is the command runner's allow list (`show_commands.py`): read
  only, no command that prints a configuration or enters another mode. Its
  `topics` are the commands run for an alert and its `state` those of a state
  capture (parsed in `netcontrol/device_state.py`, or by the driver's
  `state_parsers` where the platform prints its own tables), each on that list.
  A driver without one is skipped by the runner.
- A new device type also appears in other lists (inventory type inference,
  SNMP detection, the Ansible map, health modules, path trace, frontend
  `src/lib/deviceTypes.ts`); the skill lists them.
- A new vendor is held to the vendor parity standard in
  `netcontrol/integrations/CLAUDE.md`: version classifier, advisory source or
  documented gap, docs, coverage matrix.
- Tests are built from invented command output, never output captured from a
  real device.
