import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { MacTracking } from './MacTracking';

const state = vi.hoisted(() => ({
  auth: { role: 'user', feature_access: [] as string[] } as Record<string, unknown>,
}));

const idle = { data: undefined, isPending: false, isError: false, error: null };

vi.mock('@tanstack/react-query', () => ({ useQueryClient: () => ({ invalidateQueries: () => {} }) }));
vi.mock('./MacWatchList', () => ({ MacWatchList: () => <p>the watch list</p> }));
vi.mock('./NewAddressRules', () => ({ NewAddressRules: () => <p>the rules</p> }));
vi.mock('./FreePorts', () => ({ FreePorts: () => <p>the free ports</p> }));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: state.auth }) }));
vi.mock('@/components/PageHelp', () => ({ PageHelp: () => null }));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: async () => true, alert: async () => {} }),
}));
vi.mock('@/api/networkTools', () => ({
  useAcknowledgeAllMacMoves: () => idle,
  useAcknowledgeMacMove: () => idle,
  useMacCollectionJob: () => idle,
  useMacHistory: () => idle,
  useMacMoveEventHistory: () => idle,
  useMacMoveEvents: () => idle,
  useMacMoveSummary: () => idle,
  useMacSearch: () => ({ ...idle, data: [] }),
  useMacTrackingByHost: () => idle,
  useMacTrackingStats: () => idle,
  useStartFleetMacCollection: () => ({ ...idle, mutate: () => {} }),
  useTriggerMacCollection: () => ({ ...idle, mutateAsync: async () => ({}) }),
}));

const render = (url = '/network-tools/mac') =>
  renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <MacTracking />
    </MemoryRouter>,
  );

describe('MacTracking links', () => {
  it('opens the search of an address and a tab from the URL', () => {
    expect(render('/network-tools/mac?mac=00%3A00%3A5e%3A00%3A53%3A01')).toContain('value="00:00:5e:00:53:01"');
    expect(render('/network-tools/mac?view=new')).toContain('the rules');
    expect(render('/network-tools/mac?view=ports')).toContain('the free ports');
    expect(render('/network-tools/mac?view=other')).toContain('id="mac-tracking-search"');
  });
});

describe('MacTracking Collect Now', () => {
  beforeEach(() => {
    state.auth = { role: 'user', feature_access: ['mac-tracking', 'inventory'] };
  });

  it('is hidden from a user without inventory.write, whose hint names who can collect', () => {
    const html = render();
    expect(html).not.toContain('>Collect Now</button>');
    expect(html).toContain('A user who may change the inventory gathers them');
  });

  it('shows for a user holding inventory.write', () => {
    state.auth = { role: 'user', feature_access: ['mac-tracking', 'inventory', 'inventory.write'] };
    expect(render()).toContain('>Collect Now</button>');
  });

  it('is hidden when the user may only read their inventory groups', () => {
    state.auth = {
      role: 'user',
      feature_access: ['mac-tracking', 'inventory', 'inventory.write'],
      object_scope: { read_only: true },
    };
    expect(render()).not.toContain('>Collect Now</button>');
  });

  it('shows for an admin', () => {
    state.auth = { role: 'admin', feature_access: [] };
    expect(render()).toContain('>Collect Now</button>');
  });
});
