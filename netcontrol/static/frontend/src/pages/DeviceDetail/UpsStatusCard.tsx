import type { VendorStatus } from '@/api/deviceDetail';
import { Badge } from '@/components/Badge';

import { Item, ItemNode } from './DeviceInfoBar';
import { unit } from './format';
import { formatPower, formatRuntime, upsBatteryTone, upsOutputTone } from './ups';
import { VendorStatusGrid } from './VendorStatusGrid';

const pct = (value: number | null | undefined) => (value != null ? `${value}%` : 'N/A');

/**
 * An APC Smart-UPS's newest state, read by the monitoring poll through its
 * Network Management Card: output and battery state, capacity, runtime,
 * load, input and output power, last transfer cause, temperatures, and the
 * UPS and card identity. Nothing until the first poll. A UPS or power strip
 * of another maker has the same state (kind `apc_ups`) with `unit` set: a
 * power strip shows its input, load, alarms and outlets and no battery.
 */
export function UpsStatusCard({ vendor }: { vendor: VendorStatus | undefined }) {
  if (!vendor || vendor.kind !== 'apc_ups') return null;
  const ups = vendor.status;
  const card = [ups.nmc_model, ups.nmc_firmware && `firmware ${ups.nmc_firmware}`].filter(Boolean).join(', ');
  const alarms = [ups.overloaded && 'overload', ...(ups.faults ?? [])].filter(Boolean).join(', ');
  if (ups.unit === 'pdu') {
    const outlets = ups.outlets ?? [];
    const on = outlets.filter((outlet) => outlet.state === 'on').length;
    return (
      <VendorStatusGrid label="Power strip status" polledAt={vendor.polled_at}>
        <ItemNode
          label="Input"
          node={<Badge tone={upsOutputTone(ups.output_status)}>{ups.output_status_label || 'Unknown'}</Badge>}
        />
        <Item label="Load" value={pct(ups.output_load_pct)} />
        <Item label="Input power" value={formatPower(ups.input_voltage_v, ups.input_frequency_hz)} />
        <Item label="Active power" value={unit(ups.input_power_w, 'W')} />
        <Item label="Unit alarms" value={alarms || 'None'} />
        <Item label="Outlets" value={outlets.length ? `${outlets.length} (${on} on)` : 'N/A'} />
        <Item label="Highest outlet power" value={unit(ups.outlet_power_max_w, 'W')} />
        <Item label="Model" value={ups.model || 'N/A'} />
        <Item label="Serial" value={ups.serial || 'N/A'} />
        <Item label="Firmware" value={ups.nmc_firmware || 'N/A'} />
      </VendorStatusGrid>
    );
  }
  return (
    <VendorStatusGrid label="UPS status" polledAt={vendor.polled_at}>
      <ItemNode
        label="UPS output"
        node={<Badge tone={upsOutputTone(ups.output_status)}>{ups.output_status_label || 'Unknown'}</Badge>}
      />
      <ItemNode
        label="Battery"
        node={
          <span style={{ display: 'flex', gap: 'var(--space-1)', flexWrap: 'wrap' }}>
            <Badge tone={upsBatteryTone(ups.battery_status, ups.battery_needs_replacing)}>
              {ups.battery_status_label || 'Unknown'}
            </Badge>
            {ups.battery_needs_replacing && <Badge tone="warning">Replace battery</Badge>}
          </span>
        }
      />
      <Item label="Battery capacity" value={pct(ups.battery_capacity_pct)} />
      <Item label="Runtime left" value={formatRuntime(ups.runtime_minutes)} />
      <Item label="Output load" value={pct(ups.output_load_pct)} />
      <Item label="Input" value={formatPower(ups.input_voltage_v, ups.input_frequency_hz)} />
      <Item label="Output voltage" value={unit(ups.output_voltage_v, 'V')} />
      <Item label="Last transfer" value={ups.last_transfer_cause_label || 'N/A'} />
      <Item label="Battery temperature" value={unit(ups.battery_temperature_c, '°C')} />
      {ups.probe_temperature_c != null && (
        <Item label="Probe temperature" value={unit(ups.probe_temperature_c, '°C')} />
      )}
      {ups.unit && <Item label="Unit alarms" value={alarms || 'None'} />}
      <Item label="UPS model" value={ups.model || 'N/A'} />
      <Item label="UPS firmware" value={ups.firmware || 'N/A'} />
      <Item label="UPS serial" value={ups.serial || 'N/A'} />
      <Item label="Management card" value={card || 'N/A'} />
    </VendorStatusGrid>
  );
}
