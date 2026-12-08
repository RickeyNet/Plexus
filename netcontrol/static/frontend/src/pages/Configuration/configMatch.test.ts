import { describe, expect, it } from 'vitest';

import { matchingLines, searchPattern, splitMatches } from './configMatch';

const CONFIG = [
  'hostname edge-sw1',
  'snmp-server community example-ro RO',
  'snmp-server location lab',
  'interface Gi1/0/1',
  ' description uplink',
];

describe('searchPattern', () => {
  it('is null for an empty query or an invalid regex', () => {
    expect(searchPattern({ query: '  ', mode: 'substring' })).toBeNull();
    expect(searchPattern({ query: '(unclosed', mode: 'regex' })).toBeNull();
  });

  it('matches a substring literally and without case', () => {
    const p = searchPattern({ query: 'SNMP-server c', mode: 'substring' });
    expect(matchingLines(CONFIG, p)).toEqual([1]);
    expect(matchingLines(['a.b'], searchPattern({ query: '.', mode: 'substring' }))).toEqual([0]);
    expect(matchingLines(['ab'], searchPattern({ query: '.', mode: 'substring' }))).toEqual([]);
  });

  it('matches full-text lines holding any of the words, like the server', () => {
    const p = searchPattern({ query: 'location uplink', mode: 'fulltext' });
    expect(matchingLines(CONFIG, p)).toEqual([2, 4]);
  });

  it('runs a regex case-insensitively', () => {
    const p = searchPattern({ query: '^SNMP-server \\w+ example', mode: 'regex' });
    expect(matchingLines(CONFIG, p)).toEqual([1]);
  });
});

describe('splitMatches', () => {
  it('cuts a line into plain and matched pieces', () => {
    const p = searchPattern({ query: 'snmp', mode: 'substring' });
    expect(splitMatches('snmp-server snmp', p)).toEqual([
      { text: 'snmp', hit: true },
      { text: '-server ', hit: false },
      { text: 'snmp', hit: true },
    ]);
  });

  it('marks a longer full-text word whole and skips empty regex matches', () => {
    const p = searchPattern({ query: 'snmp snmp-server', mode: 'fulltext' });
    expect(splitMatches('snmp-server x', p)[0]).toEqual({ text: 'snmp-server', hit: true });
    expect(splitMatches('abc', searchPattern({ query: '^', mode: 'regex' }))).toEqual([{ text: 'abc', hit: false }]);
    expect(splitMatches('abc', null)).toEqual([{ text: 'abc', hit: false }]);
  });
});
