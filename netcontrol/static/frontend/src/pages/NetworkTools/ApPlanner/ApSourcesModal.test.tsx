import type { ButtonHTMLAttributes, ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { GeoApSource } from '@/api/floorPlan';
import type { ConfirmOptions } from '@/components/DialogProvider-context';

import { ApSourcesModal } from './ApSourcesModal';

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & { busy: boolean; busyLabel?: string };

const state = vi.hoisted(() => ({
  buttons: [] as ButtonProps[],
  confirm: vi.fn(async (_opts: unknown) => true),
  update: vi.fn(async (_vars: unknown) => ({})),
  remove: vi.fn(async (_id: unknown) => undefined),
  sync: vi.fn(async (_id: unknown) => ({ job_id: 'job-9' })),
}));

// Rendered without a DOM: the real Modal portals into document.body, and the
// BusyButton mock keeps each button's props so a test can press it.
vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children }: { title: string; children: ReactNode }) => (
    <div role="dialog" aria-label={title}>
      {children}
    </div>
  ),
}));
vi.mock('@/components/BusyButton', () => ({
  BusyButton: (props: ButtonProps) => {
    state.buttons.push(props);
    const { busy: _busy, busyLabel: _busyLabel, children, ...rest } = props;
    return <button {...rest}>{children}</button>;
  },
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: state.confirm, alert: async () => {} }),
}));
vi.mock('@/api/apPlanner', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/apPlanner')>()),
  useUpdateApSource: () => ({ mutateAsync: state.update, isPending: false }),
  useDeleteApSource: () => ({ mutateAsync: state.remove, isPending: false }),
  useSyncApSource: () => ({ mutateAsync: state.sync, isPending: false }),
}));

const LINK: GeoApSource = {
  id: 11,
  org_ref: 1,
  org_name: 'Example Org',
  network_id: 'L_100',
  network_name: 'Branch North',
  fallback_floor_id: 5,
  read_radios: false,
  auto_sync: true,
  last_synced_at: '2026-12-01T10:00:00',
  last_status: 'partial',
  last_message: 'RF profile of AP-Yard-01 not readable',
};
const FLOORS = [
  { id: 4, name: 'Level 1' },
  { id: 5, name: 'Level 2' },
];

function render(canWrite = true, extra: Partial<Parameters<typeof ApSourcesModal>[0]> = {}) {
  return renderToStaticMarkup(
    <ApSourcesModal links={[LINK]} floors={FLOORS} canWrite={canWrite} onClose={() => {}} onSyncStarted={() => {}} {...extra} />,
  );
}

function press(label: string) {
  const button = state.buttons.find((b) => b.children === label);
  if (!button) throw new Error(`No button ${label}`);
  (button.onClick as () => void)();
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

beforeEach(() => {
  state.buttons = [];
  for (const fn of [state.confirm, state.update, state.remove, state.sync]) fn.mockClear();
});

describe('ApSourcesModal', () => {
  it('lists each linked network with its last sync and its settings', () => {
    const html = render();
    expect(html).toContain('aria-label="Meraki sync"');
    expect(html).toContain('Branch North');
    expect(html).toContain('Example Org');
    expect(html).toContain('Last synced');
    expect(html).toContain('Completed with warnings');
    expect(html).toContain('RF profile of AP-Yard-01 not readable');
    expect(html).toMatch(/<input type="checkbox" role="switch" checked=""\/>Auto-sync after each collection/);
    expect(html).toContain('<option value="5" selected="">Level 2</option>');
    expect(html).toContain('Automatic (the site&#x27;s first floor)');
    expect(html).toMatch(/<input type="checkbox"\/>Read radio channel and power/);
  });

  it('syncs a link now and hands the job to the page', async () => {
    const onSyncStarted = vi.fn();
    render(true, { onSyncStarted });
    press('Sync now');
    await flush();
    expect(state.sync).toHaveBeenCalledWith(11);
    expect(onSyncStarted).toHaveBeenCalledWith('job-9');
  });

  it('unlinks after a confirmation that names the network and says the floors and APs stay', async () => {
    render();
    press('Unlink');
    await flush();
    const opts = state.confirm.mock.calls[0][0] as ConfirmOptions;
    expect(opts.title).toBe('Unlink Branch North');
    expect(String(opts.message)).toContain('Its floors and APs stay');
    expect(state.remove).toHaveBeenCalledWith(11);
  });

  it('keeps the link when the confirmation is declined', async () => {
    state.confirm.mockImplementationOnce(async () => false);
    render();
    press('Unlink');
    await flush();
    expect(state.remove).not.toHaveBeenCalled();
  });

  it('shows a read-only user the settings without controls', () => {
    const html = render(false);
    expect(html).not.toContain('Sync now');
    expect(html).not.toContain('Unlink');
    expect(html).not.toContain('role="switch"');
    expect(html).toMatch(/Auto-sync after each collection<\/dt><dd[^>]*>On</);
    expect(html).toMatch(/Floor for APs without a Meraki floor plan<\/dt><dd[^>]*>Level 2</);
  });

  it('asks which network to sync when Sync could not tell', () => {
    expect(render(true, { pick: true })).toContain('Choose the one to sync');
  });
});
