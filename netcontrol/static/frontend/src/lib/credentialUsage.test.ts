import { describe, expect, it } from 'vitest';

import type { CredentialUsage } from '@/api/jobs';

import { credentialDeleteState, credentialUsageText } from './credentialUsage';

function entry(over: Partial<CredentialUsage>): CredentialUsage {
  return { kind: 'backup_policies', label: 'Configuration backup policies', count: 0, effect: 'deleted', items: [], hidden: 0, ...over };
}

describe('credentialDeleteState', () => {
  it('is unused with no usage', () => {
    expect(credentialDeleteState([])).toBe('unused');
  });

  it('is blocked when any entry blocks', () => {
    const usage = [entry({ count: 1 }), entry({ kind: 'active_jobs', effect: 'blocks', count: 1 })];
    expect(credentialDeleteState(usage)).toBe('blocked');
  });

  it('lists consequences otherwise', () => {
    expect(credentialDeleteState([entry({ count: 2 })])).toBe('consequences');
  });
});

describe('credentialUsageText', () => {
  it('names every record when all are listed', () => {
    const items = [{ id: 1, name: 'nightly' }, { id: 2, name: 'weekly' }];
    expect(credentialUsageText(entry({ count: 2, items }))).toBe('nightly, weekly');
  });

  it('adds the records past the list as "and N more"', () => {
    const items = Array.from({ length: 10 }, (_, i) => ({ id: i + 1, name: `p${i + 1}` }));
    expect(credentialUsageText(entry({ count: 13, items }))).toMatch(/p10 and 3 more$/);
  });

  it('says when the rest are outside the caller access', () => {
    const items = [{ id: 1, name: 'site-a' }];
    expect(credentialUsageText(entry({ count: 3, items, hidden: 2 }))).toBe('site-a and 2 more you cannot see');
    expect(credentialUsageText(entry({ count: 2, items: [], hidden: 2 }))).toBe('2 you cannot see');
  });

  it('counts finished jobs only', () => {
    expect(credentialUsageText(entry({ kind: 'finished_jobs', effect: 'cleared', count: 1 }))).toBe(
      '1 finished job keeps its history.',
    );
    expect(credentialUsageText(entry({ kind: 'finished_jobs', effect: 'cleared', count: 4 }))).toBe(
      '4 finished jobs keep their history.',
    );
  });

  it('shows nothing extra for a setting', () => {
    expect(credentialUsageText(entry({ kind: 'default_credential', effect: 'breaks', count: 1 }))).toBe('');
  });
});
