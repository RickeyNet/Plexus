import type { ReactNode } from 'react';
import { Link } from 'react-router';

import type { VirtualizationHealth } from '@/api/virtualization';
import { Badge } from '@/components/Badge';
import { DeviceLink } from '@/components/DeviceLink';
import { TracePathLink } from '@/components/TracePathLink';
import { formatBackendDateTime } from '@/lib/datetime';
import { deviceMapPath } from '@/lib/mapPath';
import { severityTone, utilizationTone } from '@/lib/severity';
import {
  NOT_MONITORED,
  NOT_MONITORED_WHY,
  healthAlertsLabel,
  healthLoadParts,
  healthPeakShare,
  healthProviderLabel,
  healthStateLabel,
  healthStateTone,
} from '@/lib/virtualizationHealth';
import { topologyEntityKeyPath } from '@/pages/Monitoring/helpers';

import { useCanOpenHistory } from './virtualizationHooks';

/** The health pieces the Virtualization tabs share: state, load, alerts and the links out. `health` undefined: a record no source reports. */

type Maybe = VirtualizationHealth | undefined;

/** Up, Degraded, Down or Unknown as a badge; "Not monitored" for a record no source reports. */
export function HealthState({ health }: { health: Maybe }) {
  if (!health) {
    return (
      <span className="text-muted" title={NOT_MONITORED_WHY}>
        {NOT_MONITORED}
      </span>
    );
  }
  return (
    <Badge size="sm" tone={healthStateTone(health.state)} title={health.raw_status || undefined}>
      {healthStateLabel(health.state)}
    </Badge>
  );
}

/** What the last collection read ("CPU 42% · Memory 61%"), coloured when a share is high; "Not read" for a gap. */
export function HealthLoad({ health }: { health: Maybe }) {
  if (!health) return <span className="text-muted">-</span>;
  const parts = healthLoadParts(health.load);
  if (parts.length === 0) {
    return (
      <span className="text-muted" title="The last collection read no usage of it: it is off, not connected, or the source gives none.">
        Not read
      </span>
    );
  }
  const peak = healthPeakShare(health.load);
  const tone = peak === null ? 'success' : utilizationTone(peak);
  return (
    <span
      style={tone === 'success' ? undefined : { color: `var(--${tone})`, fontWeight: 600 }}
      title={health.sampled_at ? `Read ${formatBackendDateTime(health.sampled_at)}` : undefined}
    >
      {parts.join(' · ')}
    </span>
  );
}

/** The count of its unresolved alerts, a link to them on its history page for a user who may open it. */
export function HealthAlerts({ health }: { health: Maybe }) {
  const canOpen = useCanOpenHistory();
  if (!health) return <span className="text-muted">-</span>;
  if (health.alerts === 0) return <span className="text-muted">None</span>;
  const badge = (
    <Badge size="sm" tone={severityTone(health.alert_severity)}>
      {healthAlertsLabel(health.alerts)}
    </Badge>
  );
  if (!canOpen) return badge;
  return (
    <Link to={topologyEntityKeyPath(health.entity)} title={`Open the alerts of ${health.name}`} onClick={(e) => e.stopPropagation()}>
      {badge}
    </Link>
  );
}

/**
 * The links out of a monitored record: its history page (state changes,
 * outages, uptime, a chart per value), the inventory device a host is, and
 * that device on the map. Each shows only where it leads somewhere.
 */
export function HealthLinks({ health, hostId, hostName }: { health: Maybe; hostId?: number | null; hostName?: string }) {
  const canOpen = useCanOpenHistory();
  const device = hostId ?? health?.host_id ?? null;
  const links: ReactNode[] = [];
  if (health && canOpen) {
    links.push(
      <Link key="history" to={topologyEntityKeyPath(health.entity)} title={`Open the state changes, outages and usage history of ${health.name}`}>
        History
      </Link>,
    );
  }
  if (device !== null) {
    links.push(
      <DeviceLink key="device" hostId={device} name={hostName ?? health?.name} title="Open the inventory device">
        Device
      </DeviceLink>,
      <TracePathLink key="map" to={deviceMapPath(device, true)} title="Open the Topology map zoomed in on this host and its neighbors">
        Map
      </TracePathLink>,
    );
  }
  if (links.length === 0) return <span className="text-muted">-</span>;
  return (
    <span style={{ display: 'inline-flex', gap: 'var(--space-3)', flexWrap: 'wrap' }} onClick={(e) => e.stopPropagation()}>
      {links}
    </span>
  );
}

/** State, load and alerts on one wrapping line: under the name of a row at phone width. */
export function HealthLine({ health }: { health: Maybe }) {
  return (
    <div style={{ display: 'flex', gap: '0.4rem 0.6rem', flexWrap: 'wrap', alignItems: 'center', fontWeight: 400, fontSize: '0.9em', marginTop: '0.25rem' }}>
      <HealthState health={health} />
      {health && <HealthLoad health={health} />}
      {health && health.alerts > 0 && <HealthAlerts health={health} />}
    </div>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <>
      <dt className="text-muted">{label}</dt>
      <dd style={{ margin: 0 }}>{children}</dd>
    </>
  );
}

/** The Health section of a cluster's or a virtual machine's detail panel. */
export function HealthSummary({ health, hostId }: { health: Maybe; hostId?: number | null }) {
  return (
    <section aria-label="Health">
      <div style={{ fontWeight: 600, marginBottom: '0.45rem' }}>Health</div>
      {!health ? (
        <p className="text-muted" style={{ margin: 0 }}>
          {NOT_MONITORED}. {NOT_MONITORED_WHY}
        </p>
      ) : (
        <dl style={{ display: 'grid', gridTemplateColumns: 'max-content 1fr', gap: '0.3rem 1rem', margin: 0 }}>
          <Fact label="State">
            <HealthState health={health} />
            {health.raw_status && <span className="text-muted"> {health.raw_status}</span>}
            {health.state_since && <span className="text-muted"> since {formatBackendDateTime(health.state_since)}</span>}
          </Fact>
          <Fact label="Load">
            <HealthLoad health={health} />
          </Fact>
          <Fact label="Alerts">
            <HealthAlerts health={health} />
          </Fact>
          <Fact label="Reported by">
            {healthProviderLabel(health.provider)}
            {health.source && health.source !== healthProviderLabel(health.provider) ? ` · ${health.source}` : ''}
            {health.via_host ? ` · the state of its one host, ${health.via_host}` : ''}
            {health.kind === 'virtual_machine' && health.host ? ` · on ${health.host}` : ''}
          </Fact>
          <Fact label="Open">
            <HealthLinks health={health} hostId={hostId} />
          </Fact>
        </dl>
      )}
    </section>
  );
}
