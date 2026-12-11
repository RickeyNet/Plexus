import type { ReactElement, ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { MerakiFloorSource, MerakiImportJob } from '@/api/apPlanner';

import { MerakiImportModal } from './MerakiImportModal';

const state = vi.hoisted(() => ({
  sources: undefined as unknown,
  job: undefined as unknown,
  footer: null as ReactNode,
  submit: null as null | (() => void),
  start: vi.fn(async (_body: unknown) => ({ job_id: 'job-1' })),
}));

function query<T>(data: T) {
  return { data, isPending: data === undefined, isError: false, isFetching: false, error: null, refetch: () => {} };
}

// The real Modal portals into document.body; render it in place and keep its footer.
vi.mock('@/components/Modal', () => ({
  Modal: ({ children, footer }: { children: ReactNode; footer?: ReactNode }) => {
    state.footer = footer;
    return (
      <div role="dialog">
        {children}
        <div className="modal-footer">{footer}</div>
      </div>
    );
  },
}));
vi.mock('@/components/ModalForm', () => ({
  ModalForm: ({ onSubmit, children }: { onSubmit: () => void; children: ReactNode }) => {
    state.submit = onSubmit;
    return <form>{children}</form>;
  },
}));
vi.mock('@/api/apPlanner', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/apPlanner')>()),
  useMerakiFloorNetworks: () => query(state.sources),
  useMerakiImportJob: (jobId: string | null) => query(jobId === null ? undefined : state.job),
  useStartMerakiImport: () => ({ mutateAsync: state.start, isPending: false }),
}));
vi.mock('@/api/floorPlan', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/floorPlan')>()),
  useGeoSites: () => query([{ id: 2, name: 'Branch North' }]),
  useGeoSite: (id: number | null) =>
    query(id === null ? undefined : { id, name: 'Branch North', floors: [{ id: 9, site_id: id, name: 'Ground' }] }),
}));

const SOURCES: MerakiFloorSource[] = [
  {
    org_ref: 1,
    org_name: 'Example Org',
    snapshot_at: '2026-12-01T10:00:00',
    networks: [
      { id: 'L_100', name: 'HQ', ap_count: 30 },
      { id: 'L_101', name: 'Branch North', ap_count: 1 },
    ],
  },
];

const DONE: MerakiImportJob = {
  job_id: 'job-1',
  status: 'completed',
  progress: { phase: 'access points', done: 31, total: 31 },
  result: {
    site_id: 2,
    site_name: 'Branch North',
    floors: [
      { floor_id: 9, name: 'Ground', created: false, image: true },
      { floor_id: 10, name: 'Level 1', created: true, image: false },
    ],
    aps_placed: 27,
    aps_unplaced: 2,
    aps_kept: 1,
    aps_unassigned: ['AP-Yard-01'],
    radios_read: 30,
    warnings: ['RF profile of AP-Yard-01 not readable'],
  },
};

function render(props: Partial<Parameters<typeof MerakiImportModal>[0]> = {}) {
  return renderToStaticMarkup(
    <MemoryRouter>
      <MerakiImportModal onClose={() => {}} onImported={() => {}} {...props} />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  state.sources = SOURCES;
  state.job = undefined;
  state.footer = null;
  state.submit = null;
  state.start.mockClear();
});

describe('MerakiImportModal', () => {
  it('lists the sources with their collection time and the networks with their AP counts', () => {
    const html = render();
    expect(html).toMatch(/Example Org \(collected [^)]+\)/);
    expect(html).toContain('HQ · 30 APs');
    expect(html).toContain('Branch North · 1 AP');
    expect(html).toContain('<option value="" selected="">Automatic</option>');
    expect(html).toContain('The site this network was imported into before, else the site named like the network');
    expect(html).toMatch(/<input type="checkbox" checked=""\/>Read radio channel and power/);
    expect(html).toContain('Three Meraki API calls for the whole organization and up to two for the network. Each of the three that Meraki refuses takes a call per AP instead');
    expect(html).toMatch(/<input type="checkbox" checked=""\/>Keep in sync after each collection/);
    expect(html).toContain('<option value="" selected="">Automatic (the site&#x27;s first floor)</option>');
    expect(html).toContain('>Start import</button>');
  });

  it('starts the import with the chosen source, network and options', async () => {
    render();
    state.submit?.();
    await Promise.resolve();
    expect(state.start).toHaveBeenCalledWith({
      org_ref: 1,
      network_id: 'L_100',
      site_id: null,
      fallback_floor_id: null,
      read_radios: true,
      auto_sync: true,
    });
  });

  it("preselects the floor's own network ahead of the one named like the site (Sync after an unlink)", () => {
    const html = render({ siteId: 2, preferNetwork: { org_ref: 1, network_id: 'L_100' }, preferNetworkName: 'Branch North' });
    expect(html).toContain('<option value="L_100" selected="">');
    expect(html).not.toContain('<option value="L_101" selected="">');
  });

  it('preselects the site and the network named like it (Sync of a site never imported here)', async () => {
    const html = render({ siteId: 2, preferNetworkName: 'Branch North' });
    expect(html).toContain('<option value="L_101" selected="">');
    expect(html).toContain('<option value="2" selected="">Branch North</option>');
    expect(html).toContain('<option value="9">Ground</option>');
    expect(html).not.toContain('imported into before');
    state.submit?.();
    await Promise.resolve();
    expect(state.start).toHaveBeenCalledWith(expect.objectContaining({ network_id: 'L_101', site_id: 2 }));
  });

  it('points to Sources when there is no Meraki source', () => {
    state.sources = [];
    const html = render();
    expect(html).toContain('No Meraki source yet');
    expect(html).toContain('href="/topology?sources=1"');
    expect(html).not.toContain('Start import');
  });

  it('follows a running import, its phase in words', () => {
    state.job = { job_id: 'job-1', status: 'running', progress: { phase: 'reading radios', done: 12, total: 30 } };
    const html = render({ jobId: 'job-1' });
    expect(html).toContain('Reading radios');
    expect(html).toContain('12 of 30');
    state.job = { job_id: 'job-1', status: 'running', progress: { phase: 'access points', done: 3, total: 9 } };
    expect(render({ jobId: 'job-1' })).toContain('Placing access points');
    state.job = { job_id: 'job-1', status: 'running', progress: { phase: 'starting', done: 0, total: 0 } };
    expect(render({ jobId: 'job-1' })).toMatch(/<div>Starting<\/div>/);
    expect(html).toContain('role="progressbar"');
    expect(html).toContain('>Close</button>');
  });

  it('sums up a completed import, then selects it', () => {
    state.job = DONE;
    const onImported = vi.fn();
    const onClose = vi.fn();
    const html = render({ jobId: 'job-1', onImported, onClose });
    expect(html).toContain('Imported');
    expect(html).toMatch(/Site<\/dt><dd[^>]*>Branch North</);
    expect(html).toContain('Ground <span class="text-muted">(updated, with image)</span>');
    expect(html).toContain('Level 1 <span class="text-muted">(created, no image)</span>');
    expect(html).toMatch(/APs placed<\/dt><dd[^>]*>27</);
    expect(html).toMatch(/Positions kept \(moved by hand\)<\/dt><dd[^>]*>1</);
    expect(html).not.toContain('New APs');
    expect(html).toContain('Not on any floor (1)');
    expect(html).toContain('AP-Yard-01');
    expect(html).toContain('RF profile of AP-Yard-01 not readable');

    const done = state.footer as ReactElement<{ onClick: () => void; children: ReactNode }>;
    expect(done.props.children).toBe('Done');
    done.props.onClick();
    expect(onImported).toHaveBeenCalledWith(DONE.result);
    expect(onClose).toHaveBeenCalled();
  });

  it('counts the APs a re-import added, marked New', () => {
    state.job = { ...DONE, result: { ...DONE.result!, aps_added: 2, reimport: true } };
    const html = render({ jobId: 'job-1' });
    expect(html).toMatch(/New APs<\/dt><dd[^>]*><span>2 <span class="text-muted">\(marked New: they need a location\)/);
  });

  it('says a first import marks none of its APs New', () => {
    state.job = { ...DONE, result: { ...DONE.result!, aps_added: 9, reimport: false } };
    const html = render({ jobId: 'job-1' });
    expect(html).toContain('(first import of this network: none is marked New)');
    expect(html).not.toContain('they need a location');
  });

  it('shows why an import failed', () => {
    state.job = { job_id: 'job-1', status: 'failed', progress: { phase: '', done: 0, total: 0 }, error: 'Meraki refused the API key' };
    const html = render({ jobId: 'job-1' });
    expect(html).toContain('The import failed');
    expect(html).toContain('Meraki refused the API key');
  });
});
