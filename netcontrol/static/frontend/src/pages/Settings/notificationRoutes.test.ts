// Settings > Notifications, Routing rules: the pure helpers. Invented data.
import { describe, expect, it } from 'vitest';

import type { NotificationRoute } from '@/api/settings';

import { EMPTY_ROUTE, moveRoute, parseSources, routeConditions, upsertRoute } from './notificationRoutes';

const route = (over: Partial<NotificationRoute>): NotificationRoute => ({ ...EMPTY_ROUTE, ...over });

describe('routing rule helpers', () => {
  it('parses typed sources', () => {
    expect(parseSources(' Syslog, trap  syslog,,')).toEqual(['syslog', 'trap']);
    expect(parseSources('')).toEqual([]);
  });

  it('describes the conditions', () => {
    const group = (id: number) => (id === 3 ? 'Core' : `#${id}`);
    const site = (id: number) => (id === 7 ? 'HQ' : `#${id}`);
    expect(routeConditions(route({}), group, site)).toBe('Every alert');
    expect(
      routeConditions(route({ severities: ['critical'], sources: ['syslog', 'trap'], group_ids: [3], site_ids: [7, 8] }), group, site),
    ).toBe('critical · syslog, trap · group Core · site HQ, #8');
  });

  it('moves and puts rules in place', () => {
    const list = [route({ id: 'a' }), route({ id: 'b' }), route({ id: 'c' })];
    expect(moveRoute(list, 0, 1).map((r) => r.id)).toEqual(['b', 'a', 'c']);
    expect(moveRoute(list, 0, -1)).toBe(list);
    expect(moveRoute(list, 2, 1)).toBe(list);
    expect(upsertRoute(list, route({ id: 'b', name: 'x' }), 1)[1].name).toBe('x');
    expect(upsertRoute(list, route({ id: '' }), null)).toHaveLength(4);
  });
});
