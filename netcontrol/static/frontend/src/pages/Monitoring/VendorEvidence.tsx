// The "What Meraki reports" section of the alert detail page: the Meraki
// alerts that explain a topology availability alert (`vendor_evidence` of
// GET /api/monitoring/alerts/{id}), best first. An ambiguous match lists
// every candidate without calling one the cause; an alert Plexus heard of
// after this one was raised says so.
import type { AlertIncidentDetail, AlertVendorEvidence, AlertVendorEvidenceMatch } from '@/api/monitoring';
import { Badge, SeverityBadge } from '@/components/Badge';
import { formatBackendDateTime } from '@/lib/datetime';

import { affectedText, evidenceDevices } from './vendorEvidenceParts';

const MATCH_LABELS: Record<AlertVendorEvidenceMatch['match'], string> = {
  resource: 'About this device or network',
  scope: 'Lists this device among several',
  endpoint: 'About a device at one end',
  network: 'About its network',
  member: 'About a device of this site',
};

const ETHERNET_NOTES: Record<string, string> = {
  denied: 'The access point’s Ethernet status was not readable with this source’s API key.',
  unavailable: 'The access point’s Ethernet status could not be read just now.',
  pending: 'The access point’s Ethernet status is still being read from Meraki. Reopen this alert in a moment.',
  missing: 'Meraki did not list this access point in its Ethernet statuses.',
};

function WirelessInfo({ info }: { info: NonNullable<AlertVendorEvidenceMatch['wireless']> }) {
  const eth = info.ethernet;
  const tel = info.telemetry;
  const note = ETHERNET_NOTES[info.ethernet_status];
  return (
    <div className="text-muted" style={{ margin: 'var(--space-1) 0 0', fontSize: '0.85rem' }}>
      {eth && (
        <p style={{ margin: 0 }}>
          {eth.role === 'cause' ? 'Ethernet (Meraki names this as the cause)' : 'Ethernet (context)'}: {eth.text} Read{' '}
          {formatBackendDateTime(eth.observed_at)}
          {eth.stale ? ', the latest read failed so this may be out of date' : ''}.
          {eth.power_text ? ` ${eth.power_text}.` : ''}
        </p>
      )}
      {!eth && note && <p style={{ margin: 0 }}>{note}</p>}
      {tel && (
        <p style={{ margin: 0 }}>
          At the last collection ({formatBackendDateTime(tel.observed_at)}): {tel.status || 'state not read'}
          {tel.clients != null ? `, ${tel.clients} clients` : ''}
          {tel.radios_off.length ? `, radio off on ${tel.radios_off.join(' and ')}` : ''}.
        </p>
      )}
    </div>
  );
}

function ReadingInfo({ info }: { info: { status: string; observed_at: string; text: string } }) {
  return (
    <p className="text-muted" style={{ margin: 'var(--space-1) 0 0', fontSize: '0.85rem' }}>
      {info.text}
      {info.status === 'ok' && info.observed_at ? ` At the last collection (${formatBackendDateTime(info.observed_at)}).` : ''}
    </p>
  );
}

function SensorInfo({ info }: { info: NonNullable<AlertVendorEvidenceMatch['sensor']> }) {
  return (
    <p className="text-muted" style={{ margin: 'var(--space-1) 0 0', fontSize: '0.85rem' }}>
      Sensor: {info.text}
    </p>
  );
}

function IncidentInfo({ inc }: { inc: AlertIncidentDetail }) {
  const small = { margin: 'var(--space-1) 0 0', fontSize: '0.85rem' } as const;
  const times = inc.times;
  const affected = affectedText(inc);
  return (
    <div className="text-muted" style={small}>
      {(inc.source.organization || inc.source.via.length > 0) && (
        <p style={{ margin: 0 }}>
          Source: Meraki{inc.source.organization ? ` organization ${inc.source.organization}` : ''}
          {inc.source.via.length ? `, received by ${inc.source.via.join(' and ')}` : ''}.
        </p>
      )}
      <p style={{ margin: 0 }}>
        {times.first_seen ? `First seen ${formatBackendDateTime(times.first_seen)}. ` : ''}
        {times.last_seen ? `Last seen ${formatBackendDateTime(times.last_seen)}. ` : ''}
        {times.sent.map((t) => `${t.label} ${formatBackendDateTime(t.value)}. `).join('')}
      </p>
      {affected && <p style={{ margin: 0 }}>{affected}</p>}
      {inc.resources.length > 0 && (
        <ul style={{ margin: 0, paddingLeft: '1.2rem' }}>
          {inc.resources.map((r) => (
            <li key={`${r.serial}|${r.name}`}>
              {r.name || r.serial}
              {r.name && r.serial ? ` (${r.serial})` : ''}
              {r.model ? `, ${r.model}` : ''}
              {r.url && (
                <>
                  {' '}
                  <a href={r.url} target="_blank" rel="noopener noreferrer">
                    Open in Meraki Dashboard
                  </a>
                </>
              )}
            </li>
          ))}
        </ul>
      )}
      {inc.readings.length > 0 && (
        <p style={{ margin: 0 }}>{inc.readings.map((r) => `${r.label}: ${r.value}`).join('; ')}.</p>
      )}
      {inc.dashboard_url && (
        <p style={{ margin: 0 }}>
          <a href={inc.dashboard_url} target="_blank" rel="noopener noreferrer">
            Open this alert in the Meraki Dashboard
          </a>
        </p>
      )}
    </div>
  );
}

function MatchItem({ match }: { match: AlertVendorEvidenceMatch }) {
  const devices = match.incident ? [] : evidenceDevices(match.detail ?? {});
  const where = match.device_name || match.device_serial || match.network_name;
  return (
    <li style={{ marginBottom: 'var(--space-3)' }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 'var(--space-2)', alignItems: 'center' }}>
        <SeverityBadge severity={match.severity} />
        <Badge tone={match.status === 'resolved' ? 'success' : 'warning'} size="sm">
          {match.status === 'resolved' ? 'Resolved' : 'Open'}
        </Badge>
        {match.late && (
          <Badge tone="info" size="sm">
            Reported after this alert
          </Badge>
        )}
        <strong>{match.title || match.alert_type || 'Meraki alert'}</strong>
        {where && <span className="text-muted">{where}</span>}
      </div>
      {match.message && match.message !== match.title && (
        <p style={{ margin: 'var(--space-1) 0 0', overflowWrap: 'anywhere' }}>{match.message}</p>
      )}
      <p className="text-muted" style={{ margin: 'var(--space-1) 0 0', fontSize: '0.85rem' }}>
        {MATCH_LABELS[match.match] ?? match.match}. Started {formatBackendDateTime(match.started_at || match.first_seen)}
        {match.resolved_at ? `, resolved ${formatBackendDateTime(match.resolved_at)}` : ''}
        {match.seen_via.length ? `. Seen by ${match.seen_via.join(' and ')}` : ''}.
        {devices.length > 1 ? ` Affects ${devices.join(', ')}.` : ''}
      </p>
      {match.incident && <IncidentInfo inc={match.incident} />}
      {match.wireless && <WirelessInfo info={match.wireless} />}
      {match.switch && <ReadingInfo info={match.switch} />}
      {match.wan && <ReadingInfo info={match.wan} />}
      {match.sensor && <SensorInfo info={match.sensor} />}
      {match.device && <ReadingInfo info={{ ...match.device, observed_at: '' }} />}
    </li>
  );
}

export function VendorEvidence({ evidence }: { evidence: AlertVendorEvidence | null | undefined }) {
  if (!evidence) return null;
  const { matches, total, ambiguous, hidden = 0 } = evidence;
  return (
    <section className="card" aria-label="What Meraki reports">
      <h3 style={{ marginBottom: '0.5rem' }}>What Meraki reports</h3>
      {matches.length === 0 ? (
        <p className="text-muted" style={{ margin: 0 }}>
          {hidden > 0
            ? `Meraki reported ${hidden} alert${hidden === 1 ? '' : 's'} that your device access does not let you see.`
            : 'Meraki reported no alert about this device, network or link while this alert was open.'}
        </p>
      ) : (
        <>
          {ambiguous && (
            <p style={{ margin: '0 0 var(--space-2)' }}>
              Several Meraki alerts match equally well; any of them may explain this one.
            </p>
          )}
          <ul style={{ margin: 0, paddingLeft: '1.2rem' }}>
            {matches.map((m) => (
              <MatchItem key={m.alert_key} match={m} />
            ))}
          </ul>
          {total > matches.length && (
            <p className="text-muted" style={{ margin: 0 }}>
              And {total - matches.length} more.
            </p>
          )}
        </>
      )}
    </section>
  );
}
