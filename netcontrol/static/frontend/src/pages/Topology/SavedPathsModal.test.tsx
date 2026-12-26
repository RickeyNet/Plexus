// @vitest-environment jsdom
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, type LinkProps } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { PathComparison, SavedPath } from '@/api/savedPaths';

import { SavedPathsModal } from './SavedPathsModal';
import { TraceComparison } from './TraceComparison';

const state = vi.hoisted(() => ({
  auth: { role: 'admin', feature_access: [] as string[] } as Record<string, unknown>,
  list: null as unknown,
  runs: null as unknown,
}));

const query = (data: unknown) => ({ isPending: data == null, data: data ?? undefined, error: null, refetch: () => {} });
const mutation = () => ({ isPending: false, error: null, mutate: vi.fn(), mutateAsync: async () => ({}) });

// A static render has no history to follow a link into: its entry's state is shown as an attribute.
vi.mock('react-router', async (original) => ({
  ...(await original<typeof import('react-router')>()),
  Link: ({ to, state, children }: LinkProps) => <a href={String(to)} data-state={JSON.stringify(state)}>{children}</a>,
}));
vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children }: { title?: string; children: ReactNode }) => <div role="dialog"><h3>{title}</h3>{children}</div>,
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: async () => true, alert: async () => {} }),
}));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: state.auth }) }));
vi.mock('@/api/savedPaths', () => ({
  useSavedPaths: () => query(state.list),
  useSavedPathRuns: () => query(state.runs),
  useSavedPathRun: () => query(null),
  useSavedPathComparison: () => query(null),
  useRunSavedPath: () => mutation(),
  useAcceptSavedPath: () => mutation(),
  useDeleteSavedPath: () => mutation(),
  useCreateSavedPath: () => mutation(),
  useUpdateSavedPath: () => mutation(),
}));

const path: SavedPath = {
  id: 4,
  name: 'Users to web',
  source: '192.0.2.5',
  source_node: '',
  destination: '198.51.100.5',
  destination_node: '',
  destination_app: '',
  protocol: 'tcp',
  port: 443,
  source_user: '',
  scheduled: true,
  interval_seconds: 3600,
  alert_on_change: true,
  status: 'changed',
  verdict: 'blocked',
  summary: 'core-sw1 denies it.',
  last_run_at: '2026-01-02T03:04:00Z',
  last_changed_at: null,
  last_error: '',
  last_run_id: 2,
  expected_run_id: 1,
  created_by: 'admin',
};

const render = (selectedId: number | null = null) =>
  renderToStaticMarkup(
    <MemoryRouter>
      <SavedPathsModal selectedId={selectedId} onSelect={() => {}} onOpenMap={() => {}} onClose={() => {}} />
    </MemoryRouter>,
  );

beforeEach(() => {
  state.auth = { role: 'admin', feature_access: [] };
  state.list = { saved_paths: [path], available: true };
  state.runs = { runs: [] };
});

describe('SavedPathsModal', () => {
  it('lists the paths with their state and schedule', () => {
    const html = render();
    for (const text of ['Users to web', '192.0.2.5 → 198.51.100.5, tcp/443', 'Changed', 'Blocked', 'Every 1h, alerts on a change']) {
      expect(html).toContain(text);
    }
  });

  it('offers accepting a changed path, and nothing to change to a reader', () => {
    expect(render(4)).toContain('Accept as expected');
    state.auth = { role: 'user', feature_access: ['topology'] };
    const html = render(4);
    expect(html).toContain('The path is not as expected');
    for (const text of ['Accept as expected', 'Run now', 'Run as of this date', 'Delete']) expect(html).not.toContain(text);
  });

  it('opens a path on the map as the user it was saved with, whom the address does not name', () => {
    for (const source_user of ['Dana Reyes', '']) {
      state.list = { saved_paths: [{ ...path, source_user }], available: true };
      const box = document.createElement('div');
      box.innerHTML = render(4);
      const link = [...box.querySelectorAll('a')].find((a) => a.textContent === 'Open on map')!;
      expect(link.getAttribute('href')).toBe('/topology?trace_src=192.0.2.5&trace_dst=198.51.100.5&trace_traffic=tcp%2F443');
      expect(JSON.parse(link.dataset.state!)).toEqual({ traceUser: source_user });
    }
  });

  it('says so when a path is gone, when none are saved and when the user cannot have any', () => {
    expect(render(99)).toContain('does not exist');
    state.list = { saved_paths: [], available: true };
    expect(render()).toContain('No saved paths');
    state.list = { saved_paths: [], available: false };
    expect(render()).toContain('limited to selected inventory groups');
  });
});

describe('TraceComparison', () => {
  it('puts what each run had under its side of the hop', () => {
    const hop = { label: 'core-sw1', site: '', in: 'Vlan10', out: null, status: 'blocked' as const };
    const comparison: PathComparison = {
      changed: true,
      verdict_before: 'allowed',
      verdict_after: 'blocked',
      summary_before: 'Every rule allows it.',
      summary_after: 'core-sw1 denies it.',
      directions: [
        {
          name: 'request',
          verdict_before: 'allowed',
          verdict_after: 'blocked',
          hops_changed: true,
          paths_before: 2,
          paths_after: 1,
          rows: [
            {
              change: 'changed',
              before: { ...hop, status: 'ok' },
              after: hop,
              items: [{ change: 'added', stage: 'acl', where: 'NO-WEB', status: 'blocked', text: 'denies it' }],
            },
            { change: 'removed', before: { ...hop, label: 'srv-sw1' }, after: null, items: [] },
          ],
        },
      ],
    };
    const html = renderToStaticMarkup(<TraceComparison comparison={comparison} />);
    for (const text of ['The verdict or the hops differ', 'NO-WEB: denies it', 'srv-sw1', 'Removed', '2 before, 1 after']) {
      expect(html).toContain(text);
    }
  });
});
