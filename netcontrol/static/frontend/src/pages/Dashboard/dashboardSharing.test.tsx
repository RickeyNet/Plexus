// Sharing a custom dashboard, rendered without a DOM with invented data: a
// viewer gets no control that changes it, its owner does.
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { CustomDashboard } from '@/api/dashboard';

import { CustomDashboards } from './CustomDashboards';
import { DashboardViewer } from './DashboardViewer';
import { sharingNote } from './helpers';
import { ShareDashboardModal } from './ShareDashboardModal';

const state = vi.hoisted(() => ({
  dashboard: {} as unknown,
  groups: [] as { id: number; name: string }[],
}));

vi.mock('@/api/dashboard', async (importOriginal) => {
  const idle = () => ({ isPending: false, error: null, mutate: vi.fn() });
  return {
    ...(await importOriginal<typeof import('@/api/dashboard')>()),
    useCustomDashboards: () => ({ data: [state.dashboard], isPending: false, error: null }),
    useCustomDashboard: () => ({ data: state.dashboard, isPending: false, error: null }),
    useDashboardShareOptions: () => ({ data: { groups: state.groups }, isError: false }),
    useShareDashboard: idle,
    useImportDashboard: idle,
    useDeleteCustomDashboard: idle,
    useDeletePanel: idle,
    useCreatePanel: idle,
    useUpdatePanel: idle,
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
vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children, footer }: { title: string; children: ReactNode; footer: ReactNode }) => (
    <div>{title}{children}{footer}</div>
  ),
}));

const OWN: CustomDashboard = {
  id: 4, name: 'Core board', owner: 'alex', panels: [], can_edit: true, shared_with: { roles: [], groups: [] },
};
const SHARED: CustomDashboard = { id: 4, name: 'Core board', owner: 'alex', panels: [], can_edit: false };

const viewer = () => renderToStaticMarkup(
  <MemoryRouter initialEntries={['/dashboards/4']}>
    <Routes><Route path="/dashboards/:id" element={<DashboardViewer />} /></Routes>
  </MemoryRouter>,
);
const list = () => renderToStaticMarkup(<MemoryRouter><CustomDashboards /></MemoryRouter>);

beforeEach(() => {
  state.dashboard = OWN;
  state.groups = [];
});

describe('a custom dashboard', () => {
  it('offers its owner Share, Edit and Delete', () => {
    expect(viewer()).toContain('>Share</button>');
    expect(viewer()).toContain('>Edit</button>');
    expect(list()).toContain('Delete dashboard Core board');
  });

  it('offers Export to everyone who may open it, and Import on the list', () => {
    expect(viewer()).toContain('>Export</button>');
    expect(list()).toContain('>Import</button>');
    state.dashboard = SHARED;
    expect(viewer()).toContain('>Export</button>');
  });

  it('is view only for someone it is shared with, and names its owner', () => {
    state.dashboard = SHARED;
    const page = viewer();
    expect(page).not.toContain('>Share</button>');
    expect(page).not.toContain('>Edit</button>');
    expect(page).toContain('Shared by alex (view only)');
    expect(page).toContain('Its owner has not added a panel.');
    expect(list()).not.toContain('Delete dashboard');
    expect(list()).toContain('Shared by alex (view only)');
  });

  it('says when it is shared, and nothing when it is private', () => {
    expect(sharingNote(OWN)).toBe('');
    expect(sharingNote({ ...OWN, shared_with: { roles: ['admin'], groups: [] } })).toBe('');
    expect(sharingNote({ ...OWN, shared_with: { roles: ['user'], groups: [] } })).toBe('Shared with other users');
    expect(sharingNote({ ...OWN, shared_with: { roles: [], groups: [3] } })).toBe('Shared with other users');
    expect(sharingNote({ ...SHARED, owner: '' })).toBe('Shared by an admin (view only)');
  });
});

describe('ShareDashboardModal', () => {
  it('ticks what is stored and lists a deleted group so it can be dropped', () => {
    state.groups = [{ id: 3, name: 'NOC' }, { id: 5, name: 'Field' }];
    const html = renderToStaticMarkup(
      <ShareDashboardModal dashboard={{ ...OWN, shared_with: { roles: [], groups: [3, 9] } }} onClose={vi.fn()} />,
    );
    expect(html).toMatch(/<input type="checkbox" checked=""\/><span>Access group: NOC/);
    expect(html).toMatch(/<input type="checkbox"\/><span>Access group: Field/);
    expect(html).toMatch(/<input type="checkbox"\/><span>Every user/);
    expect(html).toContain('Deleted access group (id 9)');
  });
});
