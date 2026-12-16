import { useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import { useHostOptions } from '@/api/inventory';
import {
  type FlowAlertKind,
  type FlowAlertRule,
  type FlowAlertRuleInput,
  type FlowAppDefinition,
  type FlowAs,
  useCreateFlowAlertRule,
  useCreateFlowAppDefinition,
  useDeleteFlowAlertRule,
  useDeleteFlowAppDefinition,
  useFlowAlertRules,
  useFlowAppDefinitions,
  useFlowTopApplications,
  useFlowTopAs,
  useFlowTopDscp,
} from '@/api/networkTools';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { DeleteButton } from '@/components/DeleteButton';
import { DeviceLink } from '@/components/DeviceLink';
import { QueryError } from '@/components/QueryError';
import { BarChart } from '@/lib/echart';

import { flowApplicationLabel, formatBytes } from './formatting';

interface ViewProps {
  hours: number;
  hostId: number | null;
}

function useIsAdmin(): boolean {
  return useAuthStatus().data?.role === 'admin';
}

function NoFlowData() {
  return (
    <div className="empty-state">
      <p>No flow data in this window.</p>
      <p style={{ fontSize: '0.85em', opacity: 0.7 }}>
        Configure devices to export NetFlow/sFlow/IPFIX to the collector, or widen the time range.
      </p>
    </div>
  );
}

function Skeleton() {
  return <div className="skeleton" style={{ height: '260px' }} />;
}

// ── DSCP ────────────────────────────────────────────────────────────────────

export function DscpView({ hours, hostId }: ViewProps) {
  const dscp = useFlowTopDscp({ hours, hostId });
  if (dscp.error && !dscp.data) return <QueryError what="traffic by DSCP" query={dscp} />;
  if (dscp.isPending) return <Skeleton />;
  const rows = dscp.data ?? [];
  if (rows.length === 0) return <NoFlowData />;
  return (
    <div className="glass-card card">
      <h4 style={{ margin: '0 0 0.5rem' }}>Traffic by DSCP class</h4>
      <BarChart
        categories={rows.map((r) => r.dscp_name)}
        values={rows.map((r) => r.total_bytes)}
        valueFormatter={formatBytes}
        height={240}
      />
      <table className="data-table table-sm" style={{ marginTop: '0.5rem' }}>
        <thead>
          <tr>
            <th>Class</th>
            <th style={{ textAlign: 'right' }}>DSCP</th>
            <th style={{ textAlign: 'right' }}>Traffic</th>
            <th style={{ textAlign: 'right' }}>Flows</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.dscp}>
              <td>{r.dscp_name}</td>
              <td style={{ textAlign: 'right' }}>{r.dscp}</td>
              <td style={{ textAlign: 'right' }}>{formatBytes(r.total_bytes)}</td>
              <td style={{ textAlign: 'right' }}>{r.flow_count}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ── Autonomous systems ──────────────────────────────────────────────────────

function AsTable({ title, rows }: { title: string; rows: FlowAs[] }) {
  return (
    <div className="glass-card card">
      <h4 style={{ margin: '0 0 0.5rem' }}>{title}</h4>
      {rows.length === 0 ? (
        <p className="text-muted">No AS numbers in this window.</p>
      ) : (
        <table className="data-table table-sm">
          <thead>
            <tr>
              <th>AS</th>
              <th style={{ textAlign: 'right' }}>Traffic</th>
              <th style={{ textAlign: 'right' }}>Flows</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.asn}>
                <td>{r.asn ? `AS${r.asn}` : <span className="text-muted">None (0)</span>}</td>
                <td style={{ textAlign: 'right' }}>{formatBytes(r.total_bytes)}</td>
                <td style={{ textAlign: 'right' }}>{r.flow_count}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

export function AsView({ hours, hostId }: ViewProps) {
  const as = useFlowTopAs({ hours, hostId });
  if (as.error && !as.data) return <QueryError what="traffic by AS" query={as} />;
  if (as.isPending) return <Skeleton />;
  const { src, dst } = as.data ?? { src: [], dst: [] };
  if (src.length === 0 && dst.length === 0) return <NoFlowData />;
  return (
    <div className="chart-grid-2col">
      <AsTable title="Source AS" rows={src} />
      <AsTable title="Destination AS" rows={dst} />
    </div>
  );
}

// ── Custom application definitions ──────────────────────────────────────────

const PROTOCOL_CHOICES = [
  { value: 0, label: 'Any' },
  { value: 6, label: 'TCP' },
  { value: 17, label: 'UDP' },
];

function protocolLabel(value: number): string {
  return PROTOCOL_CHOICES.find((p) => p.value === value)?.label ?? String(value);
}

export function CustomApplicationsCard() {
  const isAdmin = useIsAdmin();
  const defs = useFlowAppDefinitions();
  const create = useCreateFlowAppDefinition();
  const remove = useDeleteFlowAppDefinition();
  const [name, setName] = useState('');
  const [protocol, setProtocol] = useState(6);
  const [ports, setPorts] = useState('');
  const [target, setTarget] = useState<FlowAppDefinition | null>(null);

  const [low, high] = ports.split('-').map((p) => Number(p.trim()));
  const portsValid = Number.isInteger(low) && (ports.includes('-') ? Number.isInteger(high) && high >= low : true);

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    create.mutate(
      { name: name.trim(), protocol, port_low: low, port_high: ports.includes('-') ? high : low },
      {
        onSuccess: () => {
          setName('');
          setPorts('');
        },
      },
    );
  };

  return (
    <div className="glass-card card">
      <h4 style={{ margin: '0 0 0.25rem' }}>Custom applications</h4>
      <p className="text-muted" style={{ fontSize: '0.85rem', margin: '0 0 0.5rem' }}>
        Name traffic to a port or port range. A name the exporter sends (NBAR and similar) comes first; a
        definition applies to the records and hourly summaries already kept.
      </p>
      {defs.error && !defs.data && <QueryError what="custom applications" query={defs} />}
      {(defs.data ?? []).length > 0 && (
        <table className="data-table table-sm">
          <thead>
            <tr>
              <th>Name</th>
              <th>Protocol</th>
              <th>Ports</th>
              {isAdmin && <th aria-label="Actions" />}
            </tr>
          </thead>
          <tbody>
            {(defs.data ?? []).map((d) => (
              <tr key={d.id}>
                <td>{d.name}</td>
                <td>{protocolLabel(d.protocol)}</td>
                <td>{d.port_low === d.port_high ? d.port_low : `${d.port_low}-${d.port_high}`}</td>
                {isAdmin && (
                  <td style={{ textAlign: 'right' }}>
                    <DeleteButton onClick={() => setTarget(d)} disabled={remove.isPending} />
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {isAdmin && (
        <form className="toolbar" style={{ marginTop: '0.5rem', alignItems: 'flex-end' }} onSubmit={submit}>
          <label className="form-label">
            Name
            <input className="form-input" value={name} maxLength={64} onChange={(e) => setName(e.target.value)} />
          </label>
          <label className="form-label">
            Protocol
            <select className="form-select" value={protocol} onChange={(e) => setProtocol(Number(e.target.value))}>
              {PROTOCOL_CHOICES.map((p) => (
                <option key={p.value} value={p.value}>
                  {p.label}
                </option>
              ))}
            </select>
          </label>
          <label className="form-label">
            Port or range
            <input
              className="form-input"
              value={ports}
              placeholder="8000-8100"
              onChange={(e) => setPorts(e.target.value)}
            />
          </label>
          <button type="submit" className="btn btn-primary" disabled={!name.trim() || !portsValid || create.isPending}>
            Add application
          </button>
        </form>
      )}
      {create.error && <p className="text-danger">Could not add the application: {create.error.message}</p>}
      <ConfirmDialog
        isOpen={target !== null}
        title="Delete custom application"
        message={<>Delete {target?.name}? Its traffic is named by port again.</>}
        confirmLabel="Delete application"
        loading={remove.isPending}
        onCancel={() => setTarget(null)}
        onConfirm={() => target && remove.mutate(target.id, { onSettled: () => setTarget(null) })}
      />
    </div>
  );
}

// ── Flow alert rules ────────────────────────────────────────────────────────

const KIND_LABELS: Record<FlowAlertKind, string> = {
  talker: 'Talker',
  application: 'Application',
  interface: 'Interface',
};

const DIRECTIONS: Record<FlowAlertKind, { value: string; label: string }[]> = {
  talker: [
    { value: 'any', label: 'Source or destination' },
    { value: 'src', label: 'As source' },
    { value: 'dst', label: 'As destination' },
  ],
  application: [{ value: 'any', label: 'Any' }],
  interface: [
    { value: 'any', label: 'In or out' },
    { value: 'in', label: 'Entering' },
    { value: 'out', label: 'Leaving' },
  ],
};

function ruleTarget(r: FlowAlertRule): string {
  if (r.kind === 'interface') return `${r.match_label || `ifIndex ${r.if_index}`}`;
  return r.match_label || r.match_value;
}

function RuleForm({ hours }: { hours: number }) {
  const create = useCreateFlowAlertRule();
  const hosts = useHostOptions().data ?? [];
  const apps = useFlowTopApplications({ hours, hostId: null });
  const [kind, setKind] = useState<FlowAlertKind>('talker');
  const [name, setName] = useState('');
  const [match, setMatch] = useState('');
  const [direction, setDirection] = useState('any');
  const [hostId, setHostId] = useState<number | null>(null);
  const [ifIndex, setIfIndex] = useState('');
  const [threshold, setThreshold] = useState('100');
  const [windowMinutes, setWindowMinutes] = useState('5');
  const [severity, setSeverity] = useState<FlowAlertRuleInput['severity']>('warning');

  const appChoice = (apps.data ?? []).find((a) => a.app_key === match);
  const ready =
    name.trim() !== '' &&
    Number(threshold) > 0 &&
    Number(windowMinutes) >= 1 &&
    (kind === 'interface' ? hostId !== null && Number(ifIndex) > 0 : match.trim() !== '');

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    create.mutate(
      {
        name: name.trim(),
        kind,
        match_value: kind === 'interface' ? '' : match.trim(),
        match_label: kind === 'application' && appChoice ? flowApplicationLabel(appChoice) : '',
        direction,
        host_id: hostId,
        if_index: kind === 'interface' ? Number(ifIndex) : null,
        threshold_mbps: Number(threshold),
        window_minutes: Number(windowMinutes),
        severity,
        enabled: true,
      },
      { onSuccess: () => setName('') },
    );
  };

  return (
    <form onSubmit={submit} className="stack stack-sm" style={{ marginTop: '0.75rem' }}>
      <div className="toolbar" style={{ alignItems: 'flex-end', flexWrap: 'wrap' }}>
        <label className="form-label">
          Name
          <input className="form-input" value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />
        </label>
        <label className="form-label">
          Watch
          <select
            className="form-select"
            value={kind}
            onChange={(e) => {
              setKind(e.target.value as FlowAlertKind);
              setDirection('any');
              setMatch('');
            }}
          >
            {(Object.keys(KIND_LABELS) as FlowAlertKind[]).map((k) => (
              <option key={k} value={k}>
                {KIND_LABELS[k]}
              </option>
            ))}
          </select>
        </label>
        {kind === 'talker' && (
          <label className="form-label">
            IP address
            <input className="form-input" value={match} placeholder="192.0.2.10" onChange={(e) => setMatch(e.target.value)} />
          </label>
        )}
        {kind === 'application' && (
          <label className="form-label">
            Application
            <select className="form-select" value={match} onChange={(e) => setMatch(e.target.value)}>
              <option value="">Choose a seen application</option>
              {(apps.data ?? []).map((a) => (
                <option key={a.app_key} value={a.app_key}>
                  {flowApplicationLabel(a)}
                </option>
              ))}
            </select>
          </label>
        )}
        <label className="form-label">
          {kind === 'interface' ? 'Exporter' : 'Exporter (optional)'}
          <select
            className="form-select"
            value={hostId ?? ''}
            onChange={(e) => setHostId(e.target.value ? Number(e.target.value) : null)}
          >
            <option value="">{kind === 'interface' ? 'Choose a host' : 'Any exporter'}</option>
            {hosts.map((h) => (
              <option key={h.id} value={h.id}>
                {h.label}
              </option>
            ))}
          </select>
        </label>
        {kind === 'interface' && (
          <label className="form-label">
            Interface index
            <input className="form-input" inputMode="numeric" value={ifIndex} onChange={(e) => setIfIndex(e.target.value)} />
          </label>
        )}
        {DIRECTIONS[kind].length > 1 && (
          <label className="form-label">
            Direction
            <select className="form-select" value={direction} onChange={(e) => setDirection(e.target.value)}>
              {DIRECTIONS[kind].map((d) => (
                <option key={d.value} value={d.value}>
                  {d.label}
                </option>
              ))}
            </select>
          </label>
        )}
        <label className="form-label">
          Above (Mbps)
          <input className="form-input" inputMode="decimal" value={threshold} onChange={(e) => setThreshold(e.target.value)} />
        </label>
        <label className="form-label">
          Over (minutes)
          <input className="form-input" inputMode="numeric" value={windowMinutes} onChange={(e) => setWindowMinutes(e.target.value)} />
        </label>
        <label className="form-label">
          Severity
          <select
            className="form-select"
            value={severity}
            onChange={(e) => setSeverity(e.target.value as FlowAlertRuleInput['severity'])}
          >
            <option value="info">Info</option>
            <option value="warning">Warning</option>
            <option value="critical">Critical</option>
          </select>
        </label>
        <button type="submit" className="btn btn-primary" disabled={!ready || create.isPending}>
          Add rule
        </button>
      </div>
      {create.error && <p className="text-danger">Could not add the rule: {create.error.message}</p>}
    </form>
  );
}

export function FlowAlertRulesView({ hours }: { hours: number }) {
  const isAdmin = useIsAdmin();
  const rules = useFlowAlertRules();
  const remove = useDeleteFlowAlertRule();
  const [target, setTarget] = useState<FlowAlertRule | null>(null);

  return (
    <div className="glass-card card">
      <h4 style={{ margin: '0 0 0.25rem' }}>Flow alert rules</h4>
      <p className="text-muted" style={{ fontSize: '0.85rem', margin: '0 0 0.5rem' }}>
        Every minute each rule adds up the flow records of its window; above the rate it raises an alert
        (shown under Monitoring &gt; Alerts and sent to the notification channels), at or below it the alert
        resolves.
      </p>
      {rules.error && !rules.data && <QueryError what="flow alert rules" query={rules} />}
      {rules.isPending ? (
        <Skeleton />
      ) : (rules.data ?? []).length === 0 ? (
        <p className="text-muted">No flow alert rules yet.</p>
      ) : (
        <table className="data-table table-sm">
          <thead>
            <tr>
              <th>Name</th>
              <th>Watches</th>
              <th>Exporter</th>
              <th style={{ textAlign: 'right' }}>Above</th>
              <th style={{ textAlign: 'right' }}>Last rate</th>
              <th>Severity</th>
              {isAdmin && <th aria-label="Actions" />}
            </tr>
          </thead>
          <tbody>
            {(rules.data ?? []).map((r) => (
              <tr key={r.id}>
                <td>{r.name}</td>
                <td>
                  {KIND_LABELS[r.kind]}: {ruleTarget(r)}
                  {r.direction !== 'any' ? ` (${r.direction})` : ''}
                </td>
                <td>
                  {r.host_id && r.hostname ? <DeviceLink hostId={r.host_id} name={r.hostname} /> : 'Any'}
                </td>
                <td style={{ textAlign: 'right' }}>
                  {r.threshold_mbps} Mbps / {r.window_minutes} min
                </td>
                <td style={{ textAlign: 'right' }}>{r.last_mbps == null ? '-' : `${r.last_mbps.toFixed(2)} Mbps`}</td>
                <td>{r.severity}</td>
                {isAdmin && (
                  <td style={{ textAlign: 'right' }}>
                    <DeleteButton onClick={() => setTarget(r)} disabled={remove.isPending} />
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {isAdmin && <RuleForm hours={hours} />}
      <ConfirmDialog
        isOpen={target !== null}
        title="Delete flow alert rule"
        message={<>Delete the rule {target?.name}? Its open alert closes.</>}
        confirmLabel="Delete rule"
        loading={remove.isPending}
        onCancel={() => setTarget(null)}
        onConfirm={() => target && remove.mutate(target.id, { onSettled: () => setTarget(null) })}
      />
    </div>
  );
}
