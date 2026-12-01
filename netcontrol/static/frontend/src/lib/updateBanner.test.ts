import { describe, expect, it } from 'vitest';

import type { CurrentVersion } from '@/api/adminUpdates';

import { updateBannerState } from './updateBanner';

const OLD: CurrentVersion = { version: '1.4.0', git_sha: 'aaa1111', update: null };
const NEW: CurrentVersion = { version: '1.5.0', git_sha: 'bbb2222', update: null };
const ANNOUNCED: CurrentVersion = {
  ...OLD,
  update: { action: 'upgrade', target_version: '1.5.0' },
};

describe('updateBannerState', () => {
  it('does not read an answer without a commit (no session) as a new build', () => {
    const noSession: CurrentVersion = { version: OLD.version, git_sha: null };
    expect(
      updateBannerState({ baseline: OLD, latest: noSession, failing: false, announced: false }),
    ).toEqual({ kind: 'none' });
  });

  it('says nothing while the same build answers with no update running', () => {
    expect(updateBannerState({ baseline: OLD, latest: OLD, failing: false, announced: false })).toEqual({ kind: 'none' });
    expect(updateBannerState({ baseline: null, latest: undefined, failing: false, announced: false })).toEqual({ kind: 'none' });
  });

  it('announces an update that is queued or running', () => {
    expect(
      updateBannerState({ baseline: OLD, latest: ANNOUNCED, failing: false, announced: true }),
    ).toEqual({ kind: 'announced', update: { action: 'upgrade', target_version: '1.5.0' } });
  });

  it('says Plexus is restarting when the server stops answering after an announcement', () => {
    expect(
      updateBannerState({ baseline: OLD, latest: ANNOUNCED, failing: true, announced: true }),
    ).toEqual({ kind: 'restarting' });
  });

  it('does not claim a restart for a failed poll without an announcement', () => {
    expect(updateBannerState({ baseline: OLD, latest: OLD, failing: true, announced: false })).toEqual({ kind: 'none' });
  });

  it('reports the new build once it answers', () => {
    expect(updateBannerState({ baseline: OLD, latest: NEW, failing: false, announced: false })).toEqual({
      kind: 'updated',
      version: NEW,
    });
  });

  it('reports a new build that was never announced, including a commit-only change', () => {
    const sameVersionNewCommit = { ...OLD, git_sha: 'ccc3333' };
    expect(
      updateBannerState({ baseline: OLD, latest: sameVersionNewCommit, failing: false, announced: false }).kind,
    ).toBe('updated');
  });

  it('keeps announcing while the restarted server still reports the update running', () => {
    const stillRunning = { ...NEW, update: { action: 'upgrade' as const, target_version: '1.5.0' } };
    expect(
      updateBannerState({ baseline: OLD, latest: stillRunning, failing: false, announced: true }).kind,
    ).toBe('announced');
  });

  it('goes away when the server answers on the same build with the update over (rolled back)', () => {
    expect(updateBannerState({ baseline: OLD, latest: OLD, failing: false, announced: false })).toEqual({ kind: 'none' });
  });
});
