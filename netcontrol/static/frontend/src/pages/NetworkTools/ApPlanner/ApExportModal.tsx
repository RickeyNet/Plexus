import { useQueryClient } from '@tanstack/react-query';
import { useId, useRef, useState } from 'react';

import type { ApBand } from '@/api/apPlanner';
import type { GeoFloor } from '@/api/floorPlan';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ProgressBar } from '@/components/ProgressBar';
import { SegmentedControl } from '@/components/SegmentedControl';
import { downloadBlob } from '@/lib/csv';
import { countLabel } from '@/lib/formatCount';

import {
  browserExportDeps,
  defaultScope,
  type ExportFile,
  type ExportFormat,
  exportMaps,
  type ExportProgress,
  type ExportRun,
  type ExportScope,
  FORMAT_OPTIONS,
  formatHelp,
  scopeChoices,
  type SkippedFloor,
} from './exportRunner';
import { BAND_OPTIONS, type PlannerView, VIEW_OPTIONS } from './plannerState';
import { ENVIRONMENTS, type EnvironmentKey } from './planning';

interface Props {
  /** The site and floor on screen. */
  site: { id: number; name: string };
  floor: GeoFloor;
  /** The site's floors (which of them have an image). */
  siteFloors: readonly GeoFloor[];
  /** Sites the user can see. */
  siteCount: number;
  /** The page's band, view and environment: the defaults. */
  band: ApBand;
  view: PlannerView;
  environment: EnvironmentKey;
  onClose: () => void;
}

type Phase =
  | { kind: 'form' }
  | { kind: 'running'; progress: ExportProgress; stopping: boolean }
  | { kind: 'done'; run: ExportRun; file: ExportFile | null }
  | { kind: 'failed'; message: string };

/**
 * Export map: saves the AP map of this floor, every floor of the site or
 * every site as PNG (a zip for more than one floor) or PDF, in the band and
 * view chosen (the page's by default). Floors are drawn one at a time with
 * a progress bar; Cancel stops after the floor being drawn and saves
 * nothing. Then it says what was saved and which floors were skipped, and
 * why. It only reads, so a read-only user may use it.
 */
export function ApExportModal({ site, floor, siteFloors, siteCount, band: pageBand, view: pageView, environment: pageEnvironment, onClose }: Props) {
  const id = useId();
  const qc = useQueryClient();
  const choices = scopeChoices({ floor, siteName: site.name, siteFloors, siteCount });
  const [chosenScope, setChosenScope] = useState<ExportScope | null>(null);
  // The first scope with something to export, until the user picks one.
  const scope = chosenScope ?? defaultScope(choices);
  const [format, setFormat] = useState<ExportFormat>('png');
  const [band, setBand] = useState<ApBand>(pageBand);
  const [view, setView] = useState<PlannerView>(pageView);
  const [environment, setEnvironment] = useState<EnvironmentKey>(pageEnvironment);
  const [phase, setPhase] = useState<Phase>({ kind: 'form' });
  const abortRef = useRef<AbortController | null>(null);

  const start = async () => {
    if (!scope) return;
    const controller = new AbortController();
    abortRef.current = controller;
    setPhase({ kind: 'running', progress: { done: 0, total: 0, current: null }, stopping: false });
    try {
      const { run, file } = await exportMaps(
        { scope, format, band, view, environment, site, floor },
        browserExportDeps(qc),
        {
          signal: controller.signal,
          onProgress: (progress) => setPhase((p) => (p.kind === 'running' ? { ...p, progress } : p)),
        },
      );
      if (file) downloadBlob(file.name, file.blob);
      setPhase({ kind: 'done', run, file });
    } catch (e) {
      setPhase({ kind: 'failed', message: e instanceof Error ? e.message : String(e) });
    } finally {
      abortRef.current = null;
    }
  };

  const stop = () => {
    abortRef.current?.abort();
    setPhase((p) => (p.kind === 'running' ? { ...p, stopping: true } : p));
  };

  // Closing while it runs cancels it: nothing is saved.
  const close = () => {
    abortRef.current?.abort();
    onClose();
  };

  let body;
  let footer;
  if (phase.kind === 'running') {
    const { done, total, current } = phase.progress;
    body = (
      <div className="stack-sm">
        <div>
          {total > 0 && current ? `Drawing ${current}` : (current ?? 'Starting…')}
          {total > 0 && (
            <span className="text-muted">
              {' '}
              · {Math.min(done + 1, total)} of {total}
            </span>
          )}
        </div>
        <ProgressBar value={total > 0 ? (done / total) * 100 : null} label="Export progress" />
        <p className="form-help">
          {phase.stopping
            ? 'Stopping after this floor. Nothing will be saved.'
            : 'Floors are drawn one at a time. Cancel stops after the floor being drawn and saves nothing.'}
        </p>
      </div>
    );
    footer = (
      <BusyButton className="btn btn-secondary" busy={phase.stopping} busyLabel="Stopping…" onClick={stop}>
        Cancel
      </BusyButton>
    );
  } else if (phase.kind === 'done' || phase.kind === 'failed') {
    body =
      phase.kind === 'failed' ? (
        <Callout tone="danger" title="The export failed">
          {phase.message}
        </Callout>
      ) : (
        <ExportSummary run={phase.run} file={phase.file} />
      );
    footer = (
      <button type="button" className="btn btn-primary" onClick={onClose}>
        Done
      </button>
    );
  } else {
    body = (
      <div className="stack">
        <fieldset className="fieldset-plain stack-sm">
          <legend className="form-label">Floors</legend>
          {choices.map((c) => (
            <div key={c.key}>
              <label className="form-check">
                <input
                  type="radio"
                  name={`${id}-scope`}
                  value={c.key}
                  checked={scope === c.key}
                  disabled={!!c.disabledReason}
                  aria-describedby={c.disabledReason ? `${id}-${c.key}-reason` : undefined}
                  onChange={() => setChosenScope(c.key)}
                />
                {c.label}
              </label>
              {c.disabledReason && (
                <div id={`${id}-${c.key}-reason`} className="form-help ap-export-reason">
                  {c.disabledReason}
                </div>
              )}
            </div>
          ))}
        </fieldset>
        <div className="form-group">
          <div className="form-label">Format</div>
          <SegmentedControl options={FORMAT_OPTIONS} value={format} onChange={setFormat} aria-label="Format" />
          <div className="form-help">{formatHelp(scope, format)}</div>
        </div>
        <div className="form-group">
          <div className="form-label">Band</div>
          <SegmentedControl options={BAND_OPTIONS} value={band} onChange={setBand} aria-label="Band" />
        </div>
        <div className="form-group">
          <div className="form-label">View</div>
          <SegmentedControl options={VIEW_OPTIONS} value={view} onChange={setView} aria-label="View" />
          {view === 'coverage' && (
            <div className="form-help">A floor without a scale is drawn as pins, with a note that coverage needs the scale.</div>
          )}
        </div>
        {view !== 'pins' && (
          <div className="form-group">
            <label className="form-label" htmlFor={`${id}-env`}>
              Environment
            </label>
            <select
              id={`${id}-env`}
              className="form-select"
              value={environment}
              onChange={(e) => setEnvironment(e.target.value as EnvironmentKey)}
            >
              {(Object.keys(ENVIRONMENTS) as EnvironmentKey[]).map((k) => (
                <option key={k} value={k}>
                  {ENVIRONMENTS[k].label}
                </option>
              ))}
            </select>
          </div>
        )}
        {scope === null && (
          <Callout tone="info" title="Nothing to export">
            No floor here has a floor plan image. Upload one to a floor first.
          </Callout>
        )}
      </div>
    );
    footer = (
      <ModalActions onClose={close} primaryLabel="Export" onPrimary={() => void start()} primaryDisabled={scope === null} />
    );
  }

  return (
    <Modal isOpen onClose={close} title="Export map" footer={footer}>
      {body}
    </Modal>
  );
}

function ExportSummary({ run, file }: { run: ExportRun; file: ExportFile | null }) {
  const finished = run.pages.length + run.skipped.length;
  let outcome;
  if (run.cancelled) {
    outcome = (
      <Callout tone="info" title="Cancelled">
        Stopped after {countLabel(finished, 'floor', 'floors')}
        {run.total > 0 ? ` of ${run.total}` : ''}. Nothing was saved.
      </Callout>
    );
  } else if (file) {
    outcome = (
      <Callout tone="success" title="Saved">
        {file.name}: {countLabel(run.pages.length, 'floor', 'floors')}
        {run.skipped.length > 0 ? `, ${run.skipped.length} skipped` : ''}.
      </Callout>
    );
  } else {
    outcome = (
      <Callout tone="warning" title="Nothing was saved">
        No floor could be drawn.{run.skipped.length > 0 ? ' The reasons are below.' : ''}
      </Callout>
    );
  }
  return (
    <div className="stack-sm">
      {outcome}
      {run.skipped.length > 0 && <SkippedList skipped={run.skipped} />}
    </div>
  );
}

function SkippedList({ skipped }: { skipped: readonly SkippedFloor[] }) {
  return (
    <div>
      <h4 className="ap-side-subtitle">Skipped ({skipped.length})</h4>
      <ul className="ap-summary-list" aria-label="Skipped floors">
        {skipped.map((s, i) => (
          <li key={`${i}-${s.siteName}-${s.floorName}`}>
            {s.siteName ? `${s.siteName} · ${s.floorName}` : s.floorName}: <span className="text-muted">{s.reason}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
