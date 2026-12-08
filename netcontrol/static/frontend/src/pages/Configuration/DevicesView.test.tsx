import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { ConfigBackup, ConfigBackupSearchParams, ConfigBackupSearchPayload } from '@/api/configuration';

import { ConfigViewer } from './ConfigViewer';
import { DevicesView } from './DevicesView';

// Invented devices and configs only.
const state = vi.hoisted(() => ({
  latest: [] as ConfigBackup[],
  found: undefined as ConfigBackupSearchPayload | undefined,
  searches: [] as (ConfigBackupSearchParams | null)[],
}));

const query = (data: unknown) => ({ isError: false, isPending: false, isFetching: false, data, error: null, refetch: () => {} });

vi.mock('@/api/configuration', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/configuration')>()),
  useLatestConfigBackupsPerHost: () => query(state.latest),
  useConfigBackupSearch: (search: ConfigBackupSearchParams | null) => {
    state.searches.push(search);
    return query(state.found);
  },
}));

function render(path: string, filter = ''): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[path]}>
      <DevicesView filter={filter} onView={() => {}} />
    </MemoryRouter>,
  );
}

const OK: ConfigBackup = {
  id: 7,
  host_id: 1,
  hostname: 'edge-sw1',
  ip_address: '192.0.2.10',
  status: 'success',
  captured_at: '2026-01-02 10:00:00',
  config_length: 2048,
  last_success_id: 7,
  last_success_at: '2026-01-02 10:00:00',
};
const NEVER: ConfigBackup = {
  id: 8,
  host_id: 2,
  hostname: 'edge-sw2',
  ip_address: '198.51.100.20',
  status: 'error',
  captured_at: '2026-01-02 11:00:00',
  error_message: 'timed out',
  last_success_id: null,
};

beforeEach(() => {
  state.latest = [OK, NEVER];
  state.found = undefined;
  state.searches = [];
});

describe('Devices view', () => {
  it('lists every device and opens the newest good config, with no search run', () => {
    const html = render('/configuration/backups');
    expect(html).toContain('edge-sw1');
    expect(html).toContain('edge-sw2');
    expect(html).toContain('Failed');
    // edge-sw2 has never been backed up: nothing to view.
    const buttons = html.match(/<button[^>]*>View config<\/button>/g) ?? [];
    expect(buttons).toHaveLength(2);
    expect(buttons[0]).not.toContain('disabled');
    expect(buttons[1]).toContain('disabled');
    expect(state.searches).toEqual([]);
  });

  it('filters the devices by name or address', () => {
    const html = render('/configuration/backups', '198.51');
    expect(html).not.toContain('edge-sw1');
    expect(html).toContain('edge-sw2');
  });

  it('searches the newest configs from the URL and lists each device’s matching lines', () => {
    state.found = {
      has_more: false,
      results: [
        {
          backup_id: 7,
          hostname: 'edge-sw1',
          ip_address: '192.0.2.10',
          captured_at: '2026-01-02 10:00:00',
          match_count: 11,
          matched_in: 'running',
          matches: [
            { line_number: 12, line: 'snmp-server community example-ro RO' },
            { line_number: 13, line: 'snmp-server location lab' },
          ],
        },
      ],
    };
    const html = render('/configuration/backups?q=snmp-server&mode=substring');
    expect(state.searches[0]).toMatchObject({ query: 'snmp-server', mode: 'substring', latestOnly: true });
    expect(html).toContain('1 device match');
    expect(html).toContain('11 matching lines');
    expect(html).toContain('<mark>snmp-server</mark> community example-ro RO');
    expect(html).toContain('data-line="13"');
    expect(html).toContain('View all 11 matching lines');
    expect(html).toContain('Clear search');
    expect(html).not.toContain('edge-sw2');
  });

  it('says so when no config matches', () => {
    state.found = { results: [] };
    expect(render('/configuration/backups?q=telnet')).toContain('No device config matches.');
  });
});

describe('Config viewer', () => {
  const TEXT = 'hostname edge-sw1\nsnmp-server community example-ro RO\ninterface Gi1/0/1\nsnmp-server location lab';

  it('numbers every line and highlights the search, starting at the first match', () => {
    const html = renderToStaticMarkup(
      <ConfigViewer text={TEXT} initialSearch={{ query: 'snmp-server', mode: 'substring' }} />,
    );
    expect(html).toContain('1 of 2 matching lines');
    expect(html).toContain('class="config-line config-line-hit config-line-current" data-line="2"');
    expect(html).toContain('class="config-line config-line-hit" data-line="4"');
    expect(html).toContain('class="config-line" data-line="3"');
    expect(html).toContain('<mark>snmp-server</mark> location lab');
  });

  it('shows the whole config from the top with nothing searched', () => {
    const html = renderToStaticMarkup(<ConfigViewer text={TEXT} />);
    expect(html).not.toContain('config-line-hit');
    expect(html).not.toContain('<mark>');
    expect(html).toContain('data-line="1"');
    expect(html).toContain('<button type="button" class="btn btn-sm btn-secondary" disabled="">Next</button>');
  });

  it('reports an invalid regex and a search with no match', () => {
    expect(
      renderToStaticMarkup(<ConfigViewer text={TEXT} initialSearch={{ query: '(bad', mode: 'regex' }} />),
    ).toContain('Not a valid pattern');
    expect(
      renderToStaticMarkup(<ConfigViewer text={TEXT} initialSearch={{ query: 'telnet', mode: 'substring' }} />),
    ).toContain('No matching lines');
  });
});
