import { describe, expect, it } from 'vitest';

import { asUserText, sourceUserError } from './sourceUser';

describe('source user', () => {
  it('accepts a user name, an email or nothing', () => {
    expect(sourceUserError('')).toBeNull();
    expect(sourceUserError('  svc-plexus@example.com ')).toBeNull();
    expect(sourceUserError('Plexus Service')).toBeNull();
    expect(sourceUserError('x'.repeat(128))).toBeNull();
    expect(sourceUserError(` ${'x'.repeat(128)} `)).toBeNull();
    expect(sourceUserError('x'.repeat(129))).toContain('at most 128');
    expect(sourceUserError('svc\tplexus')).toContain('control characters');
    expect(sourceUserError('svc\u0085plexus')).toContain('control characters');
  });

  it('names the user in a sentence', () => {
    expect(asUserText('alice@example.com')).toBe(' as user alice@example.com');
    expect(asUserText('  example\\alice ')).toBe(' as user example\\alice');
    expect(asUserText('')).toBe('');
    expect(asUserText('   ')).toBe('');
    expect(asUserText(undefined)).toBe('');
    expect(asUserText(null)).toBe('');
  });
});
