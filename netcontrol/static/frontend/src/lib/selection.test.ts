import { describe, expect, it } from 'vitest';

import { chosenOrFirst } from './selection';

describe('chosenOrFirst', () => {
  const items = [{ id: 7 }, { id: 3 }];

  it('keeps the chosen id', () => {
    expect(chosenOrFirst(3, items)).toBe(3);
    expect(chosenOrFirst(0, items)).toBe(0);
  });

  it('falls back to the first item when nothing is chosen', () => {
    expect(chosenOrFirst(null, items)).toBe(7);
    expect(chosenOrFirst(undefined, items)).toBe(7);
  });

  it('is null without a choice or items', () => {
    expect(chosenOrFirst(null, [])).toBeNull();
    expect(chosenOrFirst(null, undefined)).toBeNull();
  });
});
