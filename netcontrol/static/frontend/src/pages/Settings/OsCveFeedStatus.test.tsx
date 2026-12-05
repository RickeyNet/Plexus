import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';

import { OS_CVE_FEEDS_KEY, type OsCveFeed, type OsCveFeedStatus as Status } from '@/api/osCveFeeds';
import { feedState, sandboxState, visibleFeeds } from '@/lib/osCveFeeds';

import { OsCveFeedStatus } from './OsCveFeedStatus';

const FEED: OsCveFeed = {
  feed: 'ubuntu:noble',
  label: 'Ubuntu 24.04 (noble)',
  url: 'https://security-metadata.canonical.com/oval/com.ubuntu.noble.cve.oval.xml.bz2',
  wanted: true,
  wanted_at: '2026-12-01T10:00:00Z',
  fetched_at: '2026-12-01T10:05:00Z',
  attempted_at: '2026-12-01T10:05:00Z',
  state: 'ok',
  error: '',
  stale: false,
  definitions: 40074,
  tests: 4411,
  rejected: 0,
};

function status(feeds: OsCveFeed[], extra: Partial<Status> = {}): Status {
  return { enabled: true, running: false, refresh_hours: 12, max_age_hours: 72, sandbox: { level: 'network', abi: 6, label: 'files and network confined' }, feeds, ...extra };
}

function render(data: Status | undefined): string {
  const client = new QueryClient();
  if (data) client.setQueryData(OS_CVE_FEEDS_KEY, data);
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <MemoryRouter><OsCveFeedStatus /></MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('package CVE feed helpers', () => {
  it('shows only feeds a host wants or that hold data or an error', () => {
    const idle = { ...FEED, feed: 'arch', wanted: false, fetched_at: null, attempted_at: null, state: 'pending' as const };
    const failed = { ...idle, feed: 'debian:trixie', state: 'error' as const, error: 'the download did not finish in time' };
    expect(visibleFeeds([FEED, idle, failed]).map((feed) => feed.feed)).toEqual(['ubuntu:noble', 'debian:trixie']);
  });

  it('names the state of a feed', () => {
    expect(feedState(FEED)).toEqual({ label: 'Current', tone: 'success' });
    expect(feedState({ ...FEED, stale: true }).tone).toBe('warning');
    expect(feedState({ ...FEED, state: 'error' }).label).toBe('Last sync failed');
    expect(feedState({ ...FEED, state: 'error', fetched_at: null }).label).toBe('Failed');
    expect(feedState({ ...FEED, state: 'pending', fetched_at: null }).label).toBe('Waiting for download');
  });

  it('names the confinement of the feed parser', () => {
    expect(sandboxState({ level: 'network', abi: 6, label: 'files and network confined' })).toEqual({
      text: 'Files and network confined (Landlock ABI 6)',
      tone: 'success',
    });
    expect(sandboxState({ level: 'limits', abi: 0, label: 'resource limits only' })).toEqual({
      text: 'Resource limits only',
      tone: 'warning',
    });
  });
});

describe('OsCveFeedStatus', () => {
  it('lists the feeds with their download time, counts and errors', () => {
    const html = render(status([
      FEED,
      { ...FEED, feed: 'debian:bookworm', label: 'Debian 12 (bookworm)', state: 'error', error: 'the download is larger than its limit of 192 MB', rejected: 12 },
    ]));
    expect(html).toContain('Ubuntu 24.04 (noble)');
    expect(html).toContain('40,074');
    expect(html).toContain('the download is larger than its limit of 192 MB');
    expect(html).toContain('12 rejected');
    expect(html).toContain('Download vendor security feeds');
    expect(html).toContain('Sync feeds now');
    expect(html).toContain('/help/Linux-Package-CVE-Feeds');
    expect(html).toContain('Files and network confined (Landlock ABI 6)');
  });

  it('says when no host wants a feed and disables the sync', () => {
    const html = render(status([{ ...FEED, wanted: false, fetched_at: null, attempted_at: null, state: 'pending' }]));
    expect(html).toContain('No host has reported its packages yet');
    expect(html).toMatch(/<button[^>]*disabled[^>]*>Sync feeds now/);
  });

  it('explains what turning the downloads off does', () => {
    const html = render(status([FEED], { enabled: false }));
    expect(html).toContain('package CVEs show as turned off on every host');
    expect(html).not.toMatch(/type="checkbox"[^>]*checked/);
  });

  it('shows a running sync as busy', () => {
    expect(render(status([FEED], { running: true }))).toContain('Syncing…');
  });

  it('waits for the first answer', () => {
    expect(render(undefined)).not.toContain('Sync feeds now');
  });
});
