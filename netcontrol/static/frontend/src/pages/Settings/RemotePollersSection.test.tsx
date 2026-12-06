import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { RemotePoller, RemotePollerList } from '@/api/remotePollers';
import {
  TOKEN_FILE_COMMAND,
  agentCommands,
  failoverOptions,
  failoverValue,
  groupPolledByValue,
  parseFailover,
  parsePolledBy,
  polledByOptions,
  polledByText,
  polledByValue,
  validatePollerName,
} from '@/lib/remotePollers';

import { PollerTokenModal, RemotePollersSection } from './RemotePollersSection';

vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children, footer }: { title?: string; children: ReactNode; footer?: ReactNode }) => (
    <div role="dialog">
      <h3>{title}</h3>
      {children}
      <div className="modal-footer">{footer}</div>
    </div>
  ),
}));

vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: async () => true, alert: async () => undefined }),
}));

const POLLER: RemotePoller = {
  id: 3,
  name: 'North campus',
  description: 'Building N',
  enabled: true,
  state: 'offline',
  token_prefix: 'plx_poller_abc123',
  created_by: 'admin',
  created_at: '2026-11-01T10:00:00Z',
  token_rotated_at: null,
  last_seen_at: '2026-11-30T09:00:00Z',
  agent_version: '9.9.0',
  last_address: '198.51.100.7',
  last_counts: { polled: 4 },
  last_error: '',
  host_count: 4,
  failover_policy: 'central',
  backup_poller_id: null,
  failover: null,
};

function render(list: RemotePollerList | undefined): string {
  const client = new QueryClient();
  if (list) client.setQueryData(['admin', 'remote-pollers'], list);
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <MemoryRouter><RemotePollersSection /></MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('remote poller helpers', () => {
  it('maps the Polled by value to the API and back', () => {
    expect(polledByValue('poller', 4)).toBe('poller:4');
    expect(polledByValue('central', null)).toBe('central');
    expect(polledByValue('inherit', null)).toBe('inherit');
    expect(groupPolledByValue(null)).toBe('central');
    expect(groupPolledByValue(9)).toBe('poller:9');
    expect(parsePolledBy('poller:12')).toEqual({ mode: 'poller', poller_id: 12 });
    expect(parsePolledBy('inherit')).toEqual({ mode: 'inherit', poller_id: null });
    expect(parsePolledBy('central')).toEqual({ mode: 'central', poller_id: null });
  });

  it('lists the options of a host and of a group', () => {
    const choices = [
      { id: 1, name: 'North', enabled: true },
      { id: 2, name: 'South', enabled: false },
    ];
    expect(polledByOptions('group', choices).map((o) => o.value)).toEqual(['central', 'poller:1', 'poller:2']);
    const host = polledByOptions('host', choices, 1);
    expect(host[0]).toEqual({ value: 'inherit', label: "Its group's (North)" });
    expect(host[3].label).toBe('South (disabled: polled centrally)');
    expect(polledByOptions('host', choices, null)[0].label).toBe("Its group's (central)");
  });

  it('says why the data of an offline poller is old', () => {
    expect(polledByText(null)).toBe('');
    expect(polledByText({ id: 1, name: 'North', state: 'online', last_seen_at: null })).toBe('Polled by North.');
    expect(polledByText({ id: 1, name: 'North', state: 'offline', last_seen_at: null })).toContain('not reported down');
  });

  it('says who polls a host while its poller is failed over', () => {
    const base = { id: 1, name: 'North', state: 'offline' as const, last_seen_at: null };
    expect(polledByText({ ...base, failover: { to: 'central', poller_id: null, poller_name: null } })).toBe(
      'Polled centrally (failover from North).',
    );
    expect(
      polledByText({ ...base, state: 'online', failover: { to: 'poller', poller_id: 2, poller_name: 'South' } }),
    ).toBe('Polled by South (failover from North).');
  });

  it('maps the failover select to the API and back', () => {
    expect(failoverValue({ failover_policy: 'central', backup_poller_id: null })).toBe('central');
    expect(failoverValue({ failover_policy: 'none', backup_poller_id: null })).toBe('none');
    expect(failoverValue({ failover_policy: 'poller', backup_poller_id: 7 })).toBe('poller:7');
    // A backup that is gone: central, as the server does.
    expect(failoverValue({ failover_policy: 'poller', backup_poller_id: null })).toBe('central');
    expect(parseFailover('poller:7')).toEqual({ failover_policy: 'poller', backup_poller_id: 7 });
    expect(parseFailover('none')).toEqual({ failover_policy: 'none', backup_poller_id: null });
    expect(parseFailover('central')).toEqual({ failover_policy: 'central', backup_poller_id: null });
  });

  it('never offers a poller as its own backup', () => {
    const pollers = [
      { id: 3, name: 'North', enabled: true },
      { id: 4, name: 'South', enabled: false },
    ];
    expect(failoverOptions(pollers, 3).map((o) => o.value)).toEqual(['central', 'poller:4', 'none']);
    expect(failoverOptions(pollers, null).map((o) => o.value)).toEqual(['central', 'poller:3', 'poller:4', 'none']);
    expect(failoverOptions(pollers, 3)[1].label).toBe('Backup: South (disabled: central)');
  });

  it('builds commands that read the token from a file', () => {
    const [docker, python] = agentCommands('https://plexus.example.com/');
    expect(docker.text).toContain('PLEXUS_CENTRAL_URL=https://plexus.example.com \\');
    expect(docker.text).toContain('PLEXUS_POLLER_TOKEN_FILE=/run/secrets/poller_token');
    expect(docker.text).toContain('python -m netcontrol.remote_poller');
    expect(docker.text).not.toContain('PLEXUS_POLLER_TOKEN=');
    expect(python.text).toContain('--token-file poller_token');
  });

  it('writes the token file from standard input, owner-only, in a subshell', () => {
    expect(TOKEN_FILE_COMMAND).toBe('( umask 077; rm -f poller_token; cat > poller_token )');
    for (const { text } of agentCommands('https://plexus.example.com')) {
      expect(text).not.toContain('printf');
      expect(text).not.toContain('plx_poller_');
    }
  });

  it('validates the name', () => {
    expect(validatePollerName(' ')).toBe('Enter a name.');
    expect(validatePollerName('x'.repeat(101))).toContain('at most 100');
    expect(validatePollerName('North')).toBeUndefined();
  });
});

describe('RemotePollersSection', () => {
  it('lists pollers with their state, last check-in, version and hosts', () => {
    const html = render({ pollers: [POLLER], offline_after_seconds: 900, allow_http: false });
    expect(html).toContain('North campus');
    expect(html).toContain('Offline');
    expect(html).toContain('9.9.0');
    expect(html).toContain('from 198.51.100.7');
    expect(html).toContain('15 minutes');
    for (const action of ['Disable', 'Rotate token', 'Delete', 'Add poller']) expect(html).toContain(action);
    expect(html).not.toContain('Plain HTTP is allowed');
    expect(html).toContain('aria-label="Failover of North campus"');
    expect(html).not.toContain('Failed over');
  });

  it('shows the failover policy and where the hosts went while failed over', () => {
    const backup: RemotePoller = { ...POLLER, id: 5, name: 'South campus', state: 'online' };
    const failed: RemotePoller = {
      ...POLLER,
      failover_policy: 'poller',
      backup_poller_id: 5,
      failover: { to: 'poller', poller_id: 5, poller_name: 'South campus' },
    };
    const html = render({ pollers: [failed, backup], offline_after_seconds: 900, allow_http: false });
    expect(html).toContain('Failed over: hosts polled by South campus');
    // The row's select has its backup chosen and does not offer the poller itself.
    expect(html).toMatch(/<option value="poller:5" selected="">Backup: South campus<\/option>/);
    expect(html).toContain('Backup: North campus');
  });

  it('offers to add the first poller and warns when plain HTTP is allowed', () => {
    const html = render({ pollers: [], offline_after_seconds: 900, allow_http: true });
    expect(html).toContain('No remote pollers yet.');
    expect(html).toContain('Plain HTTP is allowed');
  });

  it('shows a new token once with the commands to start the agent', () => {
    vi.stubGlobal('window', { location: { origin: 'https://plexus.example.com' } });
    try {
      const html = renderToStaticMarkup(
        <PollerTokenModal created={{ poller: POLLER, token: 'plx_poller_SECRET' }} onClose={() => {}} />,
      );
      expect(html).toContain('This token is shown once.');
      expect(html).toContain('value="plx_poller_SECRET"');
      expect(html).toContain('Copy token');
      expect(html).toContain('Copy Token file command');
      expect(html).toContain('paste the token, press Enter, then Ctrl-D');
      expect(html).toContain('Copy Docker command');
      expect(html).toContain('PLEXUS_CENTRAL_URL=https://plexus.example.com');
      // The token is in its own field only, never inside a command to copy.
      expect(html.split('plx_poller_SECRET')).toHaveLength(2);
      for (const pre of html.match(/<pre[^>]*>[\s\S]*?<\/pre>/g) ?? []) expect(pre).not.toContain('plx_poller_SECRET');
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
