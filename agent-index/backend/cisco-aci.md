# Cisco ACI

[Integration flow](integrations.md#data-flow-one-collection) · [Operator guide](../../docs/cisco-aci.md)

## Configuration history

`netcontrol/integrations/cisco_aci/config.py` selects policy attributes
with `CONFIG_FIELDS` independently of the map fields in `model.py`.
`collector.py` keeps each accepted page's last DN and time per partition,
including on unchanged reads. Changes join `aaaModLR` by exact DN between
the two page observations. `create_meraki_snapshot` saves
the version atomically under the source lock, separate from map retention.
`routes/db/meraki.py` clears history on an access revision change.
`meraki_topology.py` gates list and comparison by both features and scope.
UI: `AciConfigHistory.tsx` in Map Sources. Tests: `tests/test_cisco_aci_source.py`.

## Monitoring and forwarding

`cisco_aci/`: APIC in Sources. `availability.py` qualifies controllers,
switches, fabric links and runtime connections. `metrics.py` selects
fabric, tenant and EPG health scores. `apply_topology_entity_states`
stores them under the source revision lock; `entity_values.record_aci_values`
judges the rules. Health rows have no uptime target.
`cisco_aci/forwarding.py` projects groups and external attachments.
`netcontrol/routes/cisco_aci_alerts.py` reads `faultInst` separately;
`cisco_aci/faults.py` orders transitions per occurrence. Only an explicit
APIC clear resolves a fault, even after an empty read.
`meraki/subnets.py` indexes learned addresses only. `pathtrace/aci.py`
checks the contracts and follows confirmed links to the destination or
the L3Out policy boundary, including in the HTML export.
