import { describe, expect, it } from 'vitest';

// Paged lists reset their offset through useFilterOffset rather than an
// inline prev-value guard or a reset in every filter handler.
describe('offset reset in the source', () => {
  const sources = Object.entries(
    import.meta.glob<string>(
      [
        '../pages/Hardware/ChangesTab.tsx',
        '../pages/Hardware/ComponentsTab.tsx',
        '../pages/Monitoring/SecurityTab.tsx',
        '../components/ChangelogPanel.tsx',
        '../pages/Monitoring/AlertsTab.tsx',
        '../pages/Monitoring/DevicesTab.tsx',
      ],
      { query: '?raw', import: 'default', eager: true },
    ),
  );

  it('use useFilterOffset', () => {
    expect(sources).toHaveLength(6);
    for (const [file, text] of sources) {
      expect(text, file).toContain('useFilterOffset(');
      expect(text, file).not.toMatch(/setPrevKey|setOffset\(0\)/);
    }
  });
});
