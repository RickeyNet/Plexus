import { describe, expect, it } from 'vitest';

import { buildZip, crc32, dosDateTime, ZipTooLargeError } from './zip';

const enc = new TextEncoder();
const dec = new TextDecoder();

// An independent CRC-32, bit by bit (no table), to check the table-driven one.
function referenceCrc32(data: Uint8Array): number {
  let crc = ~0;
  for (const byte of data) {
    crc ^= byte;
    for (let k = 0; k < 8; k += 1) crc = (crc >>> 1) ^ (0xedb88320 & -(crc & 1));
  }
  return ~crc >>> 0;
}

interface Parsed {
  name: string;
  flags: number;
  method: number;
  crc: number;
  compressed: number;
  size: number;
  offset: number;
  data: Uint8Array;
}

// Reads an archive the way an unzip tool does: from the end record to the
// central directory, then each local header the directory points at.
function parse(zip: Uint8Array): { entries: Parsed[]; centralOffset: number; centralSize: number } {
  const view = new DataView(zip.buffer, zip.byteOffset, zip.byteLength);
  const end = zip.length - 22;
  expect(view.getUint32(end, true)).toBe(0x06054b50);
  const count = view.getUint16(end + 10, true);
  expect(view.getUint16(end + 8, true)).toBe(count);
  const centralSize = view.getUint32(end + 12, true);
  const centralOffset = view.getUint32(end + 16, true);
  expect(centralOffset + centralSize).toBe(end);
  const entries: Parsed[] = [];
  let at = centralOffset;
  for (let i = 0; i < count; i += 1) {
    expect(view.getUint32(at, true)).toBe(0x02014b50);
    const flags = view.getUint16(at + 8, true);
    const method = view.getUint16(at + 10, true);
    const crc = view.getUint32(at + 16, true);
    const compressed = view.getUint32(at + 20, true);
    const size = view.getUint32(at + 24, true);
    const nameLen = view.getUint16(at + 28, true);
    const extra = view.getUint16(at + 30, true);
    const comment = view.getUint16(at + 32, true);
    const offset = view.getUint32(at + 42, true);
    const name = dec.decode(zip.subarray(at + 46, at + 46 + nameLen));
    // The local header repeats what the directory says.
    expect(view.getUint32(offset, true)).toBe(0x04034b50);
    expect(view.getUint16(offset + 6, true)).toBe(flags);
    expect(view.getUint32(offset + 14, true)).toBe(crc);
    expect(view.getUint32(offset + 18, true)).toBe(compressed);
    expect(view.getUint32(offset + 22, true)).toBe(size);
    const localName = view.getUint16(offset + 26, true);
    const localExtra = view.getUint16(offset + 28, true);
    expect(dec.decode(zip.subarray(offset + 30, offset + 30 + localName))).toBe(name);
    const start = offset + 30 + localName + localExtra;
    entries.push({ name, flags, method, crc, compressed, size, offset, data: zip.subarray(start, start + size) });
    at += 46 + nameLen + extra + comment;
  }
  return { entries, centralOffset, centralSize };
}

describe('crc32', () => {
  it('matches the standard check values and a bitwise reference', () => {
    expect(crc32(enc.encode('123456789'))).toBe(0xcbf43926);
    expect(crc32(enc.encode('The quick brown fox jumps over the lazy dog'))).toBe(0x414fa339);
    expect(crc32(new Uint8Array())).toBe(0);
    const bytes = new Uint8Array(4096).map((_, i) => (i * 7919 + 13) & 0xff);
    expect(crc32(bytes)).toBe(referenceCrc32(bytes));
  });
});

describe('dosDateTime', () => {
  it('packs a local time into MS-DOS words', () => {
    const { time, date } = dosDateTime(new Date(2026, 11, 9, 14, 30, 59));
    expect(time).toBe((14 << 11) | (30 << 5) | 29);
    expect(date).toBe(((2026 - 1980) << 9) | (12 << 5) | 9);
  });
});

describe('buildZip', () => {
  const now = new Date(2026, 11, 9, 8, 0, 0);

  it('stores each entry with its size, CRC-32 and a central directory that points at it', () => {
    const png = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 1, 2, 3]);
    const other = enc.encode('second file');
    const zip = buildZip(
      [
        { name: 'Example-HQ/Level-1.png', data: png },
        { name: 'Example-HQ/Level-2.png', data: other },
      ],
      now,
    );
    const { entries, centralOffset } = parse(zip);
    expect(entries.map((e) => e.name)).toEqual(['Example-HQ/Level-1.png', 'Example-HQ/Level-2.png']);
    expect(entries[0].offset).toBe(0);
    expect(entries[1].offset).toBe(30 + 'Example-HQ/Level-1.png'.length + png.length);
    expect(centralOffset).toBe(entries[1].offset + 30 + 'Example-HQ/Level-2.png'.length + other.length);
    for (const [i, data] of [png, other].entries()) {
      expect(entries[i].method).toBe(0);
      expect(entries[i].compressed).toBe(data.length);
      expect(entries[i].size).toBe(data.length);
      expect(entries[i].crc).toBe(referenceCrc32(data));
      expect([...entries[i].data]).toEqual([...data]);
    }
    expect(zip.length).toBe(centralOffset + 2 * 46 + 44 + 22);
  });

  it('writes names as UTF-8 and says so', () => {
    const name = 'Zürich Büro/Étage-2.png';
    const { entries } = parse(buildZip([{ name, data: enc.encode('x') }], now));
    expect(entries[0].name).toBe(name);
    expect(entries[0].flags & 0x0800).toBe(0x0800);
  });

  it('writes an empty archive as just the end record', () => {
    const zip = buildZip([], now);
    expect(zip.length).toBe(22);
    expect(parse(zip).entries).toEqual([]);
  });

  it('refuses repeated or empty names and archives Zip64 would need', () => {
    const data = enc.encode('x');
    expect(() => buildZip([{ name: 'a.png', data }, { name: 'a.png', data }], now)).toThrow(/Two zip entries/);
    expect(() => buildZip([{ name: '', data }], now)).toThrow(/Not a zip entry name/);
    const many = Array.from({ length: 0x10000 }, (_, i) => ({ name: `f${i}`, data }));
    expect(() => buildZip(many, now)).toThrow(ZipTooLargeError);
  });
});
