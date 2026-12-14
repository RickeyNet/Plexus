import { describe, expect, it } from 'vitest';

import type { EscalationPolicy, OncallRotation } from '@/api/escalation';

import { policyBody, policyDraft, rotationBody, rotationDraft, stepsSummary } from './escalationPolicies';

// Invented policy and rotation in the shape of GET /api/escalation-policies.
const POLICY: EscalationPolicy = {
  id: 3,
  name: 'Network',
  description: '',
  steps: [
    { after_minutes: 5, channel_ids: ['noc-mail'], rotation_id: null },
    { after_minutes: 20, channel_ids: [], rotation_id: 7 },
  ],
  repeat_count: 2,
  repeat_after_minutes: 30,
  is_default: true,
  enabled: true,
};

const ROTATION: OncallRotation = {
  id: 7,
  name: 'Network on call',
  description: '',
  members: [{ name: 'Alex', channel_id: 'alex-phone' }],
  shift_hours: 12,
  starts_at: '2026-12-01 08:00:00',
  oncall: { name: 'Alex', channel_id: 'alex-phone' },
  next_handover_at: '2026-12-01 20:00:00',
};

describe('escalation policy drafts', () => {
  it('round-trips a policy through its draft', () => {
    const body = policyBody(policyDraft(POLICY));
    expect(body).toEqual({
      name: 'Network',
      description: '',
      steps: POLICY.steps,
      repeat_count: 2,
      repeat_after_minutes: 30,
      is_default: true,
      enabled: true,
    });
  });

  it('sends no repeat wait without repeats', () => {
    const draft = { ...policyDraft(POLICY), repeatCount: '0' };
    expect(policyBody(draft)).toMatchObject({ repeat_count: 0, repeat_after_minutes: 0 });
  });

  it('round-trips a rotation, its first handover as UTC', () => {
    const draft = rotationDraft(ROTATION);
    expect(draft.startsAt).toBe('2026-12-01T08:00');
    expect(rotationBody(draft)).toEqual({
      name: 'Network on call',
      description: '',
      members: [{ name: 'Alex', channel_id: 'alex-phone' }],
      shift_hours: 12,
      starts_at: '2026-12-01T08:00:00Z',
    });
  });

  it('summarises the steps by channel and rotation name', () => {
    expect(
      stepsSummary(
        POLICY,
        (id) => (id === 'noc-mail' ? 'NOC mail' : id),
        () => 'Network on call',
      ),
    ).toBe('after 5 min: NOC mail; after 20 min: on call (Network on call)');
  });
});
