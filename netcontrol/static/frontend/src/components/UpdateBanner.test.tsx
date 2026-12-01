import { isValidElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { CurrentVersion } from '@/api/adminUpdates';

import { UpdateBanner, UpdateBannerView } from './UpdateBanner';

const state = vi.hoisted(() => ({
  version: { data: undefined as unknown, isError: false },
  enabled: [] as (boolean | undefined)[],
}));

vi.mock('@/api/auth', () => ({
  useAuthStatus: () => ({ data: { authenticated: true } }),
}));

vi.mock('@/api/adminUpdates', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/adminUpdates')>()),
  useAppVersion: (opts: { enabled?: boolean } = {}) => {
    state.enabled.push(opts.enabled);
    return state.version;
  },
}));

const V1: CurrentVersion = { version: '1.4.0', git_sha: null, update: null };

/** Every element in a tree the view returned, without rendering it. */
function elements(node: ReactNode): { type: unknown; props: Record<string, unknown> }[] {
  if (Array.isArray(node)) return node.flatMap(elements);
  if (!isValidElement(node)) return [];
  const props = node.props as Record<string, unknown>;
  return [
    { type: node.type, props },
    ...elements(props.children as ReactNode),
    ...elements(props.action as ReactNode),
  ];
}

const view = (s: Parameters<typeof UpdateBannerView>[0]['state']) =>
  renderToStaticMarkup(<UpdateBannerView state={s} onReload={() => {}} />);

describe('UpdateBannerView', () => {
  it('announces an upgrade with its target', () => {
    const html = view({ kind: 'announced', update: { action: 'upgrade', target_version: '1.5.0' } });
    expect(html).toContain(
      'Plexus is being updated to 1.5.0. It restarts shortly and is unavailable for a minute or two. Save your work.',
    );
  });

  it('announces a rollback', () => {
    const html = view({ kind: 'announced', update: { action: 'rollback', target_version: null } });
    expect(html).toContain('Plexus is being rolled back to the previous version. It restarts shortly');
  });

  it('says Plexus is restarting', () => {
    expect(view({ kind: 'restarting' })).toContain(
      'Plexus is restarting for an update. This page reconnects by itself.',
    );
  });

  it('offers a Reload button once updated, and does not reload by itself', () => {
    const onReload = vi.fn();
    const s = { kind: 'updated' as const, version: { version: '1.5.0', git_sha: 'bbb2222' } };
    expect(renderToStaticMarkup(<UpdateBannerView state={s} onReload={onReload} />)).toContain(
      'Plexus was updated to v1.5.0 (bbb2222). Reload to load the new interface.',
    );
    expect(onReload).not.toHaveBeenCalled();
    const tree = UpdateBannerView({ state: s, onReload });
    const button = elements(tree).find((e) => e.type === 'button');
    expect(button?.props.className).toBe('btn btn-primary btn-sm');
    (button!.props.onClick as () => void)();
    expect(onReload).toHaveBeenCalledTimes(1);
  });

  it('renders nothing when there is nothing to say', () => {
    expect(view({ kind: 'none' })).toBe('');
  });
});

describe('UpdateBanner', () => {
  beforeEach(() => {
    state.version = { data: undefined, isError: false };
    state.enabled = [];
  });

  it('polls only for a signed-in user and keeps a polite live region mounted', () => {
    state.version = { data: V1, isError: false };
    const html = renderToStaticMarkup(<UpdateBanner />);
    expect(html).toBe('<div role="status" aria-live="polite"></div>');
    expect(state.enabled).toContain(true);
  });

  it('shows the announcement from /api/version', () => {
    state.version = {
      data: { ...V1, update: { action: 'upgrade', target_version: '1.5.0' } },
      isError: false,
    };
    expect(renderToStaticMarkup(<UpdateBanner />)).toContain('Plexus is being updated to 1.5.0.');
  });

  it('says Plexus is restarting while the poll fails after an announcement', () => {
    state.version = {
      data: { ...V1, update: { action: 'upgrade', target_version: '1.5.0' } },
      isError: true,
    };
    expect(renderToStaticMarkup(<UpdateBanner />)).toContain('Plexus is restarting for an update.');
  });
});
