// The workflow editor's model: the steps and links as the editor holds them,
// the checks it can make without the server, and where each step is drawn.
// The server checks every save again (netcontrol/workflow_graph.py).
import type { RunFrom } from '@/api/jobs';
import type {
  WorkflowBinding,
  WorkflowFinding,
  WorkflowGraph,
  WorkflowLinkOn,
  WorkflowNeeds,
  WorkflowRun,
  WorkflowRunState,
  WorkflowRunStep,
  WorkflowStep,
  WorkflowStepChoice,
  WorkflowStepState,
} from '@/api/workflows';
import type { Tone } from '@/lib/severity';

export const MAX_STEPS = 50;
export const MAX_LINKS = 200;
export const MAX_STEP_NAME = 80;
export const MAX_NOTE = 500;
export const MAX_TIMEOUT_MINUTES = 10080;
export const DEFAULT_TIMEOUT_MINUTES = 1440;
export const MIN_RUN_MINUTES = 5;
export const MAX_RUN_MINUTES = 10080;
export const DEFAULT_RUN_MINUTES = 1440;

export const LINK_ONS: WorkflowLinkOn[] = ['success', 'failure', 'always'];
export const LINK_ON_LABELS: Record<WorkflowLinkOn, string> = {
  success: 'on success',
  failure: 'on failure',
  always: 'always',
};

/** What every step of a kind hands to later steps (`STEP_OUTPUTS` on the server). */
export const BUILT_IN_OUTPUTS: Record<StepDraft['kind'], string[]> = {
  job: ['status', 'job_id', 'hosts_ok', 'hosts_failed', 'hosts_skipped'],
  approval: ['status'],
};

const KEY_RE = /^[A-Za-z_][A-Za-z0-9_]{0,63}$/;

// ── The draft ──────────────────────────────────────────────────────────────

/** A binding as the editor holds it: a step is named by its editor id, not its key. */
export type DraftBinding = { from: 'input'; name: string } | { from: 'step'; step: string; output: string };

export interface StepDraft {
  /** Editor only: stays the same while the key is retyped. */
  id: string;
  key: string;
  /** The key follows the name until it is typed by hand. */
  autoKey: boolean;
  name: string;
  kind: 'job' | 'approval';
  needs: WorkflowNeeds;
  // Job steps.
  savedJobId: string;
  runFrom?: RunFrom;
  inputs: Record<string, DraftBinding>;
  partialOk: boolean;
  devices: { step: string; list: 'ok' | 'failed' } | null;
  // Approval steps.
  timeoutMinutes: string;
  accessGroupIds: number[];
  note: string;
}

export interface LinkDraft {
  from: string;
  to: string;
  on: WorkflowLinkOn;
}

export interface GraphDraft {
  steps: StepDraft[];
  links: LinkDraft[];
  /** The number the next new step's id is made from. */
  seq: number;
}

export const EMPTY_DRAFT: GraphDraft = { steps: [], links: [], seq: 1 };

function blankStep(id: string, kind: StepDraft['kind']): StepDraft {
  return {
    id,
    key: '',
    autoKey: true,
    name: '',
    kind,
    needs: 'any',
    savedJobId: '',
    inputs: {},
    partialOk: false,
    devices: null,
    timeoutMinutes: String(DEFAULT_TIMEOUT_MINUTES),
    accessGroupIds: [],
    note: '',
  };
}

/** The stored graph as the editor holds it. Links and values that name a step that is gone are left out. */
export function draftFromGraph(graph: Partial<WorkflowGraph> | null | undefined): GraphDraft {
  const stored = Array.isArray(graph?.steps) ? graph.steps : [];
  const idOf = new Map<string, string>();
  stored.forEach((s, i) => idOf.set(s.key, `s${i + 1}`));
  const steps = stored.map((s, i): StepDraft => {
    const step = { ...blankStep(`s${i + 1}`, s.kind === 'approval' ? 'approval' : 'job'), key: s.key, autoKey: false };
    step.name = s.name ?? s.key;
    step.needs = s.needs === 'all' ? 'all' : 'any';
    if (s.kind === 'approval') {
      step.timeoutMinutes = String(s.timeout_minutes ?? DEFAULT_TIMEOUT_MINUTES);
      step.accessGroupIds = [...(s.access_group_ids ?? [])];
      step.note = s.note ?? '';
      return step;
    }
    step.savedJobId = s.saved_job_id != null ? String(s.saved_job_id) : '';
    step.runFrom = s.run_from;
    step.partialOk = Boolean(s.partial_ok);
    for (const [name, b] of Object.entries(s.inputs ?? {})) {
      if (b.from === 'input') step.inputs[name] = { from: 'input', name: b.name };
      else if (idOf.has(b.step)) step.inputs[name] = { from: 'step', step: idOf.get(b.step)!, output: b.output };
    }
    if (s.devices && idOf.has(s.devices.step)) step.devices = { step: idOf.get(s.devices.step)!, list: s.devices.list };
    return step;
  });
  const links = (Array.isArray(graph?.links) ? graph.links : [])
    .filter((l) => idOf.has(l.from) && idOf.has(l.to))
    .map((l): LinkDraft => ({ from: idOf.get(l.from)!, to: idOf.get(l.to)!, on: l.on }));
  return { steps, links, seq: steps.length + 1 };
}

/** The graph a check or a save sends. */
export function graphFromDraft(draft: GraphDraft): WorkflowGraph {
  const keyOf = new Map(draft.steps.map((s) => [s.id, s.key.trim()]));
  const steps = draft.steps.map((s): WorkflowStep => {
    const base = { key: s.key.trim(), name: s.name.trim(), needs: s.needs };
    if (s.kind === 'approval') {
      const minutes = Number(s.timeoutMinutes);
      return {
        ...base,
        kind: 'approval',
        timeout_minutes: Number.isInteger(minutes) ? minutes : DEFAULT_TIMEOUT_MINUTES,
        access_group_ids: [...s.accessGroupIds].sort((a, b) => a - b),
        note: s.note,
      };
    }
    const inputs: Record<string, WorkflowBinding> = {};
    for (const [name, b] of Object.entries(s.inputs)) {
      if (b.from === 'input') inputs[name] = { from: 'input', name: b.name };
      else if (keyOf.has(b.step)) inputs[name] = { from: 'step', step: keyOf.get(b.step)!, output: b.output };
    }
    return {
      ...base,
      kind: 'job',
      saved_job_id: s.savedJobId ? Number(s.savedJobId) : null,
      ...(s.runFrom && { run_from: s.runFrom }),
      inputs,
      partial_ok: s.partialOk,
      ...(s.devices && keyOf.has(s.devices.step)
        ? { devices: { step: keyOf.get(s.devices.step)!, list: s.devices.list } }
        : {}),
    };
  });
  const links = draft.links
    .filter((l) => keyOf.has(l.from) && keyOf.has(l.to))
    .map((l) => ({ from: keyOf.get(l.from)!, to: keyOf.get(l.to)!, on: l.on }));
  return { format: 1, steps, links };
}

// ── Steps ──────────────────────────────────────────────────────────────────

/** A step key made from a name: "Pre-check" gives `pre_check`. */
export function keyFromName(name: string): string {
  const slug = name.trim().toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 60);
  if (!slug) return 'step';
  return /^[0-9]/.test(slug) ? `step_${slug}` : slug;
}

function uniqueKey(steps: StepDraft[], base: string, exceptId: string): string {
  const taken = new Set(steps.filter((s) => s.id !== exceptId).map((s) => s.key));
  if (!taken.has(base)) return base;
  let n = 2;
  while (taken.has(`${base}_${n}`)) n += 1;
  return `${base}_${n}`;
}

/** The draft with one more step, and that step's id. */
export function addStep(draft: GraphDraft, kind: StepDraft['kind']): { draft: GraphDraft; id: string } {
  const id = `s${draft.seq}`;
  const count = draft.steps.filter((s) => s.kind === kind).length + 1;
  const name = kind === 'approval' ? `Approval ${count}` : `Step ${count}`;
  const step = { ...blankStep(id, kind), name };
  step.key = uniqueKey(draft.steps, keyFromName(name), id);
  return { draft: { ...draft, steps: [...draft.steps, step], seq: draft.seq + 1 }, id };
}

/** The draft with a step changed. A new name also renames the key until the key was typed by hand. */
export function patchStep(draft: GraphDraft, id: string, changes: Partial<StepDraft>): GraphDraft {
  return {
    ...draft,
    steps: draft.steps.map((s) => {
      if (s.id !== id) return s;
      const next = { ...s, ...changes };
      if (changes.key !== undefined) next.autoKey = false;
      else if (changes.name !== undefined && s.autoKey) next.key = uniqueKey(draft.steps, keyFromName(changes.name), id);
      return next;
    }),
  };
}

/** The draft without a step, its links, and the values and device lists other steps took from it. */
export function removeStep(draft: GraphDraft, id: string): GraphDraft {
  return {
    ...draft,
    links: draft.links.filter((l) => l.from !== id && l.to !== id),
    steps: draft.steps
      .filter((s) => s.id !== id)
      .map((s) => ({
        ...s,
        devices: s.devices?.step === id ? null : s.devices,
        inputs: Object.fromEntries(Object.entries(s.inputs).filter(([, b]) => b.from !== 'step' || b.step !== id)),
      })),
  };
}

// ── Links ──────────────────────────────────────────────────────────────────

/** The ids of every step that can run after `id`, however many links away. */
export function stepsAfter(links: LinkDraft[], id: string): Set<string> {
  const seen = new Set<string>();
  const todo = [id];
  while (todo.length > 0) {
    const at = todo.pop()!;
    for (const l of links) {
      if (l.from === at && !seen.has(l.to)) {
        seen.add(l.to);
        todo.push(l.to);
      }
    }
  }
  return seen;
}

/** The steps that have ended before `id` can start, in the draft's order. */
export function stepsBefore(draft: GraphDraft, id: string): StepDraft[] {
  return draft.steps.filter((s) => s.id !== id && stepsAfter(draft.links, s.id).has(id));
}

function label(draft: GraphDraft, id: string): string {
  const step = draft.steps.find((s) => s.id === id);
  return step?.name.trim() || step?.key || 'the step';
}

/**
 * The draft with a link from `from` to `to`, or why it is refused. A link
 * that would let a run come back to a step it has passed is never added:
 * a step runs once. Two steps have at most one link, so a second one
 * between the same two changes the first.
 */
export function addLink(
  draft: GraphDraft,
  from: string,
  to: string,
  on: WorkflowLinkOn,
): { draft: GraphDraft } | { refused: string } {
  if (from === '' || to === '') return { refused: 'Choose the step that follows.' };
  if (from === to) return { refused: `'${label(draft, from)}' cannot follow itself. A step runs once.` };
  if (stepsAfter(draft.links, to).has(from)) {
    return {
      refused:
        `'${label(draft, to)}' cannot follow '${label(draft, from)}': '${label(draft, from)}' already runs after ` +
        `'${label(draft, to)}', so the steps would form a circle. A workflow cannot go back to an earlier step.`,
    };
  }
  const existing = draft.links.findIndex((l) => l.from === from && l.to === to);
  if (existing >= 0) {
    return { draft: { ...draft, links: draft.links.map((l, i) => (i === existing ? { ...l, on } : l)) } };
  }
  if (draft.links.length >= MAX_LINKS) return { refused: `A workflow can have at most ${MAX_LINKS} links.` };
  return { draft: { ...draft, links: [...draft.links, { from, to, on }] } };
}

/** The draft without the link from `from` to `to`, and without what `to` took from steps no longer before it. */
export function removeLink(draft: GraphDraft, from: string, to: string): GraphDraft {
  const links = draft.links.filter((l) => !(l.from === from && l.to === to));
  const next = { ...draft, links };
  return {
    ...next,
    steps: draft.steps.map((s) => {
      const before = new Set(stepsBefore(next, s.id).map((b) => b.id));
      const inputs = Object.fromEntries(
        Object.entries(s.inputs).filter(([, b]) => b.from !== 'step' || before.has(b.step)),
      );
      const devices = s.devices && before.has(s.devices.step) ? s.devices : null;
      const same = devices === s.devices && Object.keys(inputs).length === Object.keys(s.inputs).length;
      return same ? s : { ...s, inputs, devices };
    }),
  };
}

// ── Checks the editor makes itself ─────────────────────────────────────────

/** What is wrong with each step before the server is asked, by step id. */
export function localProblems(draft: GraphDraft): Record<string, string[]> {
  const out: Record<string, string[]> = {};
  const add = (id: string, message: string) => {
    (out[id] ??= []).push(message);
  };
  const keys = new Map<string, number>();
  for (const s of draft.steps) keys.set(s.key.trim(), (keys.get(s.key.trim()) ?? 0) + 1);
  for (const s of draft.steps) {
    const name = s.name.trim();
    if (!name || name.length > MAX_STEP_NAME) add(s.id, `Give the step a name of 1 to ${MAX_STEP_NAME} characters.`);
    if (!KEY_RE.test(s.key.trim())) {
      add(s.id, 'The key must be 1 to 64 letters, digits or underscores and not start with a digit.');
    } else if ((keys.get(s.key.trim()) ?? 0) > 1) {
      add(s.id, `The key '${s.key.trim()}' is used twice.`);
    }
    if (s.kind === 'job' && !s.savedJobId) add(s.id, 'Choose a saved job.');
    if (s.kind === 'approval') {
      const minutes = Number(s.timeoutMinutes);
      if (!/^\d+$/.test(s.timeoutMinutes.trim()) || minutes < 1 || minutes > MAX_TIMEOUT_MINUTES) {
        add(s.id, `The time limit must be 1 to ${MAX_TIMEOUT_MINUTES} minutes.`);
      }
      if (s.note.length > MAX_NOTE) add(s.id, `The note can have at most ${MAX_NOTE} characters.`);
    }
  }
  return out;
}

export interface StepFindings {
  /** Messages by step id. */
  steps: Record<string, string[]>;
  /** Messages about no one step, or about a step the draft no longer has. */
  general: string[];
}

export const NO_FINDINGS: StepFindings = { steps: {}, general: [] };

/** The server's findings, each at the step it names. */
export function findingsByStep(draft: GraphDraft, findings: WorkflowFinding[]): StepFindings {
  const idOf = new Map(draft.steps.map((s) => [s.key.trim(), s.id]));
  const out: StepFindings = { steps: {}, general: [] };
  for (const f of findings) {
    const id = f.step != null ? idOf.get(f.step) : undefined;
    if (id) (out.steps[id] ??= []).push(f.message);
    else out.general.push(f.message);
  }
  return out;
}

// ── The drawing ────────────────────────────────────────────────────────────

export const NODE_W = 176;
export const NODE_H = 64;
const GAP_X = 24;
const GAP_Y = 56;
const PAD = 12;

export interface DrawnStep {
  step: StepDraft;
  x: number;
  y: number;
}

export interface DrawnLink {
  link: LinkDraft;
  /** From the bottom of the source to the top of the target. */
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}

export interface Drawing {
  /** In reading order: top row first, each row left to right. */
  steps: DrawnStep[];
  links: DrawnLink[];
  width: number;
  height: number;
}

/**
 * Where each step is drawn: a step sits one row below the lowest step that
 * links to it, so every link points down the page. A stored graph has no
 * circle; a broken one still ends, because a row never exceeds the step count.
 */
export function drawGraph(draft: GraphDraft): Drawing {
  const row = new Map(draft.steps.map((s) => [s.id, 0]));
  for (let pass = 0; pass < draft.steps.length; pass += 1) {
    let moved = false;
    for (const l of draft.links) {
      const want = (row.get(l.from) ?? 0) + 1;
      if (row.has(l.to) && want > row.get(l.to)! && want < draft.steps.length) {
        row.set(l.to, want);
        moved = true;
      }
    }
    if (!moved) break;
  }
  const rows: StepDraft[][] = [];
  for (const s of draft.steps) (rows[row.get(s.id)!] ??= []).push(s);
  const widest = Math.max(1, ...Array.from(rows, (r) => r?.length ?? 0));
  const width = PAD * 2 + widest * NODE_W + (widest - 1) * GAP_X;
  const at = new Map<string, DrawnStep>();
  const steps: DrawnStep[] = [];
  rows.forEach((members, r) => {
    const span = members.length * NODE_W + (members.length - 1) * GAP_X;
    members.forEach((step, i) => {
      const drawn = { step, x: (width - span) / 2 + i * (NODE_W + GAP_X), y: PAD + r * (NODE_H + GAP_Y) };
      at.set(step.id, drawn);
      steps.push(drawn);
    });
  });
  const links = draft.links.flatMap((link): DrawnLink[] => {
    const a = at.get(link.from);
    const b = at.get(link.to);
    if (!a || !b) return [];
    return [{ link, x1: a.x + NODE_W / 2, y1: a.y + NODE_H, x2: b.x + NODE_W / 2, y2: b.y }];
  });
  const height = PAD * 2 + Math.max(1, rows.length) * NODE_H + Math.max(0, rows.length - 1) * GAP_Y;
  return { steps, links, width, height };
}

/** What follows a step, as words: "on success: Change". */
export function followers(draft: GraphDraft, id: string): string[] {
  return draft.links.filter((l) => l.from === id).map((l) => `${LINK_ON_LABELS[l.on]}: ${label(draft, l.to)}`);
}

// ── Runs ───────────────────────────────────────────────────────────────────

export const WORKFLOW_PATH = '/job-workflows';

/** The page of one run. */
/** What follows the starter's name for a run that was not started by hand. */
export const STARTED_VIA: Record<string, string> = { schedule: ', through a schedule', chat: ', through a chat command' };

export function workflowRunPath(id: number): string {
  return `${WORKFLOW_PATH}/runs/${id}`;
}

/** The run a path names (`/job-workflows/runs/12`), else null. */
export function workflowRunIdFromPath(pathname: string): number | null {
  const match = /^\/job-workflows\/runs\/(\d+)\/?$/i.exec(pathname);
  return match ? Number(match[1]) : null;
}

export const RUN_STATE_BADGES: Record<WorkflowRunState, { label: string; tone: Tone }> = {
  running: { label: 'Running', tone: 'info' },
  held: { label: 'Held', tone: 'warning' },
  cancelling: { label: 'Cancelling', tone: 'warning' },
  success: { label: 'Succeeded', tone: 'success' },
  failed: { label: 'Failed', tone: 'danger' },
  cancelled: { label: 'Cancelled', tone: 'neutral' },
};

/** A step's state in a person's words: it waits, runs, passed, failed or was skipped. */
export const STEP_STATE_BADGES: Record<WorkflowStepState, { label: string; tone: Tone }> = {
  waiting: { label: 'Waiting', tone: 'neutral' },
  awaiting_approval: { label: 'Waiting for approval', tone: 'warning' },
  queued: { label: 'Running', tone: 'info' },
  blocked: { label: 'Held', tone: 'warning' },
  interrupted: { label: 'Held', tone: 'warning' },
  success: { label: 'Passed', tone: 'success' },
  failed: { label: 'Failed', tone: 'danger' },
  skipped: { label: 'Skipped', tone: 'neutral' },
  cancelled: { label: 'Cancelled', tone: 'neutral' },
};

export const STEP_CHOICE_LABELS: Record<WorkflowStepChoice, string> = {
  retry: 'Try Again',
  failed: 'Continue as Failed',
  succeeded: 'Continue as Succeeded',
};

/** Why a run ended the way it did, when it did not just reach its last step. */
export function runReasonText(run: Pick<WorkflowRun, 'reason' | 'cancelled_by'>): string {
  const who = run.cancelled_by ? ` by ${run.cancelled_by}` : '';
  switch (run.reason) {
    case 'time_limit':
      return 'Its time limit passed. Steps that had not started were cancelled.';
    case 'cancelled':
      return `Cancelled${who}. Steps that had not started never do.`;
    case 'job_cancelled':
      return `One of its jobs was cancelled or denied${who}, which cancels the whole run.`;
    default:
      return '';
  }
}

/** Why a step is in its state, beyond the state itself; empty when there is nothing to add. */
export function stepReasonText(step: Pick<WorkflowRunStep, 'state' | 'reason' | 'reason_text' | 'decided_by'>): string {
  if (step.reason_text) return step.reason_text;
  switch (step.reason) {
    case 'partial':
      return step.state === 'success'
        ? 'The job reached only some devices, which this step allows.'
        : 'The job reached only some devices.';
    case 'timed_out':
      return 'Nobody answered before its time limit.';
    case 'resolved':
      return `${step.decided_by || 'Someone'} chose to go on with this step as ${step.state === 'success' ? 'succeeded' : 'failed'}.`;
    case 'time_limit':
      return "The run's time limit passed before this step started.";
    case 'cancelled':
    case 'job_cancelled':
      return 'The run was cancelled before this step started.';
    case 'job_denied':
      return 'Its job was denied.';
    default:
      return '';
  }
}

// What a job step always hands on; shown as the step's state and counts, not as values.
const BUILT_IN_OUTPUT_NAMES = new Set(['status', 'job_id', 'hosts_ok', 'hosts_failed', 'hosts_skipped', 'devices_ok', 'devices_failed']);

/** The values a step's task handed to later steps, as text, by name. */
export function stepValues(outputs: Record<string, unknown> | null | undefined): [string, string][] {
  return Object.entries(outputs ?? {})
    .filter(([name, value]) => !BUILT_IN_OUTPUT_NAMES.has(name) && ['string', 'number', 'boolean'].includes(typeof value))
    .map(([name, value]): [string, string] => [name, typeof value === 'boolean' ? (value ? 'yes' : 'no') : String(value)])
    .sort(([a], [b]) => a.localeCompare(b));
}
