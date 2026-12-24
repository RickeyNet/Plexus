// @vitest-environment jsdom
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import type { UpgradeDevice, UpgradePhase } from '@/api/upgrades';

import { PhaseConfirmModal } from './PhaseConfirmModal';

vi.mock('@/api/upgrades', () => ({ useExecuteUpgradePhase: () => ({ reset: vi.fn(), isPending: false }) }));
vi.mock('@/components/Modal', () => ({ Modal: ({ children }: { children: ReactNode }) => <div>{children}</div> }));

function device(id: number, fields: Partial<UpgradeDevice> = {}): UpgradeDevice {
  return { id, campaign_id: 1, host_id: null, ip_address: `192.0.2.${id}`, ...fields };
}

const DEVICES = [
  device(1, { hostname: 'lab-sw-01', stack_members: 4 }),
  device(2, { hostname: '192.0.2.2', stack_members: 2 }),
  device(3, { hostname: 'lab-rtr-01', stack_members: 1 }),
  device(4, { stack_members: 0 }), // never read
  device(5, { stack_members: 0, boot_mode: 'install' }), // read, IOS XE
];

function text(selected: number[], phase: UpgradePhase = 'activate', schedule = false, explicit?: number[]) {
  const html = renderToStaticMarkup(
    <PhaseConfirmModal
      campaignId={1}
      phase={phase}
      schedule={schedule}
      selectedDeviceIds={selected}
      explicitDeviceIds={explicit}
      devices={DEVICES}
      onClose={() => {}}
    />,
  );
  return new DOMParser().parseFromString(html, 'text/html').body.textContent ?? '';
}

describe('PhaseConfirmModal', () => {
  it.each([false, true])('names every stack and its members before a reload (scheduled: %s)', (schedule) => {
    const all = text([], 'activate', schedule);
    expect(all).toContain('lab-sw-01 (192.0.2.1): all 4 members will reload');
    expect(all).toContain('192.0.2.2: all 2 members will reload');
    expect(all).not.toContain('lab-rtr-01');
    expect(all).toContain('stack size of 1 device(s) has not been read yet');
  });

  it('speaks only of the devices that reload', () => {
    expect(text([2, 3])).not.toContain('lab-sw-01');
    expect(text([1, 2], 'activate', false, [1])).not.toContain('all 2 members');
    expect(text([3, 5])).not.toMatch(/member|stack/);
    expect(text([4])).toContain('has not been read yet');
  });

  it('says nothing about stacks for a step that does not reload them', () => {
    expect(text([], 'transfer')).not.toMatch(/member|stack/);
  });

  it('counts a device of a server without the field as not read', () => {
    DEVICES.push(device(6));
    expect(text([6])).toContain('stack size of 1 device(s) has not been read yet');
    DEVICES.pop();
  });
});
