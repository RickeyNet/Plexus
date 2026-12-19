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

describe('edit panel form metric picker', () => {
  const stored = (metric: unknown) => ({
    id: 9, dashboard_id: 2, title: 'CPU', chart_type: 'line',
    metric_query_json: JSON.stringify({ metric, host: '*' }),
    grid_x: 0, grid_y: 0, grid_w: 6, grid_h: 4,
  });
  const savedMetric = async () => {
    await act(async () => {
      host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    const { data } = state.update.mock.calls[0][0] as { data: { metric_query_json: string } };
    return JSON.parse(data.metric_query_json).metric as string;
  };

  it('saves the metric picked in the list', async () => {
    await act(async () => root.render(<PanelModal isOpen onClose={() => {}} dashboardId={2} panel={stored('cpu_percent') as never} />));
    await setValue(field<HTMLSelectElement>('metric'), 'memory_percent');
    expect(await savedMetric()).toBe('memory_percent');
  });

  it.each([['  memory_percent '], ['']])('shows and saves the same metric when the stored one is %j', async (metric) => {
    await act(async () => root.render(<PanelModal isOpen onClose={() => {}} dashboardId={2} panel={stored(metric) as never} />));
    const select = field<HTMLSelectElement>('metric');
    expect(select.value).toBe(metric.trim() || 'cpu_percent');
    expect(await savedMetric()).toBe(select.value);
  });
});

describe('edit panel form extra metrics', () => {
  const stored = (metrics?: string[]) => ({
    id: 9, dashboard_id: 2, title: 'CPU', chart_type: 'line',
    metric_query_json: JSON.stringify({ metric: 'cpu_percent', host: '*', ...(metrics ? { metrics } : {}) }),
    grid_x: 0, grid_y: 0, grid_w: 6, grid_h: 4,
  });
  const savedQuery = async () => {
    await act(async () => {
      host.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    const { data } = state.update.mock.calls[0][0] as { data: { metric_query_json: string } };
    return JSON.parse(data.metric_query_json) as { metric: string; metrics?: string[] };
  };

  it('opens the next slot once one is picked, and saves the picked metrics in order', async () => {
    await act(async () => root.render(<PanelModal isOpen onClose={() => {}} dashboardId={2} panel={stored() as never} />));
    expect(field('metric-2')).not.toBeNull();
    expect(field('metric-3')).toBeNull();
    await setValue(field<HTMLSelectElement>('metric-2'), 'memory_percent');
    expect(field('metric-3')).not.toBeNull();
    expect(field<HTMLSelectElement>('metric-2').value).toBe('memory_percent');
    expect(await savedQuery()).toMatchObject({ metric: 'cpu_percent', metrics: ['memory_percent'] });
  });

  it('shifts later metrics up when an earlier one is cleared, and drops the key when none is left', async () => {
    await act(async () => root.render(<PanelModal isOpen onClose={() => {}} dashboardId={2} panel={stored(['memory_percent', 'disk_percent']) as never} />));
    expect(field<HTMLSelectElement>('metric-3').value).toBe('disk_percent');
    await setValue(field<HTMLSelectElement>('metric-2'), '');
    expect(field<HTMLSelectElement>('metric-2').value).toBe('disk_percent');
    expect(field<HTMLSelectElement>('metric-3').value).toBe('');
    expect(field('metric-4')).toBeNull();
    expect((await savedQuery()).metrics).toEqual(['disk_percent']);
    state.update.mockReset();
    await setValue(field<HTMLSelectElement>('metric-2'), '');
    expect(await savedQuery()).not.toHaveProperty('metrics');
  });
});
