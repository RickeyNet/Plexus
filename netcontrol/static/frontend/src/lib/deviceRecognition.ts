import type { DeviceRecognition, RecognitionChoice } from '@/api/inventory';

const OUTCOMES = ['certain', 'uncertain', 'conflict', 'unknown'];

/** A host's stored recognition (`type_recognition`, JSON text); null when there is none or it does not read. */
export function parseRecognition(text: string | null | undefined): DeviceRecognition | null {
  if (!text) return null;
  try {
    const value: unknown = JSON.parse(text);
    if (!value || typeof value !== 'object') return null;
    const r = value as Partial<DeviceRecognition>;
    if (!OUTCOMES.includes(String(r.outcome))) return null;
    return {
      ...(r as DeviceRecognition),
      device_type: r.device_type ?? '',
      title: r.title ?? '',
      why: r.why ?? '',
      choices: Array.isArray(r.choices) ? r.choices : [],
    };
  } catch {
    return null;
  }
}

/** The device types a person can take from a recognition: its one type, or each of a conflict's. */
export function recognitionChoices(r: DeviceRecognition): RecognitionChoice[] {
  if (r.device_type) {
    const own = r.choices.find((c) => c.device_type === r.device_type);
    return [own ?? { key: '', title: r.title || r.device_type, device_type: r.device_type }];
  }
  return r.outcome === 'conflict' ? r.choices : [];
}

/** One line saying what was recognised and how sure that is. */
export function recognitionHeadline(r: DeviceRecognition): string {
  const names = recognitionChoices(r).map((c) => c.title);
  if (r.outcome === 'unknown' || names.length === 0) return 'Not recognised';
  if (r.outcome === 'conflict') {
    return names.length > 1 ? `Could be ${names.join(' or ')}` : `Could also be ${names[0]}`;
  }
  return r.outcome === 'uncertain' ? `May be ${names[0]} (not certain)` : `Looks like ${names[0]}`;
}
