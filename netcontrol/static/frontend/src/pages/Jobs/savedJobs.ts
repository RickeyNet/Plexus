/** Saved jobs: the values the form and the launch dialog hold, and how they are sent. */
import { useState } from 'react';

import type { InventoryGroupFull } from '@/api/inventory';
import type { JobInputField } from '@/api/jobs';
import type { SavedJob, SavedJobPrompt, SavedJobTargets, SavedJobVisibility } from '@/api/savedJobs';

import { buildInputsPayload, seedInputValues, type InputValues } from './jobInputs';

export const SAVED_JOB_NAME_MAX = 80;
export const SAVED_JOB_DESCRIPTION_MAX = 500;

export const VISIBILITY_LABELS: Record<SavedJobVisibility, string> = {
  private: 'Private',
  groups: 'Access groups',
  everyone: 'Everyone',
};

/** Only an edit starts with a share. Keep the ticks while switching visibility
 * in the dialog, but clear the stored groups when saving another choice. */
export function useSavedJobSharing(source: SavedJob | null, clearError: () => void) {
  const [visibility, setVisibility] = useState<SavedJobVisibility>(source?.visibility ?? 'private');
  const [accessGroupIds, setAccessGroupIds] = useState(() => new Set(source?.access_group_ids ?? []));
  return {
    field: {
      visibility,
      accessGroupIds,
      onVisibility: (next: SavedJobVisibility) => { setVisibility(next); clearError(); },
      onAccessGroupIds: (next: Set<number>) => { setAccessGroupIds(next); clearError(); },
    },
    error: visibility === 'groups' && !accessGroupIds.size ? 'Tick at least one access group or choose Nobody' : null,
    payload: { visibility, access_group_ids: visibility === 'groups' ? Array.from(accessGroupIds) : [] },
  };
}

// ── Targets ────────────────────────────────────────────────────────────────

/** The one kind of inventory target a saved job has; ad-hoc addresses may be added to any. */
export type TargetMode = 'hosts' | 'group' | 'dynamic';

export interface TargetsState {
  mode: TargetMode;
  hostIds: Set<number>;
  /** '' is none chosen. */
  groupId: string;
  dynamicGroupId: string;
  /** One address per line, or comma-separated. */
  adHocIps: string;
}

export function targetsStateOf(stored?: SavedJobTargets | null): TargetsState {
  const hostIds = new Set((stored?.host_ids ?? []).map(Number).filter((n) => Number.isFinite(n)));
  return {
    mode: stored?.dynamic_group_id != null ? 'dynamic' : stored?.inventory_group_id != null ? 'group' : 'hosts',
    hostIds,
    groupId: stored?.inventory_group_id != null ? String(stored.inventory_group_id) : '',
    dynamicGroupId: stored?.dynamic_group_id != null ? String(stored.dynamic_group_id) : '',
    adHocIps: (stored?.ad_hoc_ips ?? []).join('\n'),
  };
}

export function parseAdHocIps(text: string): string[] {
  return text.split(/[\n,]+/).map((s) => s.trim()).filter(Boolean);
}

/** The targets as a save or a launch sends them: one inventory target, plus any ad-hoc addresses. */
export function targetsPayload(state: TargetsState): SavedJobTargets {
  const out: SavedJobTargets = {};
  if (state.mode === 'group' && state.groupId) out.inventory_group_id = Number(state.groupId);
  else if (state.mode === 'dynamic' && state.dynamicGroupId) out.dynamic_group_id = Number(state.dynamicGroupId);
  else if (state.mode === 'hosts' && state.hostIds.size > 0) out.host_ids = Array.from(state.hostIds);
  const adHoc = parseAdHocIps(state.adHocIps);
  if (adHoc.length > 0) out.ad_hoc_ips = adHoc;
  return out;
}

/** The message when nothing to run on is chosen, else null. */
export function targetsError(state: TargetsState): string | null {
  return Object.keys(targetsPayload(state)).length === 0
    ? 'Select hosts, an inventory group or a dynamic group, or enter an IP address'
    : null;
}

function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** The stored targets in words: the group by name, a host list by its size. */
export function savedJobTargetLabel(
  job: Pick<SavedJob, 'inventory_group_id' | 'dynamic_group_id' | 'target_name' | 'host_ids' | 'ad_hoc_ips'>,
): string {
  const parts: string[] = [];
  const hosts = job.host_ids?.length ?? 0;
  if (job.dynamic_group_id != null) parts.push(`Dynamic group ${job.target_name || `#${job.dynamic_group_id}`}`);
  else if (job.inventory_group_id != null) parts.push(`Group ${job.target_name || `#${job.inventory_group_id}`}`);
  else if (hosts > 0) parts.push(plural(hosts, 'chosen host'));
  const adHoc = job.ad_hoc_ips?.length ?? 0;
  if (adHoc > 0) parts.push(plural(adHoc, 'ad-hoc address', 'ad-hoc addresses'));
  return parts.join(' and ') || 'No targets';
}

// ── Inputs ─────────────────────────────────────────────────────────────────

/** Stored inputs as the form's values; a field with no stored value starts from its default. */
export function inputValuesOf(schema: JobInputField[], stored: Record<string, unknown> | null | undefined): InputValues {
  const values = seedInputValues(schema);
  for (const f of schema) {
    const v = stored?.[f.name];
    if (v == null) continue;
    if (f.type === 'boolean') values[f.name] = v === true;
    else if (f.type === 'multichoice') values[f.name] = Array.isArray(v) ? v.map(String) : [];
    else if (Array.isArray(v)) values[f.name] = v.map(String).join(', ');
    else if (typeof v === 'object') values[f.name] = String((v as { id?: unknown }).id ?? '');
    else values[f.name] = String(v);
  }
  return values;
}

/**
 * The inputs a launch sends: only the open ones. An open input left empty is
 * sent as `null`, so the stored value is not used in its place.
 */
export function openInputsPayload(openSchema: JobInputField[], values: InputValues): Record<string, unknown> {
  const out: Record<string, unknown> = buildInputsPayload(openSchema, values);
  for (const f of openSchema) if (!(f.name in out)) out[f.name] = null;
  return out;
}

/** One stored input value in words: a host or group by name when the inventory is loaded, a secret by name only. */
export function storedInputText(field: JobInputField, value: unknown, groups: InventoryGroupFull[] | undefined): string {
  if (value == null || value === '') return 'none';
  if (field.type === 'boolean') return value === true ? 'yes' : 'no';
  if (field.type === 'secret') return `secret ${String(value)}`;
  if (field.type === 'group') return groups?.find((g) => g.id === Number(value))?.name ?? `group #${String(value)}`;
  if (field.type === 'host') {
    for (const g of groups ?? []) {
      const host = (g.hosts ?? []).find((h) => h.id === Number(value));
      if (host) return host.hostname;
    }
    return `host #${String(value)}`;
  }
  return Array.isArray(value) ? value.map(String).join(', ') : String(value);
}

// ── What a launch asks ─────────────────────────────────────────────────────

export const NO_PROMPT: SavedJobPrompt = { targets: false, template: false, priority: false, inputs: [] };

export function promptOf(job: Pick<SavedJob, 'prompt'>): SavedJobPrompt {
  return { ...NO_PROMPT, ...(job.prompt ?? {}), inputs: job.prompt?.inputs ?? [] };
}

/** How many fields the launcher is asked for. */
export function openFieldCount(job: Pick<SavedJob, 'prompt'>): number {
  const p = promptOf(job);
  return Number(p.targets) + Number(p.template) + Number(p.priority) + p.inputs.length;
}

/**
 * True when Launch needs no dialog: nothing is asked, the user's credential
 * for it is known, nothing it points to is gone, and it is a dry run.
 */
export function launchesInOneStep(job: SavedJob): boolean {
  return !job.supports_sites && (!job.run_from || job.run_from === 'central')
    && openFieldCount(job) === 0 && job.my_credential != null && job.problems.length === 0 && !job.commit;
}

/** The name a copy starts with, cut to the longest name allowed. */
export function copyName(name: string): string {
  return `Copy of ${name}`.slice(0, SAVED_JOB_NAME_MAX).trim();
}

const NAME_RE = /^[A-Za-z0-9][A-Za-z0-9 ._-]{0,79}$/;

/** The message for a name the server would refuse (`JOB_NAME_RE` in netcontrol/job_inputs.py), else null. */
export function savedJobNameError(name: string): string | null {
  if (!name.trim()) return 'Enter a name';
  return NAME_RE.test(name.trim())
    ? null
    : 'Use 1 to 80 letters, digits, spaces, dots, dashes or underscores, starting with a letter or digit';
}
