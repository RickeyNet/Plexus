import { describe, expect, it } from 'vitest';

import { buildPdf, jpegInfo, PDF_LONG_EDGE_PT, pdfPageSize } from './pdf';

// latin1 keeps one character per byte, so string offsets are byte offsets.
const latin1 = new TextDecoder('latin1');

/** A JPEG shell: SOI, an APP0 segment, a baseline frame header of the size given, EOI. */
function fakeJpeg(width: number, height: number, components = 3, filler = 32): Uint8Array {
  const app0 = [0xff, 0xe0, 0x00, 0x10, 0x4a, 0x46, 0x49, 0x46, 0x00, 0x01, 0x01, 0x00, 0x00, 0x01, 0x00, 0x01, 0x00, 0x00];
  const sofLength = 8 + 3 * components;
  const sof = [0xff, 0xc0, sofLength >> 8, sofLength & 0xff, 8, height >> 8, height & 0xff, width >> 8, width & 0xff, components];
  for (let c = 0; c < components; c += 1) sof.push(c + 1, 0x11, 0);
  return new Uint8Array([0xff, 0xd8, ...app0, ...sof, ...new Array(filler).fill(0x55), 0xff, 0xd9]);
}

interface ParsedPdf {
  text: string;
  objects: Map<number, { offset: number; body: string }>;
  xrefOffset: number;
  startxref: number;
}

function parse(bytes: Uint8Array): ParsedPdf {
  const text = latin1.decode(bytes);
  const startxref = Number(/startxref\n(\d+)\n%%EOF\n$/.exec(text)?.[1]);
  const xrefOffset = text.lastIndexOf('xref\n0 ');
  const [, count] = /^xref\n0 (\d+)\n/.exec(text.slice(xrefOffset)) ?? [];
  const rows = text.slice(xrefOffset).split('\n').slice(2, 2 + Number(count));
  const objects = new Map<number, { offset: number; body: string }>();
  rows.forEach((row, id) => {
    expect(row.length + 1).toBe(20); // every xref entry is 20 bytes with its end of line
    if (id === 0) {
      expect(row).toBe('0000000000 65535 f ');
      return;
    }
    const offset = Number(row.slice(0, 10));
    const end = text.indexOf('\nendobj\n', offset);
    objects.set(id, { offset, body: text.slice(offset, end) });
  });
  return { text, objects, xrefOffset, startxref };
}

describe('jpegInfo', () => {
  it('reads the size and components of the frame header, and refuses what is not a JPEG', () => {
    expect(jpegInfo(fakeJpeg(1600, 1067))).toEqual({ width: 1600, height: 1067, components: 3 });
    expect(jpegInfo(fakeJpeg(640, 480, 1))).toEqual({ width: 640, height: 480, components: 1 });
    expect(jpegInfo(new Uint8Array([0x89, 0x50, 0x4e, 0x47]))).toBeNull();
    expect(jpegInfo(new Uint8Array([0xff, 0xd8, 0xff, 0xd9]))).toBeNull();
  });
});

describe('pdfPageSize', () => {
  it('keeps the aspect ratio with the long edge at 842 pt', () => {
    expect(pdfPageSize(1600, 1000)).toEqual({ width: 842, height: 526.25 });
    expect(pdfPageSize(1000, 2000)).toEqual({ width: 421, height: 842 });
    expect(() => pdfPageSize(0, 10)).toThrow();
  });
});

describe('buildPdf', () => {
  const pages = [
    { jpeg: fakeJpeg(1600, 1000), width: 1600, height: 1000 },
    { jpeg: fakeJpeg(1000, 2000, 3, 77), width: 1000, height: 2000 },
  ];
  const created = new Date(Date.UTC(2026, 11, 9, 12, 30, 0));

  it('writes the header, then an object every xref offset points at', () => {
    const pdf = buildPdf(pages, { title: 'AP maps: Example HQ', created });
    const { text, objects, xrefOffset, startxref } = parse(pdf);
    expect(text.startsWith('%PDF-1.4\n%')).toBe(true);
    expect([...pdf.subarray(10, 14)].every((b) => b > 127)).toBe(true);
    expect(startxref).toBe(xrefOffset);
    expect(objects.size).toBe(3 + pages.length * 3);
    for (const [id, { body }] of objects) expect(body.startsWith(`${id} 0 obj\n`)).toBe(true);
    expect(text).toContain(`trailer\n<< /Size ${objects.size + 1} /Root 1 0 R /Info 3 0 R >>`);
  });

  it('makes one page per picture, in order, each with its JPEG as the image stream', () => {
    const pdf = buildPdf(pages, { created });
    const { objects, text } = parse(pdf);
    expect(objects.get(2)?.body).toContain('/Kids [4 0 R 7 0 R] /Count 2');
    const pageObjects = [...objects.values()].filter((o) => o.body.includes('/Type /Page '));
    expect(pageObjects).toHaveLength(2);

    pages.forEach((page, i) => {
      const id = 4 + i * 3;
      const size = pdfPageSize(page.width, page.height);
      expect(objects.get(id)?.body).toContain(`/MediaBox [0 0 ${size.width} ${size.height}]`);
      expect(objects.get(id)?.body).toContain(`/Contents ${id + 1} 0 R`);
      expect(objects.get(id)?.body).toContain(`/Im0 ${id + 2} 0 R`);

      const image = objects.get(id + 2);
      expect(image?.body).toContain(`/Width ${page.width} /Height ${page.height} /ColorSpace /DeviceRGB`);
      expect(image?.body).toContain('/Filter /DCTDecode');
      const length = Number(/\/Length (\d+)/.exec(image?.body ?? '')?.[1]);
      expect(length).toBe(page.jpeg.length);
      const start = text.indexOf('stream\n', image?.offset) + 'stream\n'.length;
      expect([...pdf.subarray(start, start + length)]).toEqual([...page.jpeg]);
      expect(text.slice(start + length, start + length + 'endstream'.length + 1)).toBe('\nendstream');

      const content = objects.get(id + 1);
      const drawn = `q ${size.width} 0 0 ${size.height} 0 0 cm /Im0 Do Q`;
      expect(content?.body).toContain(`/Length ${drawn.length} >>\nstream\n${drawn}\nendstream`);
    });
    // The page's long edge is the A4 one, whatever the orientation.
    expect(objects.get(7)?.body).toContain(`/MediaBox [0 0 421 ${PDF_LONG_EDGE_PT}]`);
  });

  it('writes the title as UTF-16 so any name survives', () => {
    const { objects } = parse(buildPdf(pages.slice(0, 1), { title: 'Zürich', created }));
    expect(objects.get(3)?.body).toContain('/Title <FEFF005A00FC0072006900630068>');
    expect(objects.get(3)?.body).toContain('/CreationDate (D:20261209123000Z)');
  });

  it('refuses no pages and a picture that is not a JPEG', () => {
    expect(() => buildPdf([])).toThrow(/at least one page/);
    expect(() => buildPdf([{ jpeg: new Uint8Array([1, 2, 3]), width: 10, height: 10 }])).toThrow(/not a JPEG/);
  });
});
