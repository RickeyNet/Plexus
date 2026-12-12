// The plan strip of the Floor Plans page: one tab per plan, the main mark,
// and the actions on the open plan.
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import type { GeoFloorPlan } from '@/api/floorPlan';

import { PlanStrip } from './PlanStrip';

function plan(id: number, name: string, isMain = false): GeoFloorPlan {
  return {
    id,
    floor_id: 3,
    name,
    image_filename: `plan_${id}.png`,
    sort_order: id,
    is_main: isMain,
    created_at: '2026-12-01T10:00:00',
    updated_at: '2026-12-01T10:00:00',
  };
}

const LONG = 'Mezzanine level with the north loading bays and the cold store';
const PLANS = [plan(7, 'Warehouse', true), plan(8, 'Dock'), plan(9, LONG)];

function render(active: GeoFloorPlan): string {
  const noop = () => {};
  return renderToStaticMarkup(
    <PlanStrip
      plans={PLANS}
      active={active}
      onSelect={noop}
      onRename={noop}
      onReplaceImage={noop}
      onMakeMain={noop}
      onDelete={noop}
    />,
  );
}

/** The attributes of each tab, in order. */
function tabs(html: string): string[] {
  return [...html.matchAll(/<button ([^>]*role="tab"[^>]*)>/g)].map((m) => m[1]);
}

describe('PlanStrip', () => {
  it('shows one tab per plan in a labelled tab list, the open one selected', () => {
    const html = render(PLANS[1]);
    expect(html).toContain('role="tablist" aria-label="Plans of this floor"');
    const attrs = tabs(html);
    expect(attrs).toHaveLength(3);
    expect(attrs.map((a) => a.includes('aria-selected="true"'))).toEqual([false, true, false]);
    expect(html).toContain('>Dock</span>');
  });

  it('marks the main plan, and keeps a long name whole in the tooltip', () => {
    const html = render(PLANS[0]);
    expect(html).toContain('<span class="tab-bar-badge">Main</span>');
    expect(html.match(/tab-bar-badge/g)).toHaveLength(1);
    expect(tabs(html)[0]).toContain('title="Warehouse (main plan)"');
    expect(tabs(html)[2]).toContain(`title="${LONG}"`);
    expect(html).toContain('text-overflow:ellipsis');
  });

  it('offers Make Main only on a plan that is not the main one', () => {
    const onMain = render(PLANS[0]);
    expect(onMain).not.toContain('>Make Main</button>');
    for (const label of ['Rename', 'Replace Image', 'Delete Plan']) expect(onMain).toContain(`>${label}</button>`);

    const onDock = render(PLANS[1]);
    expect(onDock).toContain('aria-label="Make Main: plan Dock"');
    expect(onDock).toContain('aria-label="Delete Plan Dock"');
    expect(onDock).toContain('aria-label="Rename plan Dock"');
  });
});
