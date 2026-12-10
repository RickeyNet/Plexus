// Zip archives built in the browser, store-only (method 0, no compression):
// the entries are PNG files, already compressed. A local header and the
// bytes per entry, then the central directory and its end record; names are
// UTF-8 (general purpose flag bit 11). No Zip64: an archive whose sizes,
// offsets or entry count would not fit the classic 32-bit (16-bit for
// counts and name lengths) fields is refused rather than written corrupt.

export interface ZipEntry {
  /** Path inside the archive, `/` between folders, no leading `/`. */
  name: string;
  data: Uint8Array;
  /** Modification time; the archive's `now` when left out. */
  modified?: Date;
}

/** The archive would need Zip64 (over 4 GB, or over 65,535 entries). */
export class ZipTooLargeError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'ZipTooLargeError';
  }
}

const LOCAL_HEADER = 0x04034b50;
const CENTRAL_HEADER = 0x02014b50;
const END_RECORD = 0x06054b50;
const LOCAL_SIZE = 30;
const CENTRAL_SIZE = 46;
const END_SIZE = 22;
/** Version 2.0: the lowest that readers expect with the UTF-8 flag. */
const VERSION = 20;
const UTF8_FLAG = 0x0800;
const MAX_U16 = 0xffff;
const MAX_U32 = 0xffffffff;

const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n += 1) {
    let c = n;
    for (let k = 0; k < 8; k += 1) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    table[n] = c >>> 0;
  }
  return table;
})();

/** CRC-32 (IEEE 802.3, the zip and PNG checksum) of `data`, unsigned. */
export function crc32(data: Uint8Array): number {
  let c = 0xffffffff;
  for (let i = 0; i < data.length; i += 1) c = CRC_TABLE[(c ^ data[i]) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

/** A local time as MS-DOS time and date words (2-second steps, years 1980 to 2107). */
export function dosDateTime(d: Date): { time: number; date: number } {
  const year = Math.min(Math.max(d.getFullYear(), 1980), 2107);
  return {
    time: (d.getHours() << 11) | (d.getMinutes() << 5) | Math.floor(d.getSeconds() / 2),
    date: ((year - 1980) << 9) | ((d.getMonth() + 1) << 5) | d.getDate(),
  };
}

/**
 * The bytes of a store-only zip holding `entries` in order. Throws on an
 * empty or repeated name, and ZipTooLargeError when a field would overflow.
 */
export function buildZip(entries: readonly ZipEntry[], now: Date = new Date()): Uint8Array<ArrayBuffer> {
  if (entries.length > MAX_U16) {
    throw new ZipTooLargeError(`A zip holds at most ${MAX_U16} files without Zip64; this one has ${entries.length}.`);
  }
  const encoder = new TextEncoder();
  const seen = new Set<string>();
  let offset = 0;
  let centralSize = 0;
  const files = entries.map((entry) => {
    if (!entry.name || entry.name.startsWith('/')) throw new Error(`Not a zip entry name: "${entry.name}"`);
    if (seen.has(entry.name)) throw new Error(`Two zip entries are named "${entry.name}"`);
    seen.add(entry.name);
    const name = encoder.encode(entry.name);
    if (name.length > MAX_U16) throw new ZipTooLargeError(`The name "${entry.name.slice(0, 40)}…" is too long for a zip.`);
    if (entry.data.length > MAX_U32) throw new ZipTooLargeError(`"${entry.name}" is over 4 GB, too large for a zip without Zip64.`);
    const file = { name, data: entry.data, crc: crc32(entry.data), offset, ...dosDateTime(entry.modified ?? now) };
    offset += LOCAL_SIZE + name.length + entry.data.length;
    centralSize += CENTRAL_SIZE + name.length;
    return file;
  });
  const centralOffset = offset;
  const total = centralOffset + centralSize + END_SIZE;
  if (centralOffset > MAX_U32 || total > MAX_U32) {
    throw new ZipTooLargeError('The archive would be over 4 GB, too large for a zip without Zip64.');
  }

  const out = new Uint8Array(total);
  const view = new DataView(out.buffer);
  let at = 0;
  const u16 = (v: number) => {
    view.setUint16(at, v, true);
    at += 2;
  };
  const u32 = (v: number) => {
    view.setUint32(at, v >>> 0, true);
    at += 4;
  };
  const bytes = (b: Uint8Array) => {
    out.set(b, at);
    at += b.length;
  };

  for (const f of files) {
    u32(LOCAL_HEADER);
    u16(VERSION);
    u16(UTF8_FLAG);
    u16(0); // stored
    u16(f.time);
    u16(f.date);
    u32(f.crc);
    u32(f.data.length); // compressed size = size: stored
    u32(f.data.length);
    u16(f.name.length);
    u16(0); // no extra field
    bytes(f.name);
    bytes(f.data);
  }
  for (const f of files) {
    u32(CENTRAL_HEADER);
    u16(VERSION); // made by: MS-DOS host, 2.0
    u16(VERSION);
    u16(UTF8_FLAG);
    u16(0);
    u16(f.time);
    u16(f.date);
    u32(f.crc);
    u32(f.data.length);
    u32(f.data.length);
    u16(f.name.length);
    u16(0); // extra
    u16(0); // comment
    u16(0); // disk number
    u16(0); // internal attributes
    u32(0); // external attributes
    u32(f.offset);
    bytes(f.name);
  }
  u32(END_RECORD);
  u16(0); // this disk
  u16(0); // disk with the central directory
  u16(files.length);
  u16(files.length);
  u32(centralSize);
  u32(centralOffset);
  u16(0); // comment length
  return out;
}
