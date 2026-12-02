import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ServerAgentsSection } from './ServerAgentsSection';

const state = vi.hoisted(() => ({
  agents: [
    { host_id: 1, hostname: 'rocky-a', enrolled_at: '2026-01-01T00:00:00Z', last_seen_at: '2026-01-01T00:19:00Z' },
    { host_id: 2, hostname: 'ubuntu-b', enrolled_at: '2026-01-01T00:00:00Z', last_seen_at: '2026-01-01T00:14:59Z' },
    { host_id: 3, hostname: 'arch-c', enrolled_at: '2026-01-01T00:19:00Z', last_seen_at: null },
  ],
}));
vi.mock('@/api/serverAgents', () => ({
  useServerAgents: () => ({ data: { agents: state.agents, next: null } }),
  useChangeServerAgent: () => ({}),
}));
vi.mock('@/api/inventory', () => ({ useHostOptions: () => ({}) }));
vi.mock('@/components/DialogProvider-context', () => ({ useDialogs: () => ({}) }));

afterEach(() => vi.restoreAllMocks());

describe('Linux server agents', () => {
  it('distinguishes reporting, offline and newly enrolled hosts', () => {
    vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2026-01-01T00:20:00Z'));
    const html = renderToStaticMarkup(<MemoryRouter><ServerAgentsSection /></MemoryRouter>);
    expect(html).toMatch(/rocky-a.*Reporting/);
    expect(html).toMatch(/ubuntu-b.*Offline/);
    expect(html).toMatch(/arch-c.*Awaiting first report/);
    expect(html).toContain('Linux-Server-Monitoring');
  });
});
