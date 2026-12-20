import { describe, expect, it } from 'vitest';

import { buildVisibleNav, isGroup, NAV, type TopItem } from './navItems';

function ctx(opts: { isAdmin?: boolean; access?: string[]; hidden?: string[] } = {}) {
  return {
    isAdmin: opts.isAdmin ?? false,
    access: new Set(opts.access ?? []),
    hidden: new Set(opts.hidden ?? []),
  };
}

const labels = (items: TopItem[]) => items.map((i) => i.label);
const group = (items: TopItem[], id: string) => {
  const g = items.find((i) => isGroup(i) && i.id === id);
  return g && isGroup(g) ? g : undefined;
};

describe('buildVisibleNav', () => {
  it('shows an admin every page', () => {
    const nav = buildVisibleNav(ctx({ isAdmin: true }), []);
    expect(labels(nav)).toEqual(labels(NAV));
    expect(group(nav, 'assets')?.children.length).toBe((NAV.find((i) => isGroup(i) && i.id === 'assets') as { children: unknown[] }).children.length);
  });

  it('shows a user with no features only the ungated pages', () => {
    expect(labels(buildVisibleNav(ctx(), []))).toEqual(['Help', 'Settings']);
  });

  it('keeps only the pages a user has a feature for, and drops empty groups', () => {
    const nav = buildVisibleNav(ctx({ access: ['federation'] }), []);
    expect(labels(nav)).toEqual(['Assets', 'Help', 'Settings']);
    expect(labels(group(nav, 'assets')?.children ?? [])).toEqual(['Federation']);
  });

  it('hides a page an admin hid globally, even from admins', () => {
    const nav = buildVisibleNav(ctx({ isAdmin: true, hidden: ['dashboard'] }), []);
    expect(labels(nav)).not.toContain('Dashboard');
  });

  it('keeps a multi-feature page until every one of its features is hidden', () => {
    const some = buildVisibleNav(ctx({ isAdmin: true, hidden: ['software'] }), []);
    expect(labels(group(some, 'assets')?.children ?? [])).toContain('Software');
    const all = buildVisibleNav(ctx({ isAdmin: true, hidden: ['software', 'upgrades', 'lifecycle'] }), []);
    expect(labels(group(all, 'assets')?.children ?? [])).not.toContain('Software');
  });

  it('adds a Plugins group just before Help, gated on the plugin feature and never hidden globally', () => {
    const entries = [{ label: 'Widgets', to: '/plugins/demo/widgets', feature: 'demo' }];
    const nav = buildVisibleNav(ctx({ access: ['demo'], hidden: ['demo'] }), entries);
    expect(labels(nav).slice(-3)).toEqual(['Plugins', 'Help', 'Settings']);
    expect(labels(group(nav, 'plugins')?.children ?? [])).toEqual(['Widgets']);
    expect(labels(buildVisibleNav(ctx(), entries))).not.toContain('Plugins');
  });

  it('adds no Plugins group when there are no plugin pages', () => {
    expect(group(buildVisibleNav(ctx({ isAdmin: true }), []), 'plugins')).toBeUndefined();
  });
});
