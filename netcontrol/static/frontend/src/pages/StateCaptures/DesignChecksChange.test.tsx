import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import type { DesignCheckChange, DesignCheckChangeRow, DesignCheckOutcome } from '@/api/stateCaptures';

import { DesignChecksChange } from './DesignChecksChange';
import { designChecksSummary } from './stateCaptures';

function row(outcome: DesignCheckOutcome, summary: string): DesignCheckChangeRow {
  return {
    check_id: 4,
    check: 'Uplinks agree',
    subject_key: outcome,
    host_ids: [1, 2],
    outcome,
    before: null,
    after: null,
    summary,
    before_summary: 'MTU differs: 1500 and 9000',
  };
}

function change(over: Partial<DesignCheckChange> = {}): DesignCheckChange {
  return {
    compared: true,
    before_at: '2026-01-01T10:00:00Z',
    after_at: '2026-01-01T10:05:00Z',
    fail_on_new: true,
    counts: { newly_failed: 1, already_failed: 1, fixed: 1, not_read: 1, passed: 3 },
    rows: [
      row('newly_failed', 'Speed differs: 1000 and 100'),
      row('not_read', 'Not read at this time: sw-01'),
      row('already_failed', 'Native VLAN differs: 1 and 10'),
      row('fixed', 'Both ends agree'),
    ],
    truncated: false,
    not_compared: [],
    note: '',
    failed: true,
    details: true,
    ...over,
  };
}

const show = (result: DesignCheckChange | null) =>
  renderToStaticMarkup(<DesignChecksChange result={result} waiting="Run when the change is verified." />);

describe('DesignChecksChange', () => {
  it('lists what newly failed, was not read, failed before too and was fixed', () => {
    const html = show(change());
    for (const label of ['Newly failed', 'Not read', 'Failed before too', 'Fixed']) expect(html).toContain(label);
    expect(html).toContain('Speed differs: 1000 and 100');
    expect(html).toContain('Before: MTU differs: 1500 and 9000');
    expect(html).toContain('A check that newly fails makes the verification fail.');
  });

  it('counts every result in one sentence', () => {
    expect(designChecksSummary(change())).toBe(
      '1 newly failed, 1 not read, 1 failed before too, 1 fixed, 3 passed',
    );
  });

  it('leaves out how many passed for a caller limited to some groups', () => {
    const counts = { ...change().counts, passed: null };
    expect(designChecksSummary(change({ counts }))).not.toContain('passed');
  });

  it('says that a new failure is shown only when it does not fail the verification', () => {
    const html = show(change({ fail_on_new: false, failed: false }));
    expect(html).toContain('What newly fails is shown only');
    expect(html).not.toContain('>Failed<');
  });

  it('says why nothing is compared', () => {
    const html = show(change({ compared: false, note: 'The design checks were not run before the change' }));
    expect(html).toContain('The design checks were not run before the change');
    expect(html).not.toContain('Newly failed');
  });

  it('shows only the counts to a caller without the right to the checks', () => {
    const html = show(change({ details: false, rows: [] }));
    expect(html).toContain('1 newly failed');
    expect(html).toContain('The checks are listed for users who may read Monitoring.');
    expect(html).not.toContain('Uplinks agree');
  });

  it('says what it waits for while there is no comparison', () => {
    expect(show(null)).toContain('Run when the change is verified.');
  });
});
