import { describe, expect, it } from 'vitest';

import { redirectTarget } from './redirectTarget';

describe('redirectTarget', () => {
  it("keeps the old link's query and hash as they were for a plain target", () => {
    expect(redirectTarget('/a/b', '?days=90&q=x%20y', '#t')).toEqual({ pathname: '/a/b', search: '?days=90&q=x%20y', hash: '#t' });
    expect(redirectTarget('/a/b', '', '')).toEqual({ pathname: '/a/b', search: '', hash: '' });
  });

  it("puts the target's query first and adds the old link's parameters it does not set", () => {
    expect(redirectTarget('/c?kind=syslog', '?q=LINK&kind=metric', '')).toEqual({
      pathname: '/c',
      search: '?kind=syslog&q=LINK',
      hash: '',
    });
  });

  it("uses the target's hash unless the old link has one", () => {
    expect(redirectTarget('/g#trees', '?x=1', '')).toEqual({ pathname: '/g', search: '?x=1', hash: '#trees' });
    expect(redirectTarget('/g#trees', '', '#mine')).toEqual({ pathname: '/g', search: '', hash: '#mine' });
    expect(redirectTarget('/c?kind=feed#s', '', '')).toEqual({ pathname: '/c', search: '?kind=feed', hash: '#s' });
  });
});
