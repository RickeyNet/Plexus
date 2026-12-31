import type { KeyboardEvent } from 'react';

import type { WorkflowLinkOn } from '@/api/workflows';

import { drawGraph, followers, LINK_ON_LABELS, NODE_H, NODE_W, type GraphDraft } from './workflows';

// A link's kind is told by its label and its line (solid, dashed, dotted),
// not by its colour alone.
const LINK_COLOUR: Record<WorkflowLinkOn, string> = {
  success: 'var(--success)',
  failure: 'var(--danger)',
  always: 'var(--text-muted)',
};
const LINK_DASH: Record<WorkflowLinkOn, string | undefined> = { success: undefined, failure: '6 4', always: '2 4' };

/**
 * The workflow as a drawing: every step is a button, every link a line that
 * points down the page with its kind written on it. Tab or the arrow keys
 * move between the steps in reading order; Enter or Space picks one. Wider
 * than the screen, it scrolls sideways; the list under it says the same in
 * words.
 */
export function WorkflowCanvas({
  draft,
  selectedId,
  pickingFor,
  subtitles,
  problems,
  warnings,
  onPick,
}: {
  draft: GraphDraft;
  selectedId: string | null;
  /** The step a link is being drawn from: the next step picked ends it. */
  pickingFor: string | null;
  /** A second line per step id, such as its saved job. */
  subtitles: Record<string, string>;
  /** How many problems each step has, by id. */
  problems: Record<string, number>;
  warnings: Record<string, number>;
  onPick: (id: string) => void;
}) {
  const drawing = drawGraph(draft);

  function moveFocus(e: KeyboardEvent<HTMLDivElement>) {
    const by = e.key === 'ArrowDown' || e.key === 'ArrowRight' ? 1 : e.key === 'ArrowUp' || e.key === 'ArrowLeft' ? -1 : 0;
    if (!by) return;
    const nodes = Array.from(e.currentTarget.querySelectorAll<HTMLButtonElement>('button[data-step]'));
    const at = nodes.indexOf(document.activeElement as HTMLButtonElement);
    if (at < 0) return;
    e.preventDefault();
    nodes[Math.min(nodes.length - 1, Math.max(0, at + by))]?.focus();
  }

  return (
    <div>
      <div
        role="group"
        aria-label="Workflow drawing"
        onKeyDown={moveFocus}
        style={{ overflow: 'auto', maxWidth: '100%', border: '1px solid var(--border)', borderRadius: 6, background: 'var(--bg-secondary)' }}
      >
        <div style={{ position: 'relative', width: drawing.width, height: drawing.height, margin: '0 auto' }}>
          <svg
            width={drawing.width}
            height={drawing.height}
            aria-hidden="true"
            style={{ position: 'absolute', inset: 0, pointerEvents: 'none' }}
          >
            {drawing.links.map(({ link, x1, y1, x2, y2 }) => {
              const mid = (y1 + y2) / 2;
              const colour = LINK_COLOUR[link.on];
              return (
                <g key={`${link.from}>${link.to}`}>
                  <path
                    d={`M ${x1} ${y1} C ${x1} ${mid}, ${x2} ${mid}, ${x2} ${y2 - 6}`}
                    fill="none"
                    stroke={colour}
                    strokeWidth={2}
                    strokeDasharray={LINK_DASH[link.on]}
                  />
                  <polygon points={`${x2 - 5},${y2 - 8} ${x2 + 5},${y2 - 8} ${x2},${y2}`} fill={colour} />
                  <text x={(x1 + x2) / 2 + 6} y={mid + 4} fontSize={11} fill={colour}>{LINK_ON_LABELS[link.on]}</text>
                </g>
              );
            })}
          </svg>
          {drawing.steps.map(({ step, x, y }) => {
            const selected = step.id === selectedId;
            const bad = problems[step.id] ?? 0;
            const warned = warnings[step.id] ?? 0;
            const name = step.name.trim() || step.key || 'Unnamed step';
            const source = pickingFor === step.id;
            return (
              <button
                key={step.id}
                type="button"
                data-step={step.id}
                aria-pressed={selected}
                aria-label={
                  `${step.kind === 'approval' ? 'Approval' : 'Job'} step ${name}` +
                  (bad ? `, ${bad} problem${bad === 1 ? '' : 's'}` : '') +
                  (warned ? `, ${warned} warning${warned === 1 ? '' : 's'}` : '')
                }
                onClick={() => onPick(step.id)}
                style={{
                  position: 'absolute',
                  left: x,
                  top: y,
                  width: NODE_W,
                  height: NODE_H,
                  padding: '0.35rem 0.5rem',
                  textAlign: 'left',
                  cursor: 'pointer',
                  color: 'inherit',
                  font: 'inherit',
                  background: selected ? 'var(--primary-soft-strong)' : 'var(--card-bg)',
                  border: `2px ${step.kind === 'approval' ? 'dashed' : 'solid'} ${bad ? 'var(--danger)' : selected || source ? 'var(--primary)' : 'var(--border-light)'}`,
                  borderRadius: 6,
                  overflow: 'hidden',
                }}
              >
                <span style={{ display: 'block', fontWeight: 600, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                  {name}
                </span>
                <span className="text-muted" style={{ display: 'block', fontSize: '0.8rem', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                  {bad ? (
                    <span style={{ color: 'var(--danger)' }}>{bad} problem{bad === 1 ? '' : 's'}</span>
                  ) : warned ? (
                    <span style={{ color: 'var(--warning)' }}>{warned} warning{warned === 1 ? '' : 's'}</span>
                  ) : (
                    subtitles[step.id] || (step.kind === 'approval' ? 'Waits for approval' : 'No saved job')
                  )}
                </span>
              </button>
            );
          })}
          {drawing.steps.length === 0 && (
            <div className="text-muted" style={{ padding: '1.25rem 0.75rem', textAlign: 'center' }}>No steps yet.</div>
          )}
        </div>
      </div>

      {drawing.steps.length > 0 && (
        <>
          <h4 style={{ margin: '0.75rem 0 0.25rem' }}>Steps in order</h4>
          <ol style={{ margin: 0, paddingLeft: '1.25rem', overflowWrap: 'anywhere' }}>
            {drawing.steps.map(({ step }) => {
              const next = followers(draft, step.id);
              return (
                <li key={step.id}>
                  <strong>{step.name.trim() || step.key || 'Unnamed step'}</strong>
                  {' '}({step.kind === 'approval' ? 'approval' : subtitles[step.id] || 'no saved job'})
                  {next.length > 0 ? <>. Then {next.join('; ')}.</> : <>. Nothing follows.</>}
                </li>
              );
            })}
          </ol>
        </>
      )}
    </div>
  );
}
