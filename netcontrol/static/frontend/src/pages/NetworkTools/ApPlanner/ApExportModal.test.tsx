import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import type { GeoFloor } from '@/api/floorPlan';

import { ApExportModal } from './ApExportModal';

// Rendered without a DOM: the real Modal portals into document.body.
vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children, footer }: { title: string; children: ReactNode; footer?: ReactNode }) => (
    <div role="dialog" aria-label={title}>
      {children}
      <footer>{footer}</footer>
    </div>
  ),
}));

function floor(id: number, name: string, image = true): GeoFloor {
  return { id, site_id: 1, name, image_filename: image ? `floor_${id}.png` : null };
}

const LEVEL_1 = floor(3, 'Level 1');
const LEVEL_2 = floor(4, 'Level 2', false);

function render(extra: Partial<Parameters<typeof ApExportModal>[0]> = {}) {
  return renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <ApExportModal
        site={{ id: 1, name: 'Example HQ' }}
        floor={LEVEL_1}
        siteFloors={[LEVEL_1, LEVEL_2]}
        siteCount={2}
        band="5"
        view="pins"
        environment="office"
        onClose={() => {}}
        {...extra}
      />
    </QueryClientProvider>,
  );
}

/** The radio input of a scope (React orders its attributes its own way). */
function scopeRadio(html: string, key: string): string {
  return html.match(/<input [^>]*>/g)?.find((tag) => tag.includes(`value="${key}"`)) ?? '';
}

/** The `aria-checked` button of a segmented control, by its label. */
function checked(html: string, group: string): string | undefined {
  const start = html.indexOf(`aria-label="${group}"`);
  const end = html.indexOf('</div>', start);
  return /aria-checked="true"[^>]*>([^<]+)</.exec(html.slice(start, end))?.[1];
}

describe('ApExportModal', () => {
  it('offers the three scopes, PNG or PDF, and the page band and view by default', () => {
    const html = render({ band: '6', view: 'channels', environment: 'dense' });
    expect(html).toContain('aria-label="Export map"');
    expect(scopeRadio(html, 'floor')).toContain('checked=""');
    expect(html).toContain('This floor (Level 1)');
    expect(html).toContain('Every floor of Example HQ');
    expect(html).toContain('Every site');
    expect(checked(html, 'Format')).toBe('PNG');
    expect(checked(html, 'Band')).toBe('6 GHz');
    expect(checked(html, 'View')).toBe('Channels');
    expect(html).toContain('One PNG picture of the floor.');
    // The environment follows the page's, shown because Channels uses it.
    expect(html).toMatch(/<option value="dense" selected="">Dense<\/option>/);
    expect(html).toMatch(/>Export<\/button>/);
    expect(html).not.toMatch(/<button[^>]*disabled=""[^>]*>Export<\/button>/);
  });

  it('hides the environment in the Pins view', () => {
    expect(render()).not.toContain('Environment');
    expect(render({ view: 'coverage' })).toContain('A floor without a scale is drawn as pins');
  });

  it('turns off a scope with nothing to draw and says why, defaulting to the next', () => {
    const html = render({ floor: LEVEL_2 });
    expect(scopeRadio(html, 'floor')).toContain('disabled=""');
    expect(html).toContain('This floor has no floor plan image.');
    expect(scopeRadio(html, 'site')).toContain('checked=""');
    expect(html).toContain('A zip with one PNG picture per floor, in a folder per site.');
  });

  it('turns Export off when no floor has an image', () => {
    const html = render({ floor: LEVEL_2, siteFloors: [LEVEL_2], siteCount: 1 });
    expect(html).toContain('No floor of Example HQ has a floor plan image.');
    expect(html).toContain('Nothing to export');
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Export<\/button>/);
  });
});
