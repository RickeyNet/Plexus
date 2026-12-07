import { parseAddressList } from '@/lib/virtualization';

// The limits of netcontrol/lab_images.py.
export const MAX_LAB_IMAGE_ENTRIES = 200;

// lab_images._ENTRY_RE: optional node kinds and "=", the image characters the
// lab runtime accepts, an optional tag, and an optional trailing "/" for a
// registry or namespace prefix. The server also checks that each kind exists.
const ENTRY_RE = /^(?:[a-z0-9_-]+(?:,[a-z0-9_-]+)*=)?[a-zA-Z0-9][a-zA-Z0-9._/-]{0,255}(:[a-zA-Z0-9._-]+)?\/?$/;

/** The entries typed one per line: trimmed, blanks and repeats dropped. */
export function labImageEntries(lines: string[]): string[] {
  return parseAddressList(lines.join('\n'));
}

/** Whether the server accepts `entry` (`lab_images.validate_entries`). */
export function isLabImageEntry(entry: string): boolean {
  return ENTRY_RE.test(entry) && !entry.includes('..') && !entry.includes('//');
}

/** The first problem with the typed entries, or null when they can be saved. */
export function validateLabImageEntries(lines: string[]): string | null {
  const entries = labImageEntries(lines);
  const invalid = entries.find((e) => !isLabImageEntry(e));
  if (invalid !== undefined) {
    return `"${invalid}" is not an image reference or prefix, for example registry.example.com/team/frr:9.1.`;
  }
  if (entries.length > MAX_LAB_IMAGE_ENTRIES) {
    return `At most ${MAX_LAB_IMAGE_ENTRIES} entries (${entries.length} entered).`;
  }
  return null;
}
