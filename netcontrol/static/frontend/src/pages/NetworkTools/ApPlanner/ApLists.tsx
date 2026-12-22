import type { ReactNode } from 'react';

import type { ApBand, ApPlacement } from '@/api/apPlanner';
import { Badge } from '@/components/Badge';
import { EmptyState } from '@/components/EmptyState';
import { clickableProps } from '@/lib/clickable';
import { countLabel } from '@/lib/formatCount';
import { statusColor } from '@/pages/FloorPlan/statusColor';

import { splitPending } from './pending';
import { AP_DRAG_TYPE } from './plannerState';
import { COVERAGE_BANDS, type ChannelConflict, coverageCssColor, coverageModelNote, NO_PLANNED_CHANNELS } from './planning';
import { apStatusText, BAND_LABELS, positionSourceLabel, radioFor, radioSummary } from './radios';

function StatusDot({ status }: { status: string }) {
  return <span className="ap-status-dot" style={{ background: statusColor(status) }} aria-hidden="true" />;
}

/** The "New" mark of an AP that appeared in a later Meraki import and waits for its place to be checked. */
function NewBadge() {
  return (
    <Badge tone="warning" size="sm" title="New from Meraki: check its location">
      New
    </Badge>
  );
}

/** The mark of an AP whose name differs from the one in Meraki, until the user picks one. */
function NameDiffersBadge({ vendorName }: { vendorName: string }) {
  return (
    <Badge tone="warning" size="sm" title={`Meraki name: ${vendorName}`}>
      Name differs
    </Badge>
  );
}

/**
 * The floor's APs, when none is selected: name, status, the band's planned
 * radio, position. The APs that need a location come first, in their own group.
 */
export function ApList({
  aps,
  band,
  onSelect,
  empty,
}: {
  aps: readonly ApPlacement[];
  band: ApBand;
  onSelect: (apId: number) => void;
  /** Shown instead of the table when the floor has no APs. */
  empty: ReactNode;
}) {
  const { pending, rest } = splitPending(aps);
  return (
    <section className="stack-sm" aria-label="APs on this floor">
      <h3 className="ap-side-title">APs on this floor ({aps.length})</h3>
      {aps.length === 0 ? (
        empty
      ) : pending.length === 0 ? (
        <ApTable aps={rest} band={band} onSelect={onSelect} />
      ) : (
        <>
          <h4 className="ap-side-subtitle">Needs a location ({pending.length})</h4>
          <ApTable aps={pending} band={band} onSelect={onSelect} />
          {rest.length > 0 && (
            <>
              <h4 className="ap-side-subtitle">Other APs ({rest.length})</h4>
              <ApTable aps={rest} band={band} onSelect={onSelect} />
            </>
          )}
        </>
      )}
    </section>
  );
}

function ApTable({
  aps,
  band,
  onSelect,
}: {
  aps: readonly ApPlacement[];
  band: ApBand;
  onSelect: (apId: number) => void;
}) {
  return (
    <div className="table-scroll">
      <table className="data-table table-sm">
        <thead>
          <tr>
            <th scope="col">Name</th>
            <th scope="col">{BAND_LABELS[band]}</th>
            <th scope="col">Position</th>
          </tr>
        </thead>
        <tbody>
          {aps.map((ap) => (
            <tr key={ap.id} className="row-clickable" {...clickableProps(() => onSelect(ap.id), { role: null })}>
              <td>
                <StatusDot status={ap.status} /> {ap.name}
                <span className="sr-only">, {apStatusText(ap.status)}</span>
                {ap.needs_review && (
                  <>
                    {' '}
                    <NewBadge />
                  </>
                )}
                {ap.name_state === 'differs' && (
                  <>
                    {' '}
                    <NameDiffersBadge vendorName={ap.vendor_name} />
                  </>
                )}
              </td>
              <td>{radioSummary(radioFor(ap.radios, band))}</td>
              <td className="text-muted">{positionSourceLabel(ap)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** The channel conflicts of the band; a click on an AP name selects it. */
export function ConflictList({
  conflicts,
  band,
  hasScale,
  onSelect,
}: {
  conflicts: readonly ChannelConflict[];
  band: ApBand;
  hasScale: boolean;
  onSelect: (apId: number) => void;
}) {
  const channelOf = (ap: ApPlacement) => radioFor(ap.radios, band)?.channel ?? '-';
  return (
    <section className="stack-sm" aria-label="Channel conflicts">
      <h3 className="ap-side-title">
        {BAND_LABELS[band]} conflicts ({conflicts.length})
      </h3>
      <p className="form-help">
        {hasScale
          ? 'APs whose channels overlap and that hear each other above -82 dBm by the model.'
          : 'No scale set: only APs on the same channel are flagged. Set the scale to check overlap and signal.'}
      </p>
      {conflicts.length === 0 ? (
        <EmptyState compact message="No conflicts" />
      ) : (
        <ul className="ap-conflict-list">
          {conflicts.map((c) => (
            <li key={`${c.a.id}-${c.b.id}`}>
              <button type="button" className="btn-link" onClick={() => onSelect(c.a.id)}>
                {c.a.name}
              </button>
              <span className="text-muted"> ch {channelOf(c.a)} ↔ ch {channelOf(c.b)} </span>
              <button type="button" className="btn-link" onClick={() => onSelect(c.b.id)}>
                {c.b.name}
              </button>
              {c.aAtB != null && c.bAtA != null && (
                <span className="text-muted">
                  {' '}
                  ({Math.round(c.aAtB)} / {Math.round(c.bAtA)} dBm)
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** The floor's APs without a position: drag one onto the plan, or click it to open it. */
export function UnplacedTray({
  aps,
  canPlace,
  onSelect,
}: {
  aps: readonly ApPlacement[];
  /** The user may write and the floor has an image to drop on. */
  canPlace: boolean;
  onSelect: (apId: number) => void;
}) {
  if (aps.length === 0) return null;
  return (
    <section className="ap-tray" aria-label="APs not placed">
      <div className="ap-tray-title">
        Not placed: {countLabel(aps.length, 'AP', 'APs')}
        {canPlace && <span className="text-muted"> · drag one onto the plan, or open it and choose Place on plan</span>}
      </div>
      <div className="ap-tray-chips">
        {aps.map((ap) => (
          <button
            key={ap.id}
            type="button"
            className="ap-tray-chip"
            draggable={canPlace}
            title={`${ap.name} (${ap.serial || 'planned'})`}
            onDragStart={(e) => {
              e.dataTransfer.setData(AP_DRAG_TYPE, String(ap.id));
              e.dataTransfer.effectAllowed = 'move';
            }}
            onClick={() => onSelect(ap.id)}
          >
            <StatusDot status={ap.status} />
            {ap.name}
            {ap.needs_review && <NewBadge />}
          </button>
        ))}
      </div>
    </section>
  );
}

/** Legend of the coverage view, with the model's terms. */
export function CoverageLegend({ environment, n }: { environment: string; n: number }) {
  return (
    <div className="ap-legend" aria-label="Coverage legend">
      {COVERAGE_BANDS.map((b) => (
        <span key={b.min} className="ap-legend-item">
          <span className="ap-legend-swatch" style={{ background: coverageCssColor(b.tokens) }} aria-hidden="true" />
          {b.label}
        </span>
      ))}
      <span className="form-help ap-legend-note">{coverageModelNote(environment, n)}</span>
    </div>
  );
}

/** Legend of the channel view: the color of each planned channel. */
export function ChannelLegend({ colors }: { colors: ReadonlyMap<number, string> }) {
  if (colors.size === 0) {
    return <div className="ap-legend form-help">{NO_PLANNED_CHANNELS}</div>;
  }
  return (
    <div className="ap-legend" aria-label="Channel legend">
      {[...colors].map(([channel, color]) => (
        <span key={channel} className="ap-legend-item">
          <span className="ap-legend-swatch" style={{ background: color }} aria-hidden="true" />
          ch {channel}
        </span>
      ))}
    </div>
  );
}
