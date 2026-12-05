import type { OsCveFeed, OsCveSandbox } from '@/api/osCveFeeds';

/** The feeds worth a row: wanted by a host now, or holding stored data or an error. */
export function visibleFeeds(feeds: OsCveFeed[]): OsCveFeed[] {
  return feeds.filter((feed) => feed.wanted || feed.fetched_at || feed.state === 'error');
}

/** How the feed parser's confinement reads, with a tone for its badge. */
export function sandboxState(sandbox: OsCveSandbox): { text: string; tone: 'success' | 'warning' } {
  const abi = sandbox.abi ? ` (Landlock ABI ${sandbox.abi})` : '';
  const label = sandbox.label.charAt(0).toUpperCase() + sandbox.label.slice(1);
  return { text: `${label}${abi}`, tone: sandbox.level === 'network' ? 'success' : 'warning' };
}

export function feedState(feed: OsCveFeed): { label: string; tone: 'success' | 'warning' | 'danger' | 'neutral' } {
  if (feed.state === 'error') return { label: feed.fetched_at ? 'Last sync failed' : 'Failed', tone: 'danger' };
  if (feed.stale) return { label: 'Too old', tone: 'warning' };
  if (feed.fetched_at) return { label: 'Current', tone: 'success' };
  return { label: feed.wanted ? 'Waiting for download' : 'Not wanted', tone: 'neutral' };
}
