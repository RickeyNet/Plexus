// @vitest-environment jsdom
// A device row's click targets: the name and the Alerts cell open the
// device's advisories, History still opens its version history.
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import type { SoftwareDevice } from '@/api/software';

import { DevicesCard } from './DevicesCard';

function deviceRow(overrides: Partial<SoftwareDevice>): SoftwareDevice {
  return {
    id: 1,
    device_key: 'host:1',
    source: 'inventory',
    org_ref: 0,
    host_id: 1,
    name: 'core-sw-01',
    model: 'C9300',
    serial: '',
    site: 'Lab',
    org_name: '',
    platform: 'iosxe',
    platform_label: 'IOS-XE',
    version: '17.9.4',
    raw_version: '17.9.4',
    previous_version: '',
    changed_at: '',
    first_seen: '2026-01-01 00:00:00',
    last_seen: '2026-01-02 00:00:00',
    alert_count: 2,
    unacknowledged_alerts: 1,
    worst_severity: 'high',
    ...overrides,
  };
}

const WITH_ALERTS = deviceRow({});
const WITHOUT_ALERTS = deviceRow({ id: 2, device_key: 'host:2', host_id: 2, name: 'edge-rtr-01', alert_count: 0, unacknowledged_alerts: 0, worst_severity: '' });

let root: Root;
let host: HTMLElement;
let opened: string[];

beforeEach(async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
  opened = [];
  await act(async () =>
    root.render(
      <DevicesCard
        devices={[WITH_ALERTS, WITHOUT_ALERTS]}
        loading={false}
        filtered={false}
        onHistory={(d) => opened.push(`history:${d.device_key}`)}
        onAdvisories={(d) => opened.push(`advisories:${d.device_key}`)}
      />,
    ),
  );
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

const rowButtons = (index: number) => [...host.querySelectorAll('tbody tr')[index].querySelectorAll<HTMLButtonElement>('button')];

describe('DevicesCard', () => {
  it('opens the advisories from the device name and from the Alerts count', async () => {
    const [name, alerts] = rowButtons(0);
    expect(name.textContent).toBe('core-sw-01');
    expect(alerts.textContent).toBe('2 high');
    expect(alerts.getAttribute('aria-label')).toBe('Show advisories for core-sw-01: 2 open alerts, 1 unacknowledged');
    await act(async () => name.click());
    await act(async () => alerts.click());
    expect(opened).toEqual(['advisories:host:1', 'advisories:host:1']);
  });

  it('keeps both targets on a device with no alerts', async () => {
    const [name, alerts] = rowButtons(1);
    expect(alerts.textContent).toBe('-');
    expect(alerts.getAttribute('aria-label')).toBe('Show advisories for edge-rtr-01: no open alerts');
    await act(async () => name.click());
    await act(async () => alerts.click());
    expect(opened).toEqual(['advisories:host:2', 'advisories:host:2']);
  });

  it('every target is a real button in the tab order, and History still opens the history', async () => {
    const buttons = rowButtons(0);
    expect(buttons.map((b) => b.textContent)).toEqual(['core-sw-01', '2 high', 'History']);
    for (const b of buttons) {
      expect(b.type).toBe('button');
      expect(b.tabIndex).toBe(0);
      expect(b.disabled).toBe(false);
    }
    await act(async () => buttons[2].click());
    expect(opened).toEqual(['history:host:1']);
  });
});
