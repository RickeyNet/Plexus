import { useState } from 'react';

import {
  applyNewUi,
  applySpaceIntensity,
  applyTheme,
  readSavedNewUi,
  readSavedSpaceIntensity,
  readSavedTheme,
  SPACE_INTENSITY_OPTIONS,
  SpaceIntensity,
  THEME_LABELS,
  ThemeName,
  VALID_THEMES,
} from '@/lib/appearance';

import { SettingList } from './FormFields';
import { AutoSaveNote } from './SaveBar';

const INTENSITY_LABELS: Record<SpaceIntensity, string> = {
  off: 'Off',
  low: 'Low',
  medium: 'Medium',
  high: 'High',
};

export function AppearanceTab() {
  const [theme, setTheme] = useState<ThemeName>(readSavedTheme);
  const [intensity, setIntensity] = useState<SpaceIntensity>(readSavedSpaceIntensity);
  const [newUi, setNewUi] = useState<boolean>(readSavedNewUi);

  function onNewUi(value: boolean) {
    setNewUi(value);
    applyNewUi(value);
  }

  function onTheme(value: ThemeName) {
    setTheme(value);
    applyTheme(value);
  }

  function onIntensity(value: SpaceIntensity) {
    setIntensity(value);
    applySpaceIntensity(value);
  }

  return (
    <div>
      <AutoSaveNote />

      <SettingList>
        <div className="form-group">
          <label className="form-label" htmlFor="appearance-theme">Theme</label>
          <select
            id="appearance-theme"
            className="form-select"
            value={theme}
            onChange={(e) => onTheme(e.target.value as ThemeName)}
          >
            {VALID_THEMES.map((t) => (
              <option key={t} value={t}>{THEME_LABELS[t]}</option>
            ))}
          </select>
        </div>

        <div className="form-group">
          <label className="form-label" htmlFor="appearance-intensity">Space Depth Intensity</label>
          <select
            id="appearance-intensity"
            className="form-select"
            value={intensity}
            onChange={(e) => onIntensity(e.target.value as SpaceIntensity)}
          >
            {SPACE_INTENSITY_OPTIONS.map((i) => (
              <option key={i} value={i}>{INTENSITY_LABELS[i]}</option>
            ))}
          </select>
          <div className="form-help">How strongly the space-depth background effect shows behind the page.</div>
        </div>

        <div className="form-group">
          <label className="form-label" htmlFor="appearance-new-ui">
            <input
              id="appearance-new-ui"
              type="checkbox"
              checked={newUi}
              onChange={(e) => onNewUi(e.target.checked)}
            />{' '}
            Try the new interface
          </label>
          <div className="form-help">Switches to the new look in this browser. Turn it off here to go back.</div>
        </div>
      </SettingList>
    </div>
  );
}
