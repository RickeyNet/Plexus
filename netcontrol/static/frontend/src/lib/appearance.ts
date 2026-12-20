// Theme + space-depth-intensity controls. Mirrors the legacy app.js
// applyTheme/applySpaceSettings flow so existing CSS (data-theme + the
// --space-intensity-user variable) keeps working.

export const THEME_KEY = 'plexus-theme';
export const SPACE_INTENSITY_KEY = 'plexus_space_intensity';
export const NEW_UI_KEY = 'plexus-new-ui';

export const VALID_THEMES = [
  'forest',
  'dark-modern',
  'astral',
  'light',
  'void',
  'coral',
  'sandstone',
  'voyager',
  'matrix',
  '1998',
  'ion',
  'plasma',
  'pulse',
  'lime',
] as const;
export type ThemeName = (typeof VALID_THEMES)[number];

/** Themes with light surfaces; canvas renderers pick dark-on-light fallbacks for them. */
export const LIGHT_THEMES: readonly ThemeName[] = ['light', 'sandstone', '1998'];

export const THEME_LABELS: Record<ThemeName, string> = {
  forest: 'Forest',
  'dark-modern': 'Dark',
  astral: 'Astral',
  light: 'Light',
  void: 'Void',
  coral: 'Coral',
  sandstone: 'Sandstone',
  voyager: 'Voyager',
  matrix: 'Matrix',
  '1998': '1998',
  ion: 'Ion',
  plasma: 'Plasma',
  pulse: 'Pulse',
  lime: 'Lime',
};

export const DEFAULT_THEME: ThemeName = 'sandstone';

export const SPACE_INTENSITY_MAP = {
  off: 0,
  low: 0.45,
  medium: 0.8,
  high: 1.0,
} as const;
export type SpaceIntensity = keyof typeof SPACE_INTENSITY_MAP;
export const SPACE_INTENSITY_OPTIONS: SpaceIntensity[] = ['off', 'low', 'medium', 'high'];
export const DEFAULT_SPACE_INTENSITY: SpaceIntensity = 'medium';

function isTheme(value: string | null): value is ThemeName {
  return !!value && (VALID_THEMES as readonly string[]).includes(value);
}

function isIntensity(value: string | null): value is SpaceIntensity {
  return !!value && Object.prototype.hasOwnProperty.call(SPACE_INTENSITY_MAP, value);
}

// Sandboxed iframes / private-mode browsers can throw SecurityError on any
// localStorage access. Wrap reads/writes so a storage failure never crashes
// the bundle at module load via initAppearance().
export function safeGet(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

export function safeSet(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* ignore - storage may be unavailable */
  }
}

export function readSavedTheme(): ThemeName {
  const v = safeGet(THEME_KEY);
  return isTheme(v) ? v : DEFAULT_THEME;
}

export function readSavedSpaceIntensity(): SpaceIntensity {
  const v = safeGet(SPACE_INTENSITY_KEY);
  return isIntensity(v) ? v : DEFAULT_SPACE_INTENSITY;
}

/** The new interface is off unless the browser saved 'on'. */
export function readSavedNewUi(): boolean {
  return safeGet(NEW_UI_KEY) === 'on';
}

/** Sets `data-ui="next"` on the root element when on; removes it when off. */
function setNewUiAttribute(on: boolean): void {
  if (on) document.documentElement.setAttribute('data-ui', 'next');
  else document.documentElement.removeAttribute('data-ui');
}

/** Sets the root attribute and saves the choice (used by the switch). */
export function applyNewUi(on: boolean): void {
  setNewUiAttribute(on);
  safeSet(NEW_UI_KEY, on ? 'on' : 'off');
}

export function applyTheme(theme: ThemeName): void {
  document.documentElement.setAttribute('data-theme', theme);
  safeSet(THEME_KEY, theme);
}

export function applySpaceIntensity(intensity: SpaceIntensity): void {
  const scalar = SPACE_INTENSITY_MAP[intensity];
  document.documentElement.style.setProperty('--space-intensity-user', String(scalar));
  safeSet(SPACE_INTENSITY_KEY, intensity);
}

export function initPerformanceMode(): void {
  document.body.classList.add('reduced-motion');
}

export function initAppearance(): void {
  initPerformanceMode();
  applyTheme(readSavedTheme());
  applySpaceIntensity(readSavedSpaceIntensity());
  setNewUiAttribute(readSavedNewUi()); // read only: don't write back what was just read
}
