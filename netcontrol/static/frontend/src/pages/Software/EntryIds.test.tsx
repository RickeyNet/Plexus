import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import { BugIdLinks, CveLinks } from './EntryIds';

const text = (html: string) => html.replace(/<[^>]+>/g, '');

describe('CveLinks', () => {
  const cves = ['CVE-2026-0001', 'CVE-2026-0002', 'CVE-2026-0003'];

  it('links each CVE to its record and counts the rest', () => {
    const html = renderToStaticMarkup(<CveLinks item={{ advisory_id: 'cisco-sa-example', cves }} max={2} search="" />);
    expect(html).toContain('href="https://www.cve.org/CVERecord?id=CVE-2026-0001"');
    expect(html).toContain('title="CVE-2026-0003"');
    expect(text(html)).toBe('CVE-2026-0001, CVE-2026-0002 +1');
  });

  it('shows the CVE a search names, whatever its place', () => {
    const html = renderToStaticMarkup(
      <CveLinks item={{ advisory_id: 'cisco-sa-example', cves }} max={1} search="cve-2026-0003" />,
    );
    expect(text(html)).toBe('CVE-2026-0003 +2');
  });

  it('shows nothing for a row without CVEs or whose ID is its CVE, and no link for another ID', () => {
    expect(renderToStaticMarkup(<CveLinks item={{ advisory_id: 'FN74035', cves: [] }} max={4} search="" />)).toBe('');
    expect(
      renderToStaticMarkup(<CveLinks item={{ advisory_id: 'CVE-2026-0001', cves: ['CVE-2026-0001'] }} max={4} search="" />),
    ).toBe('');
    const html = renderToStaticMarkup(<CveLinks item={{ advisory_id: 'x', cves: ['NOT-A-CVE'] }} max={4} search="" />);
    expect(html).not.toContain('<a');
    expect(text(html)).toBe('NOT-A-CVE');
  });
});

describe('BugIdLinks', () => {
  it('names one bug or several and links each', () => {
    const one = renderToStaticMarkup(<BugIdLinks ids={['CSCwf67316']} max={4} search="" />);
    expect(one).toContain('href="https://bst.cloudapps.cisco.com/bugsearch/bug/CSCwf67316"');
    expect(text(one)).toBe('Bug CSCwf67316');
    const several = renderToStaticMarkup(<BugIdLinks ids={['CSCwf67316', 'CSCwh12345']} max={1} search="cscwh" />);
    expect(text(several)).toBe('Bugs CSCwh12345 +1');
  });
});
