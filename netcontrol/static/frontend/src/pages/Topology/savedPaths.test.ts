import { describe, expect, it } from 'vitest';

import { savedPathBody, type SavedPathRun } from '@/api/savedPaths';

import { comparedHopText, defaultComparison, flowText, intervalChoices, runLabel, savedPathLinkState, savedPathTrace, settingsOf, suggestedName } from './savedPaths';

const flow = {
  source: '192.0.2.5',
  destination: '198.51.100.5',
  destination_app: '',
  protocol: 'tcp',
  port: 443,
  source_user: '',
};

const run = (id: number, extra: Partial<SavedPathRun> = {}): SavedPathRun => ({
  id,
  started_at: '2026-01-02T03:04:00Z',
  last_seen_at: '2026-01-02T03:04:00Z',
  run_count: 1,
  as_of: null,
  verdict: 'allowed',
  summary: '',
  changed: false,
  ...extra,
});

describe('a saved path in words', () => {
  it('names the flow, its traffic and its user', () => {
    expect(flowText(flow)).toBe('192.0.2.5 → 198.51.100.5, tcp/443');
    expect(flowText({ ...flow, protocol: '', port: null })).toContain('any traffic');
    expect(flowText({ ...flow, destination: '', destination_app: 'YouTube', source_user: 'alice' })).toMatch(/YouTube, tcp\/443.*alice/);
  });

  it('opens as a trace on the map', () => {
    expect(savedPathTrace(flow)).toEqual({ src: '192.0.2.5', dst: '198.51.100.5', traffic: 'tcp/443' });
    expect(savedPathTrace({ ...flow, protocol: 'icmp', port: null }).traffic).toBe('icmp');
    expect(savedPathLinkState({ ...flow, source_user: 'Dana Reyes' })).toEqual({ traceUser: 'Dana Reyes' });
  });

  it('names a hop with its interfaces', () => {
    expect(comparedHopText({ label: 'core-sw1', site: 'HQ', in: 'Vlan10', out: 'Gi0/1', status: 'ok' })).toBe(
      'core-sw1 · HQ · in Vlan10 → out Gi0/1',
    );
    expect(comparedHopText({ label: '', site: null, in: null, out: null, status: 'ok' })).toBe('Internet');
  });
});

describe('saving a trace', () => {
  const query = { source: '192.0.2.5', source_node: 7, destination: '198.51.100.5', protocol: 'tcp', port: 443 };

  it('sends the flow without the date it was traced as of', () => {
    const body = savedPathBody({ ...query, as_of: '2026-01-01T00:00:00Z' }, settingsOf(null, 'Web'));
    expect(body).toMatchObject({ name: 'Web', source_node: '7', destination_node: '', port: 443, scheduled: true });
    expect(body).not.toHaveProperty('as_of');
  });

  it('suggests a name and keeps an interval that is not in the list', () => {
    expect(suggestedName(query)).toBe('192.0.2.5 to 198.51.100.5 tcp/443');
    expect(intervalChoices(3600).map((c) => c.value)).not.toContain(1234);
    expect(intervalChoices(1234).map((c) => c.value)).toEqual([300, 900, 1234, 3600, 21_600, 86_400, 604_800]);
  });
});

describe('the runs compared first', () => {
  const runs = [run(9, { as_of: '2025-12-01T00:00:00Z' }), run(5), run(2)];

  it('are the expected and the newest one', () => {
    expect(defaultComparison(runs, { expected_run_id: 2, last_run_id: 5 })).toEqual({ before: 2, after: 5 });
  });

  it('are the two made last while the path is as expected, and none with one run', () => {
    expect(defaultComparison(runs, { expected_run_id: 5, last_run_id: 5 })).toEqual({ before: 9, after: 5 });
    expect(defaultComparison([run(6), run(5)], { expected_run_id: 6, last_run_id: 6 })).toEqual({ before: 5, after: 6 });
    expect(defaultComparison([run(5)], { expected_run_id: 5, last_run_id: 5 })).toBeNull();
  });

  it('are labelled by their date and what they are', () => {
    expect(runLabel(runs[0], { expected_run_id: 2, last_run_id: 5 })).toMatch(/^As of .* · Allowed$/);
    expect(runLabel(runs[1], { expected_run_id: 5, last_run_id: 5 })).toMatch(/\(expected, newest\)$/);
  });
});
