# Device drivers: rules for this folder

Guide: `agent-index/backend/jobs-and-playbooks.md`. Steps: the
`add-playbook-or-driver` skill.

- A driver overrides only the capabilities the platform supports; the base
  class raises `DriverCapabilityError` for the rest, so an unsupported vendor
  fails loudly instead of receiving Cisco syntax.
- `@register_driver` rejects duplicate device types; import a new module in
  `__init__.py`.
- A new device type also appears in other lists (inventory type inference,
  SNMP detection, the Ansible map, health modules, path trace, frontend
  `src/lib/deviceTypes.ts`); the skill lists them.
- A new vendor is held to the vendor parity standard in
  `netcontrol/integrations/CLAUDE.md`: version classifier, advisory source or
  documented gap, docs, coverage matrix.
- Tests are built from invented command output, never output captured from a
  real device.
