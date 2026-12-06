import { describe, expect, it } from 'vitest';

import { parseJsonArray, parseJsonObject } from './json';

describe('parseJsonArray', () => {
  it('returns the list the text holds', () => {
    expect(parseJsonArray<number>('[1, 2]')).toEqual([1, 2]);
  });

  it.each([null, undefined, '', 'not json', '{}', '"text"', '3', 'null'])(
    'gives an empty list for %j',
    (raw) => {
      expect(parseJsonArray(raw)).toEqual([]);
    },
  );
});

describe('parseJsonObject', () => {
  it('returns the object the text holds', () => {
    expect(parseJsonObject('{"a": 1}')).toEqual({ a: 1 });
  });

  it.each([null, undefined, '', 'not json', '[1]', '"text"', '3', 'null'])(
    'gives an empty object for %j',
    (raw) => {
      expect(parseJsonObject(raw)).toEqual({});
    },
  );
});
