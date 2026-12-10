// PDF documents built in the browser from JPEG pictures: one page per
// picture, the picture embedded as it is (an image XObject with the
// /DCTDecode filter, no re-encoding) and drawn over the whole page. Each page
// takes its picture's aspect ratio, the long edge PDF_LONG_EDGE_PT (the long
// side of A4). Any text in a picture is pixels: the PDF has no selectable text.

export interface PdfImagePage {
  /** A baseline or progressive JPEG. */
  jpeg: Uint8Array;
  /** Pixel size of the picture; the page takes its aspect ratio. */
  width: number;
  height: number;
}

export interface PdfOptions {
  /** Document title (the viewer's window title). */
  title?: string;
  created?: Date;
}

/** Long edge of every page in points (842 pt = 297 mm, the long side of A4). */
export const PDF_LONG_EDGE_PT = 842;

export interface JpegInfo {
  width: number;
  height: number;
  /** 1 gray, 3 YCbCr/RGB, 4 CMYK. */
  components: number;
}

// Start-of-frame markers: every SOFn but DHT (C4), JPG (C8) and DAC (CC).
const SOF_MARKERS = new Set([0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7, 0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf]);

/** Size and colour components from a JPEG's frame header; null when `bytes` is not a JPEG. */
export function jpegInfo(bytes: Uint8Array): JpegInfo | null {
  if (bytes.length < 4 || bytes[0] !== 0xff || bytes[1] !== 0xd8) return null;
  let at = 2;
  while (at + 4 <= bytes.length) {
    if (bytes[at] !== 0xff) return null;
    const marker = bytes[at + 1];
    if (marker === 0xff) {
      at += 1; // fill byte
      continue;
    }
    if (marker === 0xd9 || marker === 0xda) return null; // end of image or scan data before a frame
    const length = (bytes[at + 2] << 8) | bytes[at + 3];
    if (SOF_MARKERS.has(marker)) {
      if (at + 10 > bytes.length) return null;
      return {
        height: (bytes[at + 5] << 8) | bytes[at + 6],
        width: (bytes[at + 7] << 8) | bytes[at + 8],
        components: bytes[at + 9],
      };
    }
    at += 2 + length;
  }
  return null;
}

/** Page size in points for a `width` x `height` picture: its aspect ratio, the long edge PDF_LONG_EDGE_PT. */
export function pdfPageSize(width: number, height: number): { width: number; height: number } {
  if (!(width > 0) || !(height > 0)) throw new Error('A PDF page needs a picture size above zero.');
  const k = PDF_LONG_EDGE_PT / Math.max(width, height);
  const round = (v: number) => Math.round(v * 100) / 100;
  return { width: round(width * k), height: round(height * k) };
}

/** A PDF text string: UTF-16BE with a byte order mark, written in hex so any character survives. */
function pdfText(text: string): string {
  let hex = 'FEFF';
  for (let i = 0; i < text.length; i += 1) hex += text.charCodeAt(i).toString(16).padStart(4, '0').toUpperCase();
  return `<${hex}>`;
}

function pdfDate(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return (
    `(D:${d.getUTCFullYear()}${pad(d.getUTCMonth() + 1)}${pad(d.getUTCDate())}` +
    `${pad(d.getUTCHours())}${pad(d.getUTCMinutes())}${pad(d.getUTCSeconds())}Z)`
  );
}

function num(v: number): string {
  return String(Math.round(v * 100) / 100);
}

const COLOR_SPACES: Record<number, string> = {
  1: '/ColorSpace /DeviceGray',
  3: '/ColorSpace /DeviceRGB',
  // Adobe writes CMYK JPEGs inverted.
  4: '/ColorSpace /DeviceCMYK /Decode [1 0 1 0 1 0 1 0]',
};

/**
 * The bytes of a PDF with one page per picture, in order. Object 1 is the
 * catalog, 2 the page tree, 3 the document information; each page then
 * takes three objects (page, content stream, image). Throws when there is
 * no page or a picture is not a JPEG.
 */
export function buildPdf(pages: readonly PdfImagePage[], options: PdfOptions = {}): Uint8Array<ArrayBuffer> {
  if (pages.length === 0) throw new Error('A PDF needs at least one page.');
  const encoder = new TextEncoder();
  const chunks: Uint8Array[] = [];
  const offsets: number[] = [];
  let length = 0;
  const write = (part: string | Uint8Array) => {
    const bytes = typeof part === 'string' ? encoder.encode(part) : part;
    chunks.push(bytes);
    length += bytes.length;
  };
  const object = (id: number, body: string) => {
    offsets[id] = length;
    write(`${id} 0 obj\n${body}\nendobj\n`);
  };
  const stream = (id: number, dict: string, data: Uint8Array) => {
    offsets[id] = length;
    write(`${id} 0 obj\n<< ${dict ? `${dict} ` : ''}/Length ${data.length} >>\nstream\n`);
    write(data);
    write('\nendstream\nendobj\n');
  };

  // The second line's bytes above 127 tell transfer tools the file is binary.
  write(new Uint8Array([0x25, 0x50, 0x44, 0x46, 0x2d, 0x31, 0x2e, 0x34, 0x0a, 0x25, 0xe2, 0xe3, 0xcf, 0xd3, 0x0a]));
  const pageId = (i: number) => 4 + i * 3;
  object(1, '<< /Type /Catalog /Pages 2 0 R >>');
  object(2, `<< /Type /Pages /Kids [${pages.map((_, i) => `${pageId(i)} 0 R`).join(' ')}] /Count ${pages.length} >>`);
  const info = [`/Producer ${pdfText('Plexus')}`, `/CreationDate ${pdfDate(options.created ?? new Date())}`];
  if (options.title) info.unshift(`/Title ${pdfText(options.title)}`);
  object(3, `<< ${info.join(' ')} >>`);

  pages.forEach((page, i) => {
    const jpeg = jpegInfo(page.jpeg);
    if (!jpeg) throw new Error(`Page ${i + 1} is not a JPEG picture.`);
    const colorSpace = COLOR_SPACES[jpeg.components];
    if (!colorSpace) throw new Error(`Page ${i + 1} has ${jpeg.components} colour components; a PDF takes 1, 3 or 4.`);
    const size = pdfPageSize(page.width, page.height);
    const id = pageId(i);
    object(
      id,
      `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${num(size.width)} ${num(size.height)}] ` +
        `/Resources << /XObject << /Im0 ${id + 2} 0 R >> /ProcSet [/PDF /ImageB /ImageC] >> /Contents ${id + 1} 0 R >>`,
    );
    stream(id + 1, '', encoder.encode(`q ${num(size.width)} 0 0 ${num(size.height)} 0 0 cm /Im0 Do Q`));
    stream(
      id + 2,
      `/Type /XObject /Subtype /Image /Width ${jpeg.width} /Height ${jpeg.height} ${colorSpace} /BitsPerComponent 8 /Filter /DCTDecode`,
      page.jpeg,
    );
  });

  const count = 3 + pages.length * 3;
  const xref = length;
  let table = `xref\n0 ${count + 1}\n0000000000 65535 f \n`;
  for (let id = 1; id <= count; id += 1) table += `${String(offsets[id]).padStart(10, '0')} 00000 n \n`;
  write(table);
  write(`trailer\n<< /Size ${count + 1} /Root 1 0 R /Info 3 0 R >>\nstartxref\n${xref}\n%%EOF\n`);

  const out = new Uint8Array(length);
  let at = 0;
  for (const c of chunks) {
    out.set(c, at);
    at += c.length;
  }
  return out;
}
