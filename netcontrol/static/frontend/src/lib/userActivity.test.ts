import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { noteUserInput, secondsSinceUserInput, watchUserInput } from './userActivity';

describe('user activity', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-01-05T10:00:00Z'));
    noteUserInput();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('counts whole seconds since the last input', () => {
    expect(secondsSinceUserInput()).toBe(0);
    vi.advanceTimersByTime(61_900);
    expect(secondsSinceUserInput()).toBe(61);
    noteUserInput();
    expect(secondsSinceUserInput()).toBe(0);
  });

  it('never reports a negative time when the clock is set back', () => {
    vi.setSystemTime(new Date('2026-01-05T09:00:00Z'));
    expect(secondsSinceUserInput()).toBe(0);
  });

  it('takes pointer, key, wheel and touch events as input, and nothing after it is stopped', () => {
    const target = new EventTarget();
    const stop = watchUserInput(target);
    for (const name of ['pointerdown', 'pointermove', 'keydown', 'wheel', 'touchstart']) {
      vi.advanceTimersByTime(30_000);
      expect(secondsSinceUserInput()).toBe(30);
      target.dispatchEvent(new Event(name));
      expect(secondsSinceUserInput()).toBe(0);
    }

    // What a page does on its own is not input.
    vi.advanceTimersByTime(30_000);
    for (const name of ['visibilitychange', 'focus', 'load', 'message']) target.dispatchEvent(new Event(name));
    expect(secondsSinceUserInput()).toBe(30);

    stop();
    target.dispatchEvent(new Event('keydown'));
    expect(secondsSinceUserInput()).toBe(30);
  });
});
