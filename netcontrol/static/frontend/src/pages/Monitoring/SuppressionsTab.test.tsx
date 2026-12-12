// The suppression form, rendered without a DOM: its Metric list names every
// interface alert a suppression can match, so none of them needs "All Metrics".
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import { INTERFACE_METRIC_OPTIONS } from './interfaceRules';
import { CreateSuppressionModal } from './SuppressionsTab';

const query = (data: unknown) => ({ isPending: false, data, error: null });

// The real Modal portals into document.body, which the node test environment
// has none of; render it in place.
vi.mock('@/components/Modal', () => ({
  Modal: ({ isOpen, children }: { isOpen: boolean; children: ReactNode }) => (isOpen ? <div>{children}</div> : null),
}));
vi.mock('@/api/inventory', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/inventory')>()),
  useInventoryGroupsFull: () => query([]),
  useHostOptions: () => query([]),
}));
vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useCreateSuppression: () => ({ isPending: false, mutate: () => {} }),
}));

/** The values of the Metric select, in order, and the label of each. */
function metricOptions(): Map<string, string> {
  const html = renderToStaticMarkup(<CreateSuppressionModal isOpen onClose={() => {}} />);
  const select = /<select[^>]*-metric"[^>]*>(.*?)<\/select>/s.exec(html)?.[1] ?? '';
  return new Map([...select.matchAll(/<option value="([^"]*)"[^>]*>([^<]*)<\/option>/g)].map((m) => [m[1], m[2]]));
}

describe('CreateSuppressionModal metric list', () => {
  it('offers the three kinds of interface alert', () => {
    const options = metricOptions();
    expect(options.get('interface_down')).toBe('Interfaces Down (count per device)');
    expect(options.get('interface_critical_down')).toBe('Critical Interface Down');
    for (const m of INTERFACE_METRIC_OPTIONS) expect(options.get(m.value)).toBe(m.label);
  });

  it('keeps All Metrics first and lists no metric twice', () => {
    const html = renderToStaticMarkup(<CreateSuppressionModal isOpen onClose={() => {}} />);
    const select = /<select[^>]*-metric"[^>]*>(.*?)<\/select>/s.exec(html)?.[1] ?? '';
    const values = [...select.matchAll(/<option value="([^"]*)"/g)].map((m) => m[1]);
    expect(values[0]).toBe('');
    expect(new Set(values).size).toBe(values.length);
    expect(select).toContain('<optgroup label="Per-interface alert rules">');
  });
});
