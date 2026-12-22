// The Floor Plans canvas draws the open plan's image and that plan's pins.
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import type { FloorPlacement, GeoFloor, GeoFloorPlan } from '@/api/floorPlan';

import { FloorCanvas } from './FloorCanvas';

vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: vi.fn(), alert: vi.fn() }),
}));

function render(node: ReactNode): string {
  return renderToStaticMarkup(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>);
}

const FLOOR: GeoFloor = { id: 3, site_id: 1, name: 'Warehouse', image_filename: 'plan_7_0a1b2c.png' };

const DOCK: GeoFloorPlan = {
  id: 8,
  floor_id: 3,
  name: 'Dock',
  image_filename: 'plan_8_ffee00.png',
  sort_order: 1,
  is_main: false,
  created_at: '2026-12-01T10:00:00',
  updated_at: '2026-12-01T10:00:00',
};

const PIN: FloorPlacement = {
  host_id: 42,
  plan_id: 8,
  hostname: 'sw-dock-01.example.com',
  ip_address: '192.0.2.10',
  status: 'up',
  x_pct: 0.25,
  y_pct: 0.6,
};

describe('FloorCanvas', () => {
  it("draws the open plan's image, cache-busted by its file name, with its pins", () => {
    const html = render(<FloorCanvas floor={FLOOR} plan={DOCK} placements={[PIN]} placeMode={false} />);
    expect(html).toContain('src="/api/geo/floors/3/plans/8/image?t=plan_8_ffee00.png"');
    expect(html).toContain('alt="Floor plan Dock"');
    expect(html).toContain('data-host-id="42"');
    expect(html).toContain('left:25.00%;top:60.00%');
  });

  it('shows the empty state when the floor has no plan', () => {
    const html = render(<FloorCanvas floor={{ ...FLOOR, image_filename: null }} plan={null} placements={[]} placeMode={false} />);
    expect(html).toContain('No floor plan image. Use &quot;Upload Floor Plans&quot; to add one or more.');
    expect(html).not.toContain('<img');
  });
});
