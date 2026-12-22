import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { OrgSite } from '@/api/organization';

import { SitesTab } from './SitesTab';
import { linkedSiteId, selectedSiteId } from './siteSelection';

const state = vi.hoisted(() => ({ sites: [] as unknown[] }));

vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: { role: 'viewer' } }) }));
vi.mock('@/api/organization', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/organization')>()),
  useDeleteSite: () => ({ mutateAsync: async () => {} }),
  useOrgSites: () => ({ data: state.sites, isError: false, isPending: false, isFetching: false, error: null, refetch: () => {} }),
}));
vi.mock('@/components/ChangelogPanel', () => ({ ChangelogPanel: ({ objectId }: { objectId: number }) => <i>changes-{objectId}</i> }));
vi.mock('@/components/useConfirmDelete', () => ({ useConfirmDelete: () => async () => false }));
vi.mock('@/components/ExportTemplatesMenu', () => ({ ExportTemplatesMenu: () => null }));

function site(id: number): OrgSite {
  return { id, name: `site-${id}`, status: 'active' } as OrgSite;
}

function render(search: string): string {
  state.sites = [site(1), site(2), site(3)];
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[`/organization/sites${search}`]}>
      <SitesTab />
    </MemoryRouter>,
  );
}

const count = (html: string, needle: string) => html.split(needle).length - 1;

describe('SitesTab linked site', () => {
  it('selects the site named by ?site= and shows its changes', () => {
    const html = render('?site=2');
    expect(count(html, 'aria-current="true"')).toBe(1);
    expect(html).toContain('changes-2');
    expect(html).not.toContain('changes-1');
  });

  it.each(['', '?site=', '?site=abc', '?site=-3', '?site=1.5', '?site=99'])('selects nothing for %j', (search) => {
    const html = render(search);
    expect(count(html, 'aria-current="true"')).toBe(0);
    expect(html).not.toContain('changes-');
  });
});

describe('site selection', () => {
  it('parses only positive whole numbers', () => {
    expect([linkedSiteId('4'), linkedSiteId(null), linkedSiteId('x'), linkedSiteId('0')]).toEqual([4, null, null, null]);
  });

  it('follows ?site= when it changes while mounted, but keeps a row click made under the same value', () => {
    expect(selectedSiteId(2, null)).toBe(2);
    const clicked = { linked: 2, id: 3 };
    expect(selectedSiteId(2, clicked)).toBe(3);
    expect(selectedSiteId(1, clicked)).toBe(1);
    expect(selectedSiteId(null, clicked)).toBeNull();
    expect(selectedSiteId(null, { linked: null, id: 3 })).toBe(3);
  });
});
