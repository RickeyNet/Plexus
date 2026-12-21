import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import type { TopologyMuteBulkCreate, TopologyMuteCreate, TopologyMuteTarget } from '@/api/monitoring';
import {
  BULK_MUTE_MAX,
  bulkMuteRequestBody,
  isMuteReasonValid,
  muteRequestBody,
  submitBulkMute,
  submitMute,
} from '@/pages/Dashboard/sourceHealth';

import { MuteEntityModal } from './MuteEntityModal';

// The real Modal portals into document.body, which the node test environment
// has none of; render its title, body and footer in place instead.
vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children, footer }: { title?: string; children: ReactNode; footer?: ReactNode }) => (
    <div role="dialog">
      <h3>{title}</h3>
      {children}
      <div className="modal-footer">{footer}</div>
    </div>
  ),
}));

const DEVICE: TopologyMuteTarget = {
  provider: 'meraki',
  org_ref: 7,
  entity_type: 'device',
  entity_id: 'd:Q2XX-AAAA-0001',
  name: 'Branch-12 MX',
  site: 'Branch-12',
};

function render(target: TopologyMuteTarget): string {
  return renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <MuteEntityModal target={target} onClose={() => {}} />
    </QueryClientProvider>,
  );
}

function muteButton(html: string): string {
  const m = /<button[^>]*>(?:(?!<\/button>).)*Mute<\/button>/s.exec(html.split('modal-footer')[1] ?? '');
  return m?.[0] ?? '';
}

describe('MuteEntityModal', () => {
  it('Mute is disabled until a reason is typed', () => {
    const html = render(DEVICE);
    expect(html).toContain('<h3>Mute alerts</h3>');
    expect(muteButton(html)).toContain('disabled');
    expect(isMuteReasonValid('')).toBe(false);
    expect(isMuteReasonValid('   ')).toBe(false);
    expect(isMuteReasonValid('x'.repeat(501))).toBe(false);
    expect(isMuteReasonValid('Not installed yet')).toBe(true);
    expect(isMuteReasonValid('x'.repeat(500))).toBe(true);
  });

  it('submits through a form so Enter in the reason mutes', () => {
    const html = render(DEVICE);
    const formId = /<form [^>]*id="([^"]+)"/.exec(html)?.[1];
    expect(formId).toBeTruthy();
    const mute = muteButton(html);
    expect(mute).toContain('type="submit"');
    expect(mute).toContain(`form="${formId}"`);
    // Every other button in the dialog must not submit the form.
    const others = [...html.matchAll(/<button ([^>]*)>/g)].map((m) => m[1]).filter((a) => !a.includes('form='));
    expect(others.length).toBeGreaterThan(0);
    for (const attrs of others) expect(attrs).toContain('type="button"');
  });

  it('hides the site choice when the target has no site', () => {
    const withSite = render(DEVICE);
    expect(withSite).toContain('This device only');
    expect(withSite).toContain('Everything at site Branch-12');
    expect(withSite).toContain('Once muted, it is left off the Dashboard and sends no notifications until unmuted.');

    const tunnel = render({ ...DEVICE, entity_type: 'tunnel', entity_id: 'vpn:a>b', name: 'Hub - Branch-12', site: '' });
    expect(tunnel).toContain('This tunnel only');
    expect(tunnel).not.toContain('Everything at site');
    expect(render({ ...DEVICE, entity_type: 'vpn_connection', site: '' })).toContain('This VPN connection only');
  });

  it('posts scope "site" with the site name when that choice is picked', async () => {
    const post = vi.fn((body: TopologyMuteCreate) => Promise.resolve(body));
    const onDone = vi.fn();
    const error = await submitMute(post, muteRequestBody(DEVICE, 'site', '  Not installed yet  '), onDone);
    expect(error).toBeNull();
    expect(post).toHaveBeenCalledWith({
      provider: 'meraki',
      org_ref: 7,
      scope: 'site',
      site: 'Branch-12',
      reason: 'Not installed yet',
    });
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it('posts scope "entity" with entity_type and entity_id by default', async () => {
    const html = render(DEVICE);
    // The first choice, this entity only, is the one checked.
    expect(/<input[^>]*value="entity"[^>]*checked/.test(html) || /<input[^>]*checked[^>]*value="entity"/.test(html)).toBe(
      true,
    );
    const post = vi.fn((body: TopologyMuteCreate) => Promise.resolve(body));
    await submitMute(post, muteRequestBody(DEVICE, 'entity', 'Spare'), () => {});
    expect(post).toHaveBeenCalledWith({
      provider: 'meraki',
      org_ref: 7,
      scope: 'entity',
      entity_type: 'device',
      entity_id: 'd:Q2XX-AAAA-0001',
      reason: 'Spare',
    });
  });

  it('shows the server error and stays open when the request fails', async () => {
    const onDone = vi.fn();
    const post = vi.fn(() => Promise.reject(new Error('No tracked entity matches this mute')));
    const error = await submitMute(post, muteRequestBody(DEVICE, 'entity', 'Spare'), onDone);
    expect(error).toBe('No tracked entity matches this mute');
    expect(onDone).not.toHaveBeenCalled();
  });
});

describe('MuteEntityModal with several targets', () => {
  // One tunnel to the same VPN peer on each branch network.
  const tunnels: TopologyMuteTarget[] = Array.from({ length: 5 }, (_, i) => ({
    provider: 'meraki',
    org_ref: 7,
    entity_type: 'tunnel',
    entity_id: `vpn:peer>${i + 1}`,
    name: `Branch-${i + 1} - Partner VPN`,
    site: `Branch-${i + 1}`,
  }));

  function renderMany(targets: TopologyMuteTarget[]): string {
    return renderToStaticMarkup(
      <QueryClientProvider client={new QueryClient()}>
        <MuteEntityModal targets={targets} onClose={() => {}} />
      </QueryClientProvider>,
    );
  }

  it('shows the count, the type and the first names, with no scope choice', () => {
    const html = renderMany(tunnels);
    expect(html).toContain('<strong>5 tunnels</strong>');
    expect(html).toContain('(Meraki)');
    expect(html).toContain('Branch-1 - Partner VPN, Branch-2 - Partner VPN, Branch-3 - Partner VPN and 2 more');
    expect(html).not.toContain('radiogroup');
    expect(html).not.toContain('Everything at site');
    expect(html).toContain('Each one is muted on its own');
    expect(muteButton(html)).toContain('disabled');
  });

  it('counts mixed types as integration items', () => {
    const html = renderMany([tunnels[0], { ...DEVICE }]);
    expect(html).toContain('<strong>2 integration items</strong>');
  });

  it('keeps the single dialog, with its scope choice, for one target', () => {
    const html = renderMany([DEVICE]);
    expect(html).toContain('This device only');
    expect(html).toContain('Everything at site Branch-12');
  });

  it('explains 501 are muted in two requests and keeps Mute enabled', () => {
    const many = Array.from({ length: BULK_MUTE_MAX + 1 }, (_, i) => ({ ...tunnels[0], entity_id: `vpn:peer>${i}` }));
    const html = renderMany(many);
    expect(html).toContain('501 are muted in 2 requests of up to 500');
    // Enabled once a reason is typed: see MuteEntityModal.reason.test.tsx.
    expect(muteButton(html)).toContain('disabled');
  });

  it('posts one bulk body and closes once stored', async () => {
    const post = vi.fn((body: TopologyMuteBulkCreate) => Promise.resolve(body));
    const onDone = vi.fn();
    const error = await submitMute(post, bulkMuteRequestBody(tunnels.slice(0, 2), ' Peer not configured '), onDone);
    expect(error).toBeNull();
    expect(post).toHaveBeenCalledWith({
      reason: 'Peer not configured',
      entities: [
        { provider: 'meraki', org_ref: 7, entity_type: 'tunnel', entity_id: 'vpn:peer>1' },
        { provider: 'meraki', org_ref: 7, entity_type: 'tunnel', entity_id: 'vpn:peer>2' },
      ],
    });
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it('shows the bulk error and stays open when one entity is refused', async () => {
    const onDone = vi.fn();
    const post = vi.fn(() => Promise.reject(new Error('Entity not tracked: Branch-2 - Partner VPN')));
    const error = await submitMute(post, bulkMuteRequestBody(tunnels, 'Peer not configured'), onDone);
    expect(error).toBe('Entity not tracked: Branch-2 - Partner VPN');
    expect(onDone).not.toHaveBeenCalled();
  });

  describe('submitBulkMute', () => {
    const many = Array.from({ length: BULK_MUTE_MAX + 1 }, (_, i) => ({ ...tunnels[0], entity_id: `vpn:peer>${i}` }));
    const unrelated = [DEVICE];

    it('sends 501 tunnels as 500 then 1 with one reason and closes once', async () => {
      const post = vi.fn((body: TopologyMuteBulkCreate) => Promise.resolve(body));
      const onDone = vi.fn();
      const error = await submitBulkMute(post, bulkMuteRequestBody(many, ' Peer gone '), onDone);
      expect(error).toBeNull();
      expect(post.mock.calls.map(([b]) => [b.reason, b.entities.length])).toEqual([
        ['Peer gone', 500],
        ['Peer gone', 1],
      ]);
      const sent = post.mock.calls.flatMap(([b]) => b.entities.map((e) => e.entity_id));
      expect(sent).toEqual(many.map((t) => t.entity_id));
      // Nothing outside the selection is named.
      expect(sent).not.toContain(unrelated[0].entity_id);
      expect(onDone).toHaveBeenCalledTimes(1);
    });

    it('sends one request for 500 or fewer', async () => {
      const post = vi.fn(() => Promise.resolve({}));
      await submitBulkMute(post, bulkMuteRequestBody(many.slice(0, BULK_MUTE_MAX), 'r'), vi.fn());
      expect(post).toHaveBeenCalledTimes(1);
    });

    it('stops at the first failed batch, says how many were muted, and does not close', async () => {
      const post = vi.fn().mockResolvedValueOnce({}).mockRejectedValueOnce(new Error('Server busy.'));
      const onDone = vi.fn();
      const error = await submitBulkMute(post, bulkMuteRequestBody(many, 'r'), onDone);
      expect(error).toBe(
        'Server busy. 500 of 501 were muted before it stopped. The other 1 is not muted; Mute again sends only that one.',
      );
      expect(onDone).not.toHaveBeenCalled();
    });

    it('reports progress before each request and the entities each request muted', async () => {
      const post = vi.fn(() => Promise.resolve({}));
      const progress = { onProgress: vi.fn(), onBatchMuted: vi.fn() };
      await submitBulkMute(post, bulkMuteRequestBody(many, 'r'), vi.fn(), progress);
      expect(progress.onProgress.mock.calls).toEqual([
        [0, 501],
        [500, 501],
      ]);
      expect(progress.onBatchMuted.mock.calls.map(([b]) => b.length)).toEqual([500, 1]);
    });

    it('after a failure following a good batch, a retry of only the unfinished rows sends no mute twice', async () => {
      const post = vi.fn().mockResolvedValueOnce({}).mockRejectedValueOnce(new Error('Server busy.')).mockResolvedValue({});
      const muted: string[] = [];
      const track = { onBatchMuted: (b: TopologyMuteBulkCreate['entities']) => muted.push(...b.map((e) => e.entity_id)) };
      const onDone = vi.fn();
      // 1001 tunnels: 500 stored, then the second request fails.
      const big = Array.from({ length: 2 * BULK_MUTE_MAX + 1 }, (_, i) => ({ ...tunnels[0], entity_id: `vpn:peer>b${i}` }));
      const error = await submitBulkMute(post, bulkMuteRequestBody(big, 'r'), onDone, track);
      expect(error).toContain('500 of 1001 were muted');
      expect(muted).toHaveLength(500);
      // The retry carries only what is not muted.
      const rest = big.filter((t) => !muted.includes(t.entity_id));
      expect(await submitBulkMute(post, bulkMuteRequestBody(rest, 'r'), onDone, track)).toBeNull();
      expect(new Set(muted).size).toBe(muted.length);
      expect(muted).toHaveLength(big.length);
      expect(onDone).toHaveBeenCalledTimes(1);
    });

    it('shows a first-batch failure as is', async () => {
      const post = vi.fn(() => Promise.reject(new Error('Entity not tracked: x')));
      expect(await submitBulkMute(post, bulkMuteRequestBody(many, 'r'), vi.fn())).toBe('Entity not tracked: x');
      expect(post).toHaveBeenCalledTimes(1);
    });
  });
});
