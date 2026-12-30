import { describe, expect, it } from 'vitest';

import type { SoftwareEolStatus } from '@/api/softwareEol';

import {
  ADVISORY_KIND_FILTERS,
  SOFTWARE_EOL_FILTERS,
  advisoriesEmptyText,
  advisoryKindLabel,
  affectedVersionsText,
  barWidth,
  bugIdsError,
  bugSearchUrl,
  cveRunSummary,
  idsToShow,
  isFieldNotice,
  isFirmwareFinding,
  isUnconfirmedMatch,
  knownExploitedTitle,
  listedCves,
  matchesAdvisoryKind,
  matchesSoftwareEolFilter,
  normalizeBugId,
  parseAdvisoryImport,
  parseAdvisoryKind,
  parseBugIds,
  parseMerakiPages,
  parseVersionList,
  searchMatchText,
  severityLabel,
  severitySourceLabel,
  softwareEolChip,
  softwareEolTone,
  unconfirmedTitle,
  sourceLabel,
  validateSoftwareEolEntry,
} from './helpers';

describe('severity helpers', () => {
  it('labels severities', () => {
    expect(severityLabel('critical')).toBe('Critical');
    expect(severityLabel('info')).toBe('Info');
    expect(severityLabel('')).toBe('');
  });
});

describe('sourceLabel', () => {
  it('names the sources and passes unknown ones through', () => {
    expect(sourceLabel('inventory')).toBe('Inventory');
    expect(sourceLabel('cisco-psirt')).toBe('Cisco PSIRT');
    expect(sourceLabel('fmc')).toBe('Cisco FMC');
    expect(sourceLabel('panorama')).toBe('Palo Alto Panorama');
    expect(sourceLabel('appgate')).toBe('Appgate SDP');
    expect(sourceLabel('opnsense')).toBe('OPNsense');
    expect(sourceLabel('lifecycle')).toBe('End of life');
    expect(sourceLabel('custom')).toBe('custom');
    expect(sourceLabel(null)).toBe('');
  });
});

describe('parseVersionList', () => {
  it('splits on lines and semicolons and drops blanks', () => {
    expect(parseVersionList('17.9.4a\n<17.6.5 ; 15.2(7)E8\n\n')).toEqual(['17.9.4a', '<17.6.5', '15.2(7)E8']);
  });
});

describe('parseAdvisoryImport', () => {
  it('rejects non-JSON and wrong shapes', () => {
    expect(parseAdvisoryImport('nope').error).toBe('Not valid JSON.');
    expect(parseAdvisoryImport('{"x": 1}').error).toContain('Expected a JSON list');
    expect(parseAdvisoryImport('[{"title": "no id"}]').error).toContain('no advisory_id');
    expect(parseAdvisoryImport('[{"advisory_id": "A-1"}]').error).toContain('no affected_versions');
    expect(parseAdvisoryImport('[]').error).toBe('The list is empty.');
  });

  it('accepts a list or an object with advisories, filling defaults', () => {
    const out = parseAdvisoryImport(
      JSON.stringify({
        advisories: [
          {
            id: 'cisco-sa-x',
            affected: '17.3.*, <17.6.5',
            cvss: '9.8',
            severity: 'Critical',
            cves: ['CVE-2026-0001'],
          },
        ],
      }),
    );
    expect(out.error).toBe('');
    expect(out.advisories).toHaveLength(1);
    const adv = out.advisories[0];
    expect(adv.advisory_id).toBe('cisco-sa-x');
    expect(adv.affected_versions).toEqual(['17.3.*', '<17.6.5']);
    expect(adv.cvss).toBe(9.8);
    expect(adv.severity).toBe('critical');
    expect(adv.enabled).toBe(true);
    expect(adv.cves).toEqual(['CVE-2026-0001']);
  });

  it('leaves the severity out when the entry has none', () => {
    const out = parseAdvisoryImport('[{"advisory_id": "A-1", "affected_versions": ["1.0"]}]');
    expect(out.error).toBe('');
    expect('severity' in out.advisories[0]).toBe(false);
  });

  it('reads the kind and the bug IDs, an advisory by default', () => {
    const out = parseAdvisoryImport(
      JSON.stringify([
        { advisory_id: 'A-1', affected_versions: ['1.0'] },
        {
          advisory_id: 'FN74035',
          kind: 'Field Notice',
          product_match: 'C9300',
          affected_versions: ['*'],
          bug_ids: ['cscwf67316', 'CSCwf67316', 'CSCab12345'],
        },
        { advisory_id: 'A-2', kind: 'field_notice', affected_versions: ['2.0'], bug_ids: 'CSCwf67316, CSCab12345' },
      ]),
    );
    expect(out.error).toBe('');
    expect(out.advisories.map((a) => a.kind)).toEqual(['advisory', 'field-notice', 'field-notice']);
    expect(out.advisories[0].bug_ids).toEqual([]);
    expect(out.advisories[1].bug_ids).toEqual(['CSCwf67316', 'CSCab12345']);
    expect(out.advisories[2].bug_ids).toEqual(['CSCwf67316', 'CSCab12345']);
  });

  it('rejects an unknown kind and a value that is not a bug ID', () => {
    expect(parseAdvisoryImport('[{"advisory_id": "A-1", "kind": "bulletin", "affected_versions": ["1"]}]').error).toBe(
      'Entry 1 (A-1) has kind "bulletin"; use advisory or field-notice.',
    );
    const bad = parseAdvisoryImport('[{"advisory_id": "A-1", "affected_versions": ["1"], "bug_ids": ["CSCwf6731"]}]');
    expect(bad.advisories).toEqual([]);
    expect(bad.error).toContain('Entry 1 (A-1): Not a Cisco bug ID: CSCwf6731.');
  });
});

describe('field notices and bug IDs', () => {
  it('tells the kinds apart and filters by kind', () => {
    const fn = { kind: 'field-notice' };
    const adv = { kind: 'advisory' };
    expect(isFieldNotice(fn)).toBe(true);
    expect(isFieldNotice(adv)).toBe(false);
    expect(isFieldNotice(null)).toBe(false);
    expect(advisoryKindLabel('field-notice')).toBe('Field notice');
    expect(advisoryKindLabel('advisory')).toBe('Security advisory');
    expect(advisoryKindLabel(undefined)).toBe('Security advisory');
    expect(ADVISORY_KIND_FILTERS.map((f) => f.key)).toEqual(['all', 'advisory', 'field-notice']);
    expect(matchesAdvisoryKind(fn, 'all')).toBe(true);
    expect(matchesAdvisoryKind(fn, 'field-notice')).toBe(true);
    expect(matchesAdvisoryKind(fn, 'advisory')).toBe(false);
    expect(matchesAdvisoryKind(adv, 'advisory')).toBe(true);
    // An entry from before field notices existed has no kind: it is an advisory.
    expect(matchesAdvisoryKind({}, 'advisory')).toBe(true);
  });

  it('reads the kind of an import entry', () => {
    expect(parseAdvisoryKind(undefined)).toBe('advisory');
    expect(parseAdvisoryKind('Advisory')).toBe('advisory');
    expect(parseAdvisoryKind('security advisory')).toBe('advisory');
    expect(parseAdvisoryKind('field-notice')).toBe('field-notice');
    expect(parseAdvisoryKind('FN')).toBe('field-notice');
    expect(parseAdvisoryKind('notice')).toBeNull();
  });

  it('checks bug IDs as the server does and writes them in Cisco form', () => {
    expect(normalizeBugId('CSCwf67316')).toBe('CSCwf67316');
    expect(normalizeBugId(' cscWF67316 ')).toBe('CSCwf67316');
    expect(normalizeBugId('CSCw167316')).toBe('');
    expect(normalizeBugId('CSCwf673160')).toBe('');
    expect(normalizeBugId('wf67316')).toBe('');
  });

  it('parses a typed list: separators, duplicates and wrong values', () => {
    expect(parseBugIds('')).toEqual({ ids: [], invalid: [] });
    expect(parseBugIds('CSCwf67316, cscwf67316\nCSCab12345;CSCcd54321  ')).toEqual({
      ids: ['CSCwf67316', 'CSCab12345', 'CSCcd54321'],
      invalid: [],
    });
    expect(parseBugIds('CSCwf67316 FN74035 12345 FN74035')).toEqual({
      ids: ['CSCwf67316'],
      invalid: ['FN74035', '12345'],
    });
    expect(bugIdsError([])).toBe('');
    expect(bugIdsError(['x'])).toBe(
      'Not a Cisco bug ID: x. A bug ID is CSC, two letters and five digits, such as CSCwf67316.',
    );
    expect(bugIdsError(['x', 'y'])).toMatch(/^Not Cisco bug IDs: x, y\./);
  });

  it('links a bug to the Bug Search Tool and caps a row', () => {
    expect(bugSearchUrl('CSCwf67316')).toBe('https://bst.cloudapps.cisco.com/bugsearch/bug/CSCwf67316');
    expect(idsToShow(undefined, 3)).toEqual({ shown: [], rest: [] });
    expect(idsToShow(['a', 'b'], 3)).toEqual({ shown: ['a', 'b'], rest: [] });
    expect(idsToShow(['a', 'b', 'c', 'd', 'e'], 3)).toEqual({ shown: ['a', 'b', 'c'], rest: ['d', 'e'] });
  });

  it('shows the IDs a search names first', () => {
    const ids = ['CVE-2026-0001', 'CVE-2026-0002', 'CVE-2026-0003'];
    expect(idsToShow(ids, 2, ' cve-2026-0003 ')).toEqual({
      shown: ['CVE-2026-0003', 'CVE-2026-0001'],
      rest: ['CVE-2026-0002'],
    });
    expect(idsToShow(ids, 2, 'core-1').shown).toEqual(['CVE-2026-0001', 'CVE-2026-0002']);
    expect(idsToShow(ids, 2, '  ').shown).toEqual(['CVE-2026-0001', 'CVE-2026-0002']);
  });

  it("leaves the entry's own ID out of its CVEs", () => {
    expect(listedCves({ advisory_id: 'cve-2026-0001', cves: ['CVE-2026-0001', 'CVE-2026-0002'] })).toEqual(['CVE-2026-0002']);
    expect(listedCves({ advisory_id: 'cisco-sa-example', cves: ['CVE-2026-0001'] })).toEqual(['CVE-2026-0001']);
    expect(listedCves({ advisory_id: 'FN74035' })).toEqual([]);
  });

  it('words the affected versions, the search match and the empty card', () => {
    expect(affectedVersionsText(['*'], 4)).toBe('every version');
    expect(affectedVersionsText(['17.3.*', '<17.6.5'], 4)).toBe('17.3.*, <17.6.5');
    expect(affectedVersionsText(['1', '2', '3', '4', '5', '6'], 4)).toBe('1, 2, 3, 4 +2');
    expect(searchMatchText(3, 12)).toBe('3 of 12 entries match the search');
    expect(searchMatchText(1, 12)).toBe('1 of 12 entries matches the search');
    expect(searchMatchText(0, 1)).toBe('0 of 1 entry match the search');
    expect(searchMatchText(2, undefined)).toBe('2 entries match the search');
    expect(advisoriesEmptyText({ searching: false, filter: 'all', anyListed: false })).toContain(
      'No advisories or field notices yet',
    );
    expect(advisoriesEmptyText({ searching: true, filter: 'all', anyListed: false })).toBe(
      'No advisory or field notice matches the search.',
    );
    expect(advisoriesEmptyText({ searching: false, filter: 'field-notice', anyListed: true })).toBe(
      'No field notice in this list.',
    );
    expect(advisoriesEmptyText({ searching: true, filter: 'advisory', anyListed: true })).toBe(
      'No security advisory in this list.',
    );
  });
});

describe('CVE enrichment helpers', () => {
  it('describes the known-exploited marker', () => {
    expect(knownExploitedTitle(null)).toBe('');
    expect(knownExploitedTitle({ known_exploited: false, kev_date_added: '2024-04-12' })).toBe('');
    expect(
      knownExploitedTitle({
        known_exploited: true,
        kev_date_added: '2024-04-12',
        kev_due_date: '2024-04-19',
        kev_ransomware: 'Unknown',
      }),
    ).toBe('In the CISA Known Exploited Vulnerabilities catalogue, added 2024-04-12, remediation due 2024-04-19.');
    expect(knownExploitedTitle({ known_exploited: true, kev_ransomware: 'Known' })).toBe(
      'In the CISA Known Exploited Vulnerabilities catalogue; known to be used in ransomware campaigns.',
    );
  });

  it('names where a severity comes from', () => {
    expect(severitySourceLabel('admin')).toBe('Severity set by an administrator');
    expect(severitySourceLabel('vendor')).toBe("The vendor's severity rating");
    expect(severitySourceLabel('enriched', 'nvd')).toContain('NVD CVSS score');
    expect(severitySourceLabel(undefined)).toBe('Default severity (not set by a vendor, a CVSS score or an administrator)');
  });

  it('summarises the last run', () => {
    expect(cveRunSummary('', 'x')).toBe('');
    expect(cveRunSummary('completed', '3 CVE(s): 3 looked up at NVD')).toBe('completed: 3 CVE(s): 3 looked up at NVD');
    expect(cveRunSummary('failed', '')).toBe('failed');
  });
});

describe('barWidth', () => {
  it('scales to the largest count with a visible minimum', () => {
    expect(barWidth(0, 10)).toBe(0);
    expect(barWidth(10, 10)).toBe(100);
    expect(barWidth(1, 100)).toBe(4);
  });
});

describe('software end of life', () => {
  const base: SoftwareEolStatus = {
    series: '25.7',
    status: 'end_of_life',
    date: '2026-01-01',
    days: -324,
    source: 'estimate',
    estimate: true,
    basis: 'Estimate',
    successor: '26.1',
    url: '',
    release_date: '',
  };

  it('words the chip by status and marks estimates', () => {
    expect(softwareEolChip(base)).toBe('End of life since 2026-01-01 (estimate)');
    expect(softwareEolChip({ ...base, source: 'entry', estimate: false })).toBe('End of life since 2026-01-01');
    expect(softwareEolChip({ ...base, source: 'reported', estimate: false })).toBe('End of life (26.1 available)');
    expect(softwareEolChip({ ...base, source: 'reported', successor: '' })).toBe('End of life (newer series available)');
    expect(softwareEolChip({ ...base, status: 'ending', days: 23, estimate: false })).toBe('Ends in 23 days');
    expect(softwareEolChip({ ...base, status: 'ending', days: 1 })).toBe('Ends in 1 day (estimate)');
    expect(softwareEolChip({ ...base, status: 'supported', date: '2027-07-01' })).toBe(
      'Supported until 2027-07-01 (estimate)',
    );
    expect(softwareEolChip({ ...base, status: 'unknown' })).toBe('');
    expect(softwareEolChip(null)).toBe('');
  });

  it('tones the series chip', () => {
    expect(softwareEolTone(base)).toBe('danger');
    expect(softwareEolTone({ ...base, status: 'ending' })).toBe('warning');
    expect(softwareEolTone({ ...base, status: 'supported' })).toBe('success');
    expect(softwareEolTone(undefined)).toBe('neutral');
  });

  it('lists each device once under the server status, even when its series badge differs', () => {
    const devices = [
      { lifecycle_status: 'end_of_life', lifecycle: { ...base, status: 'unknown' } },
      { lifecycle_status: 'end_of_life', lifecycle: base },
      { lifecycle_status: 'ending', lifecycle: null },
      { lifecycle_status: 'end_of_sale', lifecycle: { ...base, status: 'supported' } },
      { lifecycle_status: 'supported' },
      { lifecycle_status: 'unknown' },
    ] as const;
    const counts = { end_of_life: 2, ending: 1, end_of_sale: 1, supported: 1, unknown: 1 };
    expect(SOFTWARE_EOL_FILTERS.map((f) => f.value)).toEqual(Object.keys(counts));
    for (const { value } of SOFTWARE_EOL_FILTERS) {
      const listed = devices.filter((d) => matchesSoftwareEolFilter(d, value));
      expect(listed).toHaveLength(counts[value]);
      expect(listed.every((d) => d.lifecycle_status === value)).toBe(true);
    }
    expect(devices.every((d) => matchesSoftwareEolFilter(d, ''))).toBe(true);
    expect(matchesSoftwareEolFilter({ lifecycle: base }, 'end_of_life')).toBe(true);
    expect(matchesSoftwareEolFilter({}, 'unknown')).toBe(true);
  });

  it('validates an entry as the server does', () => {
    const ok = { platform: 'ios-xe', series: '17.9', eol_date: '2027-01-31' };
    expect(validateSoftwareEolEntry(ok)).toEqual({});
    expect(validateSoftwareEolEntry({ ...ok, series: '15.2(7)' })).toEqual({});
    expect(Object.keys(validateSoftwareEolEntry({ platform: '', series: '', eol_date: '' }))).toEqual([
      'platform',
      'series',
      'eol_date',
    ]);
    expect(validateSoftwareEolEntry({ ...ok, series: '17.9 x' }).series).toBeTruthy();
    expect(validateSoftwareEolEntry({ ...ok, eol_date: '2027-02-30' }).eol_date).toBeTruthy();
    expect(validateSoftwareEolEntry({ ...ok, release_date: '2027-06-01' }).release_date).toBeTruthy();
    expect(validateSoftwareEolEntry({ ...ok, url: 'ftp://example.com' }).url).toBeTruthy();
  });
});

describe('Meraki advisory helpers', () => {
  it('names the Meraki sources', () => {
    expect(sourceLabel('cisco-psirt-meraki')).toBe('Cisco PSIRT (Meraki)');
    expect(sourceLabel('firmware')).toBe('Meraki firmware status');
  });

  it('judges an alert by the server confidence and an advisory by its source and versions', () => {
    expect(isUnconfirmedMatch({ match_confidence: 'unconfirmed' })).toBe(true);
    expect(isUnconfirmedMatch({ match_confidence: 'confirmed', advisory_source: 'cisco-psirt-meraki', affected_versions: ['*'] })).toBe(false);
    expect(isUnconfirmedMatch({ source: 'cisco-psirt-meraki', affected_versions: ['*'] })).toBe(true);
    expect(isUnconfirmedMatch({ source: 'cisco-psirt-meraki', affected_versions: ['<18.107.2'] })).toBe(false);
    // A hardware field notice that applies to every version is not a Meraki unconfirmed match.
    expect(isUnconfirmedMatch({ source: 'manual', affected_versions: ['*'] })).toBe(false);
    expect(isUnconfirmedMatch(null)).toBe(false);
  });

  it('words the unconfirmed tooltip, preferring the server note', () => {
    expect(unconfirmedTitle({ match_note: 'Affected version not stated by Cisco' })).toBe('Affected version not stated by Cisco');
    expect(unconfirmedTitle({})).toContain('not stated by Cisco');
  });

  it('spots a firmware finding on an advisory or an alert', () => {
    expect(isFirmwareFinding({ source: 'firmware' })).toBe(true);
    expect(isFirmwareFinding({ advisory_source: 'firmware' })).toBe(true);
    expect(isFirmwareFinding({ source: 'cisco-psirt' })).toBe(false);
  });

  it('accepts only a whole page count from 1 to 20', () => {
    expect(parseMerakiPages('5')).toBe(5);
    expect(parseMerakiPages(' 20 ')).toBe(20);
    for (const bad of ['', '0', '21', '2.5', 'abc', '-1']) expect(parseMerakiPages(bad)).toBeNull();
  });
});
