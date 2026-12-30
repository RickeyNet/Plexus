import { useId } from 'react';

import type { FailedElement, FailureImpact, ImpactPath } from '@/api/failure';
import { Badge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { CopyButton } from '@/components/CopyButton';
import { DataTable } from '@/components/DataTable';
import { QueryError } from '@/components/QueryError';

import {
  GROUPS,
  GROUP_ORDER,
  MAX_PICKS,
  SIMULATION_LINE,
  beforeText,
  dataAge,
  flowText,
  groupCounts,
  pathGroup,
  pickKey,
  samePicks,
  sortedPaths,
  type FailurePick,
} from './failureSim';

/** The part of the simulation's query this card reads. */
export interface FailureResult {
  data?: FailureImpact;
  error: unknown;
  isError: boolean;
  isFetching: boolean;
  /** When `data` arrived, in milliseconds: the "now" its age is told from. */
  dataUpdatedAt: number;
  refetch: () => unknown;
}

export interface FailureSimulationProps {
  /** What is picked now; it may differ from what the result on screen is for. */
  picks: FailurePick[];
  /** The failure set of the result on screen (the one the page's address names). */
  applied: FailurePick[];
  labelOf: (pick: FailurePick) => string;
  /** Why the last pick was refused, '' when it was not. */
  note: string;
  result: FailureResult;
  /** Phone width: the paths are cards, not a table. */
  narrow: boolean;
  /** The link that opens this result. */
  shareUrl: string;
  /** The saved path drawn alone on the map, or null for all of them. */
  selected: number | null;
  sites: { id: number; name: string }[];
  /** null when the account has no access to circuits. */
  circuits: { id: number; cid: string }[] | null;
  onToggle: (pick: FailurePick) => void;
  onSimulate: () => void;
  onSelect: (id: number | null) => void;
  onDownload: () => void;
  onClose: () => void;
}

function PathActions({ path, selected, onSelect }: { path: ImpactPath; selected: number | null; onSelect: (id: number | null) => void }) {
  if (!path.map || pathGroup(path) === 'ended') return null;
  const on = selected === path.id;
  return (
    <button
      type="button"
      className={`btn btn-xs ${on ? 'btn-primary' : 'btn-secondary'}`}
      aria-pressed={on}
      onClick={() => onSelect(on ? null : path.id)}
      title={on ? 'Draw every affected path again' : 'Draw only this path on the map'}
    >
      {on ? 'Show all paths' : 'Show on map'}
    </button>
  );
}

/** "Dist 01", or a site or circuit with what belongs to it: "Site East (site: Edge 01, Core 01 Gi0/0/0)". */
function failedText(element: FailedElement): string {
  return element.parts?.length ? `${element.label} (${element.kind}: ${element.parts.join(', ')})` : element.label;
}

function PathBadge({ path }: { path: ImpactPath }) {
  const group = GROUPS[pathGroup(path)];
  return <Badge tone={group.tone} size="sm">{group.label}</Badge>;
}

function Paths({ paths, narrow, selected, onSelect }: { paths: ImpactPath[]; narrow: boolean; selected: number | null; onSelect: (id: number | null) => void }) {
  if (narrow) {
    return (
      <ul className="stack-sm" style={{ listStyle: 'none', padding: 0, margin: 0 }} aria-label="Affected saved paths">
        {paths.map((path) => (
          <li key={path.id} className="card card-sm card-inset">
            <div className="toolbar" style={{ marginBottom: 0 }}>
              <PathBadge path={path} />
              <strong style={{ overflowWrap: 'anywhere' }}>{path.name}</strong>
            </div>
            <div className="text-muted" style={{ overflowWrap: 'anywhere' }}>{flowText(path)}</div>
            <div>
              {`${beforeText(path.before)} now, with the failure: `}<strong>{path.label}</strong>
            </div>
            <div style={{ overflowWrap: 'anywhere' }}>{path.summary}</div>
            <PathActions path={path} selected={selected} onSelect={onSelect} />
          </li>
        ))}
      </ul>
    );
  }
  return (
    <DataTable compact aria-label="Affected saved paths">
      <thead>
        <tr>
          <th>Result</th>
          <th>Saved path</th>
          <th>Now</th>
          <th>With the failure</th>
          <th>Why</th>
          <th><span className="sr-only">Map</span></th>
        </tr>
      </thead>
      <tbody>
        {paths.map((path) => (
          <tr key={path.id}>
            <td><PathBadge path={path} /></td>
            <td>
              <strong>{path.name}</strong>
              <div className="text-muted">{flowText(path)}</div>
            </td>
            <td>{beforeText(path.before)}</td>
            <td>{path.label}</td>
            <td>{path.summary}</td>
            <td><PathActions path={path} selected={selected} onSelect={onSelect} /></td>
          </tr>
        ))}
      </tbody>
    </DataTable>
  );
}

function Others({ report }: { report: FailureImpact }) {
  if (!report.services.length && !report.sites.length && !report.devices.length) return null;
  return (
    <div className="stack-sm">
      {report.services.length > 0 && (
        <div>
          <strong>Services ({report.services.length})</strong>
          <ul>
            {report.services.map((service) => (
              <li key={service.id}>
                {`${service.name}: ${service.before} now, ${service.after} with the failure. ${service.summary}`}
              </li>
            ))}
          </ul>
        </div>
      )}
      {report.sites.length > 0 && (
        <div>
          <strong>Sites ({report.sites.length})</strong>
          <ul>
            {report.sites.map((site) => (
              <li key={site.id}>
                {`${site.name}: ${site.before.state} now, ${site.after.state} with the failure (${site.after.devices_down} of ${site.devices} devices down)`}
              </li>
            ))}
          </ul>
        </div>
      )}
      {report.devices.length > 0 && (
        <div>
          <strong>Devices ({report.devices.length})</strong>
          <ul>
            {report.devices.map((device) => (
              <li key={String(device.node)}>
                {`${device.label}: ${device.after}. ${device.reason}`}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function Result({ report, props }: { report: FailureImpact; props: FailureSimulationProps }) {
  const { picks, applied, labelOf, result, narrow, shareUrl, selected, onSelect, onDownload } = props;
  const paths = sortedPaths(report.saved_paths.affected);
  const counts = groupCounts(paths);
  const saved = report.saved_paths;
  const total = saved.checked + saved.not_checked;
  return (
    <div className="stack-sm">
      <Callout tone="warning" title="This is a simulation" role="note">
        {`${SIMULATION_LINE} ${dataAge(report.oldest_capture, result.dataUpdatedAt)}`}
      </Callout>
      {!samePicks(picks, applied) && (
        <Callout tone="info" role="status">
          {`The picks have changed. The result below is still for ${applied.map(labelOf).join(', ')}. Choose Simulate failure to see the new picks.`}
        </Callout>
      )}
      <div>
        <strong>Failed together:</strong>
        {` ${report.failed.map(failedText).join(', ')}`}
      </div>
      <div className="toolbar" style={{ marginBottom: 0 }}>
        {GROUP_ORDER.filter((group) => group !== 'ended' || counts.ended > 0).map((group) => (
          <Badge key={group} tone={GROUPS[group].tone}>{`${GROUPS[group].label}: ${counts[group]}`}</Badge>
        ))}
        {saved.available && (
          <span className="text-muted">
            {`${total} saved path${total === 1 ? '' : 's'}, ${saved.not_affected} not affected${saved.not_checked > 0 ? `, ${saved.not_checked} not checked` : ''}`}
          </span>
        )}
        <span className="toolbar-spacer" />
        <a href={shareUrl}>Link to this result</a>
        <CopyButton text={shareUrl} label="Copy link" title="Copy a link that opens the map on this result" />
        <button type="button" className="btn btn-sm btn-secondary" onClick={onDownload} title="Save this result as a spreadsheet file (CSV)">
          Download
        </button>
      </div>
      {paths.length > 0 && (
        <div className="text-muted">
          On the map: what is failed is drawn in red with a thick border, a lost path in red and an undecided path in amber
          where they run now, a changed path in blue where it would run.
        </div>
      )}
      {paths.length > 0 ? (
        <Paths paths={paths} narrow={narrow} selected={selected} onSelect={onSelect} />
      ) : saved.available ? (
        <div className="text-muted">
          {total === 0
            ? 'There are no saved paths to check. Save a path in Path Mode to see what a failure does to it.'
            : 'No saved path is affected by this failure.'}
        </div>
      ) : null}
      <Others report={report} />
      {[...report.left_out, ...report.notes].map((text) => (
        <div key={text} className="text-muted">{text}</div>
      ))}
    </div>
  );
}

/**
 * The failure simulation of the map: what is picked to fail, the button that
 * runs it and the result (the saved paths that are lost, changed or
 * undecided, then services, sites and devices). It asks nothing itself: the
 * page holds the picks, the request and the map.
 */
export function FailureSimulation(props: FailureSimulationProps) {
  const { picks, labelOf, note, result, sites, circuits, onToggle, onSimulate, onClose } = props;
  const siteId = useId();
  const circuitId = useId();
  const full = picks.length >= MAX_PICKS;
  const picked = new Set(picks.map(pickKey));
  return (
    <section className="card card-sm topology-path-card stack-sm" aria-label="Failure simulation" style={{ borderLeft: '3px solid var(--warning)' }}>
      <div className="toolbar" style={{ marginBottom: 0 }}>
        <strong>Failure simulation</strong>
        <Badge tone="warning" size="sm">Simulation</Badge>
        <span className="text-muted">
          Click a device or a link on the map, or choose a site or a circuit. Up to {MAX_PICKS} fail together. Nothing is changed on the network.
        </span>
        <span className="toolbar-spacer" />
        <button type="button" className="btn btn-sm btn-secondary" onClick={onClose}>Close</button>
      </div>
      <div className="toolbar" style={{ marginBottom: 0 }}>
        {picks.map((pick) => (
          <span key={pickKey(pick)} className="badge badge-secondary">
            {`${pick.kind}: ${labelOf(pick)} `}
            <button type="button" className="btn btn-xs btn-ghost" aria-label={`Remove ${labelOf(pick)}`} onClick={() => onToggle(pick)}>
              ×
            </button>
          </span>
        ))}
        {sites.length > 0 && (
          <span>
            <label className="form-label" htmlFor={siteId}>Site</label>{' '}
            <select
              id={siteId}
              className="form-select form-input-sm"
              value=""
              disabled={full}
              onChange={(e) => e.target.value && onToggle({ kind: 'site', id: e.target.value })}
            >
              <option value="">Fail a site…</option>
              {sites.filter((site) => !picked.has(`site:${site.id}`)).map((site) => (
                <option key={site.id} value={site.id}>{site.name}</option>
              ))}
            </select>
          </span>
        )}
        {circuits && circuits.length > 0 && (
          <span>
            <label className="form-label" htmlFor={circuitId}>Circuit</label>{' '}
            <select
              id={circuitId}
              className="form-select form-input-sm"
              value=""
              disabled={full}
              onChange={(e) => e.target.value && onToggle({ kind: 'circuit', id: e.target.value })}
            >
              <option value="">Fail a circuit…</option>
              {circuits.filter((circuit) => !picked.has(`circuit:${circuit.id}`)).map((circuit) => (
                <option key={circuit.id} value={circuit.id}>{circuit.cid}</option>
              ))}
            </select>
          </span>
        )}
        <button type="button" className="btn btn-sm btn-primary" onClick={onSimulate} disabled={!picks.length || result.isFetching}>
          {result.isFetching ? 'Simulating…' : 'Simulate failure'}
        </button>
      </div>
      {note && <div role="status" className="text-muted">{note}</div>}
      {result.isError && !result.data ? (
        <QueryError what="the failure simulation" query={result} />
      ) : result.data ? (
        <Result report={result.data} props={props} />
      ) : result.isFetching ? (
        <div role="status" className="text-muted">Simulating the failure from collected data. This can take up to a minute.</div>
      ) : null}
    </section>
  );
}
