// Wall mode, rendered without a DOM with invented data: the wall is drawn on
// <body> (outside the page's own stacking context, so the sidebar cannot paint
// over it), replaces the normal header, and keeps loading and failing states inside it.
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { CustomDashboard } from '@/api/dashboard';

import { DashboardViewer } from './DashboardViewer';

const state = vi.hoisted(() => ({
  query: {} as unknown,
  active: true,
  body: { tag: 'body' },
  portalled: [] as unknown[],
  editFirst: false,
  falseSeen: 0,
  editing: [] as unknown[],
}));

// editMode is the first useState(false) of the viewer: force it on for one test.
vi.mock('react', async (importOriginal) => {
  const real = await importOriginal<typeof import('react')>();
  return {
    ...real,
    useState: (init: unknown) => {
      if (state.editFirst && init === false && state.falseSeen++ === 0) return [true, vi.fn()];
      return real.useState(init as never);
    },
  };
});
vi.mock('./Panel', () => ({
  Panel: ({ editing }: { editing: boolean }) => {
    state.editing.push(editing);
    return null;
  },
}));

vi.mock('react-dom', async (importOriginal) => ({
  ...(await importOriginal<typeof import('react-dom')>()),
  createPortal: (children: ReactNode, container: unknown) => {
    state.portalled.push(container);
    return children;
  },
}));
vi.mock('@/api/dashboard', async (importOriginal) => {
  const idle = () => ({ isPending: false, error: null, mutate: vi.fn() });
  return {
    ...(await importOriginal<typeof import('@/api/dashboard')>()),
    useCustomDashboards: () => ({ data: [{ id: 4 }, { id: 5 }], isPending: false, error: null }),
    useCustomDashboard: () => state.query,
    useDeleteCustomDashboard: idle,
    useDeletePanel: idle,
  };
});
vi.mock('@/api/inventory', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/inventory')>()),
  useInventoryGroups: () => ({ data: [] }),
}));
vi.mock('@/components/DialogProvider-context', () => ({ useDialogs: () => ({ confirm: vi.fn(), alert: vi.fn() }) }));
vi.mock('@/components/PageHeader', () => ({
  PageHeader: ({ title, children }: { title: string; children?: ReactNode }) => <header>{title}{children}</header>,
}));
vi.mock('@/lib/timeRange-context', () => ({ useTimeRange: () => ({ range: '6h' }) }));
vi.mock('./PanelModal', () => ({ PanelModal: () => null }));
vi.mock('./ShareDashboardModal', () => ({ ShareDashboardModal: () => null }));
vi.mock('./wall', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./wall')>()),
  useDashboardWall: () => ({
    active: state.active, seconds: 0, setSeconds: vi.fn(), enter: vi.fn(), exit: vi.fn(),
  }),
}));

const BOARD: CustomDashboard = { id: 4, name: 'Core board', owner: 'alex', panels: [], can_edit: true };

const viewer = () => renderToStaticMarkup(
  <MemoryRouter initialEntries={['/dashboards/4']}>
    <Routes><Route path="/dashboards/:id" element={<DashboardViewer />} /></Routes>
  </MemoryRouter>,
);

beforeEach(() => {
  vi.stubGlobal('document', { body: state.body });
  state.active = true;
  state.portalled = [];
  state.editFirst = false;
  state.falseSeen = 0;
  state.editing = [];
  state.query = { data: BOARD, isPending: false, error: null };
});

describe('wall mode', () => {
  it('draws the dashboard on body, with Exit wall and no normal header', () => {
    const page = viewer();
    expect(page).toContain('class="dashboard-wall"');
    expect(page).toContain('Core board');
    expect(page).toContain('Exit wall');
    expect(page).toContain('Rotate dashboards');
    expect(page).not.toContain('<header>');
    expect(state.portalled).toEqual([state.body]);
  });

  it('keeps a loading dashboard inside the wall', () => {
    state.query = { data: undefined, isPending: true, error: null };
    const page = viewer();
    expect(page).toContain('class="dashboard-wall"');
    expect(page).toContain('Exit wall');
    expect(page).not.toContain('<header>');
    expect(state.portalled).toEqual([state.body]);
  });

  it('keeps a failed dashboard inside the wall, with Exit wall and no Back link', () => {
    state.query = { data: undefined, isPending: false, error: new Error('gone') };
    const page = viewer();
    expect(page).toContain('class="dashboard-wall"');
    expect(page).toContain('Failed to load dashboard');
    expect(page).toContain('Exit wall');
    expect(page).not.toContain('Back to Dashboards');
    expect(state.portalled).toEqual([state.body]);
  });

  it('shows the normal page, with a Wall button, when the wall is off', () => {
    state.active = false;
    const page = viewer();
    expect(page).toContain('<header>');
    expect(page).toContain('>Wall</button>');
    expect(page).not.toContain('dashboard-wall');
    expect(state.portalled).toEqual([]);
  });

  it('draws panels without Edit and Delete in the wall, even when edit mode was left on', () => {
    state.query = { data: { ...BOARD, panels: [{ id: 9, title: 'CPU' }] }, isPending: false, error: null };
    state.editFirst = true;
    viewer();
    expect(state.editing).toEqual([false]);

    state.active = false;
    state.falseSeen = 0;
    state.editing = [];
    viewer();
    expect(state.editing).toEqual([true]);
  });
});
