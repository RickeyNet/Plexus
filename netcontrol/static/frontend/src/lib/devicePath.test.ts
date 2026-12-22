import { matchRoutes } from 'react-router';
import { describe, expect, it } from 'vitest';

import { DEVICE_ROUTE, DEVICE_TAB_IDS, MOVED_DEVICE_TABS, deviceLabel, devicePath, movedDeviceTabTarget } from './devicePath';
import { resolvePathTab } from './tabPath';

describe('devicePath', () => {
  it('opens Overview at the bare path and another tab under it', () => {
    expect(devicePath(7)).toBe('/devices/7');
    expect(devicePath(7, 'overview')).toBe('/devices/7');
    expect(devicePath(7, 'routes')).toBe('/devices/7/routes');
    expect(devicePath('12', 'timeline')).toBe('/devices/12/timeline');
  });

  it('adds the tab query', () => {
    expect(devicePath(7, 'interfaces', { if: 'Gi0/1' })).toBe('/devices/7/interfaces?if=Gi0%2F1');
    expect(devicePath(7, 'timeline', { kind: 'alert', if: '' })).toBe('/devices/7/timeline?kind=alert');
  });

  it('has the seven tabs of the target layout', () => {
    expect(DEVICE_TAB_IDS).toEqual(['overview', 'interfaces', 'routes', 'flow', 'timeline', 'compliance', 'hardware']);
  });

  it('matches the route App.tsx declares, with and without a tab', () => {
    const routes = [{ path: DEVICE_ROUTE }];
    expect(matchRoutes(routes, '/devices/7')?.[0].params).toEqual({ hostId: '7' });
    expect(matchRoutes(routes, devicePath(7, 'hardware'))?.[0].params).toEqual({ hostId: '7', tab: 'hardware' });
  });
});

describe('the device page tab in the URL', () => {
  // The call DeviceDetail makes through usePathTab.
  const resolve = (pathname: string, allowed?: readonly (typeof DEVICE_TAB_IDS)[number][]) =>
    resolvePathTab({ pathname, search: '', base: '/devices/7', tabs: DEVICE_TAB_IDS, defaultTab: 'overview', allowed });

  it('an old link opens Overview and stays as it is', () => {
    expect(resolve('/devices/7')).toEqual({ tab: 'overview', redirect: null });
  });

  it('a tab path opens that tab', () => {
    expect(resolve('/devices/7/routes')).toEqual({ tab: 'routes', redirect: null });
  });

  it('an unknown or hidden tab is rewritten to Overview', () => {
    expect(resolve('/devices/7/nope')).toEqual({ tab: 'overview', redirect: { pathname: '/devices/7', search: '' } });
    const noFlow = DEVICE_TAB_IDS.filter((t) => t !== 'flow');
    expect(resolve('/devices/7/flow', noFlow).tab).toBe('overview');
  });
});

describe('a tab of the twelve-tab page', () => {
  const moved = (pathname: string, search = '', hash = '') => movedDeviceTabTarget(7, pathname, search, hash);

  it('lands on the new home of each old tab', () => {
    expect(moved('/devices/7/errors')).toEqual({ pathname: '/devices/7/interfaces', search: '', hash: '#errors-qos' });
    expect(moved('/devices/7/qos')).toEqual({ pathname: '/devices/7/interfaces', search: '', hash: '#errors-qos' });
    expect(moved('/devices/7/alerts')).toEqual({ pathname: '/devices/7/timeline', search: '?kind=alert', hash: '' });
    expect(moved('/devices/7/syslog')).toEqual({ pathname: '/devices/7/timeline', search: '?kind=syslog', hash: '' });
    expect(moved('/devices/7/changelog')).toEqual({ pathname: '/devices/7/timeline', search: '?kind=change', hash: '' });
    expect(moved('/devices/7/certificates')).toEqual({ pathname: '/devices/7/hardware', search: '', hash: '#certificates' });
    expect(Object.keys(MOVED_DEVICE_TABS).sort()).toEqual(['alerts', 'certificates', 'changelog', 'errors', 'qos', 'syslog']);
  });

  it('keeps the query and the hash of the old URL', () => {
    expect(moved('/devices/7/alerts', '?range=7d', '#top')).toEqual({
      pathname: '/devices/7/timeline',
      search: '?range=7d&kind=alert',
      hash: '#top',
    });
    expect(moved('/devices/7/syslog', '?kind=alert')?.search).toBe('?kind=alert');
  });

  it('moves the older ?tab= link too, dropping the tab parameter', () => {
    expect(moved('/devices/7', '?tab=certificates&x=1')).toEqual({
      pathname: '/devices/7/hardware',
      search: '?x=1',
      hash: '#certificates',
    });
  });

  it('leaves a current tab, an unknown one and another page alone', () => {
    expect(moved('/devices/7/timeline')).toBeNull();
    expect(moved('/devices/7/nope')).toBeNull();
    expect(moved('/devices/7', '?tab=routes')).toBeNull();
    expect(moved('/devices/8/alerts')).toBeNull();
  });
});

describe('deviceLabel', () => {
  it('names the device, else its address, never "Host #"', () => {
    expect(deviceLabel(3, 'core-sw-01', '192.0.2.1')).toBe('core-sw-01');
    expect(deviceLabel(3, null, '192.0.2.1')).toBe('192.0.2.1');
    expect(deviceLabel(3, '  ', null)).toBe('Device 3');
  });
});
