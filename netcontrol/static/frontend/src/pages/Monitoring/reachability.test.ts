import { describe, expect, it } from 'vitest';

import { reachabilityBadge } from './helpers';

describe('reachabilityBadge', () => {
  it('shows Down for a root cause', () => {
    expect(reachabilityBadge({ reachability: 'down', unreachable_behind: [] })).toEqual({
      tone: 'danger',
      label: 'Down',
    });
  });

  it('names the down hosts an unreachable host is behind', () => {
    expect(
      reachabilityBadge({ reachability: 'unreachable', unreachable_behind: ['dist-01.example.com', 'dist-02.example.com'] }),
    ).toEqual({ tone: 'neutral', label: 'Unreachable behind dist-01.example.com, dist-02.example.com' });
  });

  it('says Unreachable alone when no name may be shown', () => {
    expect(reachabilityBadge({ reachability: 'unreachable' })?.label).toBe('Unreachable');
  });

  it('shows nothing for a host that is not down', () => {
    expect(reachabilityBadge({ reachability: '' })).toBeNull();
    expect(reachabilityBadge({})).toBeNull();
  });
});
