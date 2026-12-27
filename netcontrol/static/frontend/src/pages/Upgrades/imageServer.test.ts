import { describe, expect, it } from 'vitest';

import { imageServerProblem } from './helpers';

describe('imageServerProblem', () => {
  it.each(['', 'tftp://192.0.2.20/', 'tftp://files.example.com/netgear', 'tftp://[2001:db8::20]/'])(
    'accepts %s',
    (url) => {
      expect(imageServerProblem(url)).toBe('');
    },
  );

  it.each(['192.0.2.20', 'scp://192.0.2.20/', 'tftp://user@192.0.2.20/', 'tftp://192.0.2.20/a b'])(
    'refuses %s',
    (url) => {
      expect(imageServerProblem(url)).toContain('tftp://');
    },
  );
});
