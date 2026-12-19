// @vitest-environment jsdom
// The new-panel form typed into like a person would: the group, Hosts shown
// and Rank fields reach the saved query (the static-markup tests in
// customPanels.test.tsx cannot change a field).
import type { ReactNode } from 'react';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { PanelModal } from './PanelModal';

const state = vi.hoisted(() => ({ create: vi.fn(), update: vi.fn() }));

vi.mock('@/api/dashboard', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/dashboard')>()),
  useCreatePanel: () => ({ isPending: false, mutate: state.create }),
  useUpdatePanel: () => ({ isPending: false, mutate: state.update }),
}));
vi.mock('@/pages/Monitoring/useCustomMetricOptions', () => ({ useCustomMetricOptions: () => [] }));
vi.mock('@/components/Modal', () => ({
  Modal: ({ isOpen, children }: { isOpen: boolean; children: ReactNode }) => (isOpen ? <div role="dialog">{children}</div> : null),
}));

let root: Root;
let host: HTMLElement;

const field = <T extends HTMLElement>(suffix: string) => host.querySelector(`[id$="-${suffix}"]`) as T;

async function setValue(el: HTMLInputElement | HTMLSelectElement, value: string) {
  const proto = el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
  await act(async () => {
    Object.getOwnPropertyDescriptor(proto, 'value')!.set!.call(el, value);
    el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }));
  });
}

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  state.create.mockReset();
  state.update.mockReset();
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

describe('new panel form', () => {
  it('saves the group, Hosts shown and Rank typed into the fields', async () => {
    await act(async () => root.render(<PanelModal isOpen onClose={() => {}} dashboardId={2} panel={null} />));
    await setValue(field<HTMLSelectElement>('chart-type'), 'toplist');
    await setValue(field<HTMLInputElement>('group'), '4');
    await setValue(field<HTMLInputElement>('limit'), '5');
    await setValue(field<HTMLSelectElement>('order'), 'asc');
    await act(async () => {
      host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    expect(state.create).toHaveBeenCalledTimes(1);
    const payload = state.create.mock.calls[0][0] as { chart_type: string; metric_query_json: string };
    expect(payload.chart_type).toBe('toplist');
    expect(JSON.parse(payload.metric_query_json)).toMatchObject({ metric: 'cpu_percent', host: '*', group: '4', limit: 5, order: 'asc' });
  });
});
