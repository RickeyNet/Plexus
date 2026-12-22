import { afterEach, describe, expect, it, vi } from 'vitest';

import { downloadBlob, downloadText, safeFileName, safeFileStem, toCsv } from './csv';

describe('toCsv', () => {
  it('quotes cells holding commas, quotes or line breaks', () => {
    expect(toCsv([['name', 'notes'], ['AP-Lobby-01', 'near "door", left\nside']])).toBe(
      'name,notes\r\nAP-Lobby-01,"near ""door"", left\nside"\r\n',
    );
  });

  it('writes blanks, numbers and yes/no', () => {
    expect(toCsv([[null, undefined, 0, -3.5, true, false, Number.NaN]])).toBe(',,0,-3.5,yes,no,\r\n');
  });

  it('defuses text a spreadsheet would run as a formula', () => {
    expect(toCsv([['=HYPERLINK("x")', '+1', '-2', '@SUM(A1)']])).toBe(
      `"'=HYPERLINK(""x"")",'+1,'-2,'@SUM(A1)\r\n`,
    );
  });
});

describe('safeFileName', () => {
  it('joins the parts with dashes and drops unsafe characters', () => {
    expect(safeFileName(['Site A / HQ', 'Floor 2', 'aps'], 'csv')).toBe('Site-A-HQ-Floor-2-aps.csv');
    expect(safeFileName(['', '  '], 'csv')).toBe('export.csv');
  });

  it('gives the bare stem, empty when no part has a safe character', () => {
    expect(safeFileStem([' Example HQ ', 'Level 1'])).toBe('Example-HQ-Level-1');
    expect(safeFileStem(['//'])).toBe('');
  });
});

describe('downloadBlob and downloadText', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  // The tests run without a DOM: a stand-in for the link and the object URL.
  function browser() {
    const link = { href: '', download: '', style: { display: '' }, click: vi.fn(), remove: vi.fn() };
    const saved: Blob[] = [];
    const revoked: string[] = [];
    vi.stubGlobal('document', { createElement: () => link, body: { appendChild: vi.fn() } });
    vi.stubGlobal('URL', {
      createObjectURL: (blob: Blob) => {
        saved.push(blob);
        return 'blob:example';
      },
      revokeObjectURL: (url: string) => revoked.push(url),
    });
    return { link, saved, revoked };
  }

  it('clicks a link to the blob and releases its URL after the click, not with it', () => {
    vi.useFakeTimers();
    const { link, saved, revoked } = browser();
    const blob = new Blob(['%PDF-1.7'], { type: 'application/pdf' });
    downloadBlob('report.pdf', blob);
    expect(link.download).toBe('report.pdf');
    expect(link.href).toBe('blob:example');
    expect(link.click).toHaveBeenCalledTimes(1);
    expect(saved).toEqual([blob]);
    expect(revoked).toEqual([]);
    vi.runAllTimers();
    expect(revoked).toEqual(['blob:example']);
  });

  it('gives CSV a byte order mark and other text none', async () => {
    const { saved } = browser();
    downloadText('aps.csv', 'name\r\n');
    downloadText('topology.json', '{}', 'application/json');
    expect(saved.map((b) => b.type)).toEqual(['text/csv;charset=utf-8', 'application/json;charset=utf-8']);
    // The mark is three bytes of UTF-8 ahead of the text.
    expect(saved.map((b) => b.size)).toEqual([3 + 6, 2]);
    expect(await saved[1].text()).toBe('{}');
  });
});
