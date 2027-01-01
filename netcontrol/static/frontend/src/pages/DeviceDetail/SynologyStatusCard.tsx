import type { VendorStatus } from '@/api/deviceDetail';
import { Badge } from '@/components/Badge';
import { formatBytes } from '@/pages/NetworkTools/formatting';

import { Item, ItemNode } from './DeviceInfoBar';
import { unit } from './format';
import { diskClass, nasTone, problemSummary, volumeState, worstClass } from './synology';
import { VendorStatusGrid } from './VendorStatusGrid';

// A large storage system has thousands of volumes: the card lists the first.
const MAX_VOLUME_ROWS = 30;

function State({ label, kind }: { label: string | undefined; kind: string | undefined }) {
  return <Badge tone={nasTone(kind)}>{label || 'N/A'}</Badge>;
}

/**
 * A Synology NAS's newest state, read by the monitoring poll over the
 * Synology MIBs: system, power, fans and temperature, the disks and each
 * volume / storage pool, the High Availability cluster when there is one,
 * and the model, serial and DSM version with its update state. Nothing
 * until the first poll. A storage system of another maker (`reader` set)
 * shows what its maker's MIB gives: drives, pools or volumes and space.
 */
export function SynologyStatusCard({ vendor }: { vendor: VendorStatus | undefined }) {
  if (!vendor || vendor.kind !== 'synology_dsm') return null;
  const nas = vendor.status;
  const fans = worstClass(nas.system_fan_status_class, nas.cpu_fan_status_class);
  const fanLabel = fans === 'ok' ? 'Normal' : fans === 'failed' ? 'Failed' : fans ? 'Unknown' : '';
  const disks = nas.disks ?? null;
  const diskKinds = (disks ?? []).map(diskClass);
  const diskProblems = (disks ?? []).filter((_disk, i) => diskKinds[i] === 'failed' || diskKinds[i] === 'degraded');
  const diskTemps = (disks ?? []).map((d) => d.temperature_c).filter((t): t is number => t != null);
  const hottest = diskTemps.length ? Math.max(...diskTemps) : null;
  const hasHa = nas.ha_cluster_status_label || nas.ha_heartbeat_status_label;
  // The system, power, fan, thermal and DSM rows are Synology's own objects.
  const dsm = !nas.reader;
  const volumes = nas.volumes ?? [];
  const shown = volumes.slice(0, MAX_VOLUME_ROWS);
  return (
    <VendorStatusGrid label="NAS status" polledAt={vendor.polled_at}>
      {dsm && (
        <>
          <ItemNode label="System" node={<State label={nas.system_status_label} kind={nas.system_status_class} />} />
          <ItemNode label="Power" node={<State label={nas.power_status_label} kind={nas.power_status_class} />} />
          <ItemNode label="Fans" node={<State label={fanLabel} kind={fans} />} />
          <ItemNode label="Thermal" node={<State label={nas.thermal_status_label} kind={nas.thermal_status_class} />} />
          <Item label="System temperature" value={unit(nas.temperature_c, '°C')} />
        </>
      )}
      <ItemNode
        label="Disks"
        node={
          disks == null ? (
            <span>N/A</span>
          ) : (
            <span style={{ display: 'flex', gap: 'var(--space-1)', flexWrap: 'wrap' }}>
              <span>{disks.length}</span>
              {problemSummary(diskKinds) && (
                <Badge tone={nasTone(worstClass(...diskKinds))}>{problemSummary(diskKinds)}</Badge>
              )}
            </span>
          )
        }
      />
      {diskProblems.map((disk) => (
        <ItemNode
          key={`disk-${disk.index}`}
          label={disk.name}
          node={
            <Badge tone={nasTone(diskClass(disk))}>
              {[disk.status_label, disk.health_label && `health ${disk.health_label.toLowerCase()}`]
                .filter(Boolean)
                .join(', ')}
            </Badge>
          }
        />
      ))}
      <Item label="Hottest disk" value={unit(hottest, '°C')} />
      {shown.map((volume) => {
        const state = volumeState(volume);
        // A row with space and no state of its own (a NetApp volume) shows its space alone.
        const hasState = volume.summary != null || Boolean(volume.status_label);
        const size =
          volume.total_bytes != null && volume.used_pct != null
            ? `${volume.used_pct}% used of ${formatBytes(volume.total_bytes)}`
            : '';
        return (
          <ItemNode
            key={`volume-${volume.index}`}
            label={volume.name}
            node={
              <span style={{ display: 'flex', gap: 'var(--space-1)', flexWrap: 'wrap', alignItems: 'center' }}>
                {(dsm || hasState || !size) && <State label={state.label} kind={state.kind} />}
                {size && <span>{size}</span>}
              </span>
            }
          />
        );
      })}
      {volumes.length > shown.length && (
        <Item label="More storage" value={`${volumes.length - shown.length} more not shown`} />
      )}
      {hasHa && (
        <ItemNode
          label="HA cluster"
          node={
            <State
              label={[nas.ha_cluster_status_label, nas.ha_heartbeat_status_label && `heartbeat ${nas.ha_heartbeat_status_label.toLowerCase()}`]
                .filter(Boolean)
                .join(', ')}
              kind={worstClass(nas.ha_cluster_status_class, nas.ha_heartbeat_status_class)}
            />
          }
        />
      )}
      {dsm && (
        <>
          <Item label="Model" value={nas.model || 'N/A'} />
          <Item label="Serial" value={nas.serial || 'N/A'} />
          <Item label="DSM version" value={nas.version || 'N/A'} />
          <ItemNode
            label="DSM update"
            node={
              nas.upgrade_available_label ? (
                <Badge tone={nas.upgrade_available === 1 ? 'warning' : 'neutral'}>{nas.upgrade_available_label}</Badge>
              ) : (
                <span>N/A</span>
              )
            }
          />
        </>
      )}
    </VendorStatusGrid>
  );
}
