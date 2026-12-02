import { describe, expect, it } from 'vitest';

import {
  describePollInterval,
  HARD_MIN_POLL_INTERVAL,
  parsePollInterval,
  pollIntervalText,
  pollIntervalToSend,
} from './pollInterval';

describe('parsePollInterval', () => {
  it('reads an empty field as inherit', () => {
    expect(parsePollInterval('')).toEqual({ value: null, error: null });
    expect(parsePollInterval('   ')).toEqual({ value: null, error: null });
  });

  it('takes whole seconds within the floor and one day', () => {
    expect(parsePollInterval(' 3600 ')).toEqual({ value: 3600, error: null });
    expect(parsePollInterval('30', HARD_MIN_POLL_INTERVAL)).toEqual({ value: 30, error: null });
    expect(parsePollInterval('86400')).toEqual({ value: 86400, error: null });
  });

  it('refuses a value under the floor, over a day or not a whole number', () => {
    expect(parsePollInterval('59').error).toBe('The poll interval must be at least 60 seconds.');
    expect(parsePollInterval('100', 120).error).toBe('The poll interval must be at least 120 seconds.');
    // The floor never goes below the hard bound.
    expect(parsePollInterval('10', 5).error).toBe('The poll interval must be at least 30 seconds.');
    expect(parsePollInterval('86401').error).toMatch(/at most 86400 seconds/);
    expect(parsePollInterval('90.5').error).toMatch(/whole number/);
    expect(parsePollInterval('-60').error).toMatch(/whole number/);
  });
});

describe('pollIntervalToSend', () => {
  it('sends a set value on a create and nothing for inherit', () => {
    expect(pollIntervalToSend(undefined, 600, false)).toBe(600);
    expect(pollIntervalToSend(undefined, null, false)).toBeUndefined();
  });

  it('sends only a change on an edit', () => {
    expect(pollIntervalToSend(600, 600, true)).toBeUndefined();
    expect(pollIntervalToSend(null, null, true)).toBeUndefined();
    // A row from an older server has no value: an empty field leaves it alone.
    expect(pollIntervalToSend(undefined, null, true)).toBeUndefined();
    expect(pollIntervalToSend(600, 1800, true)).toBe(1800);
    expect(pollIntervalToSend(600, null, true)).toBeNull();
  });
});

describe('pollIntervalText and describePollInterval', () => {
  it('shows a stored override as text and an inherited one as empty', () => {
    expect(pollIntervalText(900)).toBe('900');
    expect(pollIntervalText(null)).toBe('');
    expect(pollIntervalText(undefined)).toBe('');
  });

  it('names the interval and its source', () => {
    expect(describePollInterval(300, 'global')).toBe('every 5m (global interval)');
    expect(describePollInterval(3600, 'host')).toBe('every 1h (own interval)');
    expect(describePollInterval(90, 'group')).toBe("every 90s (group's interval)");
    expect(describePollInterval(120, undefined)).toBe('every 2m');
    expect(describePollInterval(undefined, 'host')).toBe('');
  });
});
