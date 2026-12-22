import { expect, it, describe } from 'vitest';

import { escapeBelongsToSelect, nextWallDashboard, rotationLabel, wallReducer } from './wall';


describe('nextWallDashboard', () => {
  it('moves on and wraps', () => {
    expect(nextWallDashboard([1, 2, 3], 1)).toBe(2);
    expect(nextWallDashboard([1, 2, 3], 3)).toBe(1);
  });
  it('goes to the first when the current one is not allowed', () => {
    expect(nextWallDashboard([4, 5], 9)).toBe(4);
    expect(nextWallDashboard([4, 5], null)).toBe(4);
  });
  it('does not rotate with fewer than two', () => {
    expect(nextWallDashboard([], 1)).toBeNull();
    expect(nextWallDashboard([1], 1)).toBeNull();
  });
});

it('labels rotations', () => {
  expect(rotationLabel(0)).toBe('No rotation');
  expect(rotationLabel(30)).toBe('Every 30 s');
  expect(rotationLabel(120)).toBe('Every 2 min');
});

describe('wallReducer', () => {
  const off = { active: false, seconds: 0 };
  it('enters, picks a rotation and exits', () => {
    const on = wallReducer(off, 'enter');
    expect(on.active).toBe(true);
    const rotating = wallReducer(on, { rotate: 30 });
    expect(rotating).toEqual({ active: true, seconds: 30 });
    expect(wallReducer(rotating, 'exit')).toEqual({ active: false, seconds: 30 });
  });
  it('ignores a rotation that is not offered and a second exit', () => {
    expect(wallReducer(off, { rotate: 7 })).toBe(off);
    expect(wallReducer(off, 'exit')).toBe(off);
  });
});

describe('escapeBelongsToSelect', () => {
  it('keeps Esc on the rotation select from leaving the wall', () => {
    expect(escapeBelongsToSelect({ target: { tagName: 'SELECT' } })).toBe(true);
    expect(escapeBelongsToSelect({ target: { tagName: 'DIV' }, defaultPrevented: true })).toBe(true);
    expect(escapeBelongsToSelect({ target: { tagName: 'BODY' } })).toBe(false);
    expect(escapeBelongsToSelect({ target: null })).toBe(false);
  });
});
