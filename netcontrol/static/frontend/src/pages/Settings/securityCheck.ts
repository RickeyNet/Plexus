import type { SecurityCheck } from '@/api/settings';
import { cellText } from '@/api/plugins';
import { formatCount } from '@/lib/formatCount';

export interface SnapshotGroup {
  key: string;
  title: string;
  rows: [string, string][];
}

/** Keys of the payload that are not settings: the warnings are shown on their own. */
const NOT_SETTINGS = new Set(['ok', 'warnings']);

const GROUP_TITLES: Record<string, string> = {
  transport: 'Transport',
  cookies: 'Session cookie',
  cors: 'Cross-origin requests (CORS)',
  auth: 'API authentication',
};

const FIELD_LABELS: Record<string, Record<string, string>> = {
  transport: {
    https_enabled: 'HTTPS (APP_HTTPS)',
    https_redirect: 'Redirect HTTP to HTTPS (APP_HTTPS_REDIRECT)',
    hsts_enabled: 'HSTS (APP_HSTS)',
    hsts_max_age: 'HSTS max age (APP_HSTS_MAX_AGE)',
  },
  cookies: {
    session_cookie_secure: 'Secure',
    session_cookie_httponly: 'HttpOnly',
    session_cookie_samesite: 'SameSite',
  },
  cors: {
    allow_origins: 'Allowed origins',
    allow_credentials: 'Allow credentials',
  },
  auth: {
    csrf_protected_methods: 'CSRF-checked methods',
    api_token_required: 'API token required (APP_REQUIRE_API_TOKEN)',
    api_token_configured: 'API token set (APP_API_TOKEN)',
  },
};

/** Fields whose number has a unit. */
const FIELD_UNITS: Record<string, string> = { hsts_max_age: 'seconds' };

/** Title of the group for scalar fields the page has no group for. */
const OTHER_TITLE = 'Other settings';

/** A setting as plain text: booleans as Yes / No, lists joined, nested objects as "key: value" pairs. */
export function settingText(value: unknown, field = ''): string {
  if (Array.isArray(value)) return value.length ? value.map((v) => settingText(v)).join(', ') : 'None';
  if (value && typeof value === 'object') {
    const pairs = Object.entries(value).map(([k, v]) => `${k}: ${settingText(v, k)}`);
    return pairs.length ? pairs.join('; ') : 'None';
  }
  if (typeof value === 'number' && FIELD_UNITS[field]) return `${formatCount(value)} ${FIELD_UNITS[field]}`;
  return cellText(value) || 'Not set';
}

function isGroup(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

/**
 * The settings of a security-check payload as titled groups of label / text
 * rows, in payload order. A group or field the page has no label for keeps
 * its key as the label; a top-level scalar goes to one "Other settings" group.
 */
export function snapshotGroups(payload: SecurityCheck): SnapshotGroup[] {
  const groups: SnapshotGroup[] = [];
  const other: [string, string][] = [];
  for (const [key, value] of Object.entries(payload)) {
    if (NOT_SETTINGS.has(key)) continue;
    if (!isGroup(value)) {
      other.push([key, settingText(value, key)]);
      continue;
    }
    const labels = FIELD_LABELS[key] ?? {};
    groups.push({
      key,
      title: GROUP_TITLES[key] ?? key,
      rows: Object.entries(value).map(([field, v]) => [labels[field] ?? field, settingText(v, field)]),
    });
  }
  if (other.length) groups.push({ key: '', title: OTHER_TITLE, rows: other });
  return groups;
}
