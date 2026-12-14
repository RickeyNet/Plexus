// Settings > Notifications > Escalation policies: the drafts the editors keep
// and what they send (EscalationPoliciesSection.tsx).
import type {
  EscalationPolicy,
  EscalationPolicyInput,
  OncallRotation,
  OncallRotationInput,
} from '@/api/escalation';

export interface StepDraft {
  after: string;
  channelIds: string[];
  rotationId: string;
}

export interface PolicyDraft {
  id?: number;
  name: string;
  description: string;
  steps: StepDraft[];
  repeatCount: string;
  repeatAfter: string;
  isDefault: boolean;
  enabled: boolean;
}

export interface RotationDraft {
  id?: number;
  name: string;
  description: string;
  members: { name: string; channelId: string }[];
  shiftHours: string;
  /** `YYYY-MM-DDTHH:MM`, UTC (a datetime-local input). */
  startsAt: string;
}

export function policyDraft(p?: EscalationPolicy): PolicyDraft {
  if (!p) {
    return {
      name: '',
      description: '',
      steps: [{ after: '0', channelIds: [], rotationId: '' }],
      repeatCount: '0',
      repeatAfter: '30',
      isDefault: false,
      enabled: true,
    };
  }
  return {
    id: p.id,
    name: p.name,
    description: p.description ?? '',
    steps: p.steps.map((s) => ({
      after: String(s.after_minutes),
      channelIds: [...s.channel_ids],
      rotationId: s.rotation_id != null ? String(s.rotation_id) : '',
    })),
    repeatCount: String(p.repeat_count ?? 0),
    repeatAfter: String(p.repeat_after_minutes || 30),
    isDefault: p.is_default,
    enabled: p.enabled,
  };
}

/** The body of a policy save; the server checks every number and id. */
export function policyBody(d: PolicyDraft): EscalationPolicyInput {
  const repeatCount = parseInt(d.repeatCount, 10) || 0;
  return {
    name: d.name.trim(),
    description: d.description.trim(),
    steps: d.steps.map((s) => ({
      after_minutes: parseInt(s.after, 10),
      channel_ids: s.channelIds,
      rotation_id: s.rotationId ? parseInt(s.rotationId, 10) : null,
    })),
    repeat_count: repeatCount,
    repeat_after_minutes: repeatCount > 0 ? parseInt(d.repeatAfter, 10) : 0,
    is_default: d.isDefault,
    enabled: d.enabled,
  };
}

/** A stored UTC time (`YYYY-MM-DD HH:MM:SS`) as a datetime-local value. */
function localInput(value: string | undefined): string {
  return (value ?? '').replace(' ', 'T').slice(0, 16);
}

export function rotationDraft(r?: OncallRotation): RotationDraft {
  if (!r) {
    return {
      name: '',
      description: '',
      members: [{ name: '', channelId: '' }],
      shiftHours: '168',
      startsAt: localInput(new Date().toISOString().replace('T', ' ')),
    };
  }
  return {
    id: r.id,
    name: r.name,
    description: r.description ?? '',
    members: r.members.map((m) => ({ name: m.name, channelId: m.channel_id })),
    shiftHours: String(r.shift_hours),
    startsAt: localInput(r.starts_at),
  };
}

export function rotationBody(d: RotationDraft): OncallRotationInput {
  return {
    name: d.name.trim(),
    description: d.description.trim(),
    members: d.members.map((m) => ({ name: m.name.trim(), channel_id: m.channelId })),
    shift_hours: parseInt(d.shiftHours, 10),
    starts_at: d.startsAt ? `${d.startsAt}:00Z` : '',
  };
}

/** "after 5 min: NOC mail, on call (Network)" for each step of a policy, joined. */
export function stepsSummary(
  p: EscalationPolicy,
  channelName: (id: string) => string,
  rotationName: (id: number) => string,
): string {
  return p.steps
    .map((s) => {
      const who = [
        ...s.channel_ids.map(channelName),
        ...(s.rotation_id != null ? [`on call (${rotationName(s.rotation_id)})`] : []),
      ];
      return `after ${s.after_minutes} min: ${who.join(', ')}`;
    })
    .join('; ');
}
