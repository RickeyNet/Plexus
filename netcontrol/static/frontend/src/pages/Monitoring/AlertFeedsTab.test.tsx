// Monitoring > Configure > Rules, Kind Vendor alert feeds: the feed settings and Poll Now moved
// from the old Vendor alerts sub-tab (administrators), Run Check for the two
// Cato checks. The settings panels are mocked; rendered without a DOM.
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { AlertFeedsTab } from './AlertFeedsTab';
import { RULE_KINDS } from './configureTabs';

const state = vi.hoisted(() => ({
  role: 'admin',
  runs: [] as string[],
  buttons: [] as { children?: ReactNode; onClick?: () => void }[],
  alert: vi.fn(),
}));

vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: { role: state.role, feature_access: [] } }) }));
vi.mock('@/components/DialogProvider-context', () => ({ useDialogs: () => ({ alert: state.alert }) }));
vi.mock('@/pages/Monitoring/OutageSourcesSettings', () => ({ OutageSourcesSettings: () => 'outage-source-settings' }));
vi.mock('@/pages/Topology/MerakiAlertsSettings', () => ({ MerakiAlertsSettings: () => 'meraki-settings' }));
vi.mock('@/pages/Topology/VendorAlertsSettings', () => ({
  VendorAlertsSettings: ({ provider }: { provider: string }) => `${provider}-settings`,
}));
vi.mock('@/api/monitoring', () => {
  const hook = (name: string) => () => ({
    isPending: false,
    mutate: (_: unknown, opts: { onSuccess: (r: unknown) => void }) => {
      state.runs.push(name);
      opts.onSuccess({ ok: true, findings: 3, warnings: 1, alerted: 1 });
    },
  });
  return { useRunCatoEgressCheck: hook('egress'), useRunCatoSharedHostCheck: hook('shared-hosts') };
});
vi.mock('@/components/BusyButton', () => ({
  BusyButton: (props: { children?: ReactNode; onClick?: () => void }) => {
    state.buttons.push(props);
    return <button type="button">{props.children}</button>;
  },
}));

beforeEach(() => {
  state.role = 'admin';
  state.runs = [];
  state.buttons = [];
  state.alert.mockReset();
});

describe('AlertFeedsTab', () => {
  it('is a kind of Configure > Rules', () => {
    expect(RULE_KINDS.find((k) => k.key === 'feed')).toEqual({ key: 'feed', label: 'Vendor alert feeds' });
  });

  it("shows each feed's settings with Poll Now to an administrator, and the Cato checks' Run Check", () => {
    const html = renderToStaticMarkup(<AlertFeedsTab />);
    for (const part of ['meraki-settings', 'cato-settings', 'aws-settings', 'azure-settings']) expect(html).toContain(part);
    expect(html).toContain('Run Check: Cato egress vs cloud allow-lists');
    expect(html).toContain('Run Check: Cato shared hosts vs Azure');
    state.buttons[1].onClick?.();
    expect(state.runs).toEqual(['shared-hosts']);
    expect(state.alert).toHaveBeenCalledWith('Cato shared hosts vs Azure: 3 finding(s), 1 warning(s), 1 new alert(s).');
  });

  it('keeps the settings from anyone else, who may still run a check', () => {
    state.role = 'operator';
    const html = renderToStaticMarkup(<AlertFeedsTab />);
    expect(html).not.toContain('-settings');
    expect(html).toContain('Only administrators change the feed settings');
    expect(html).toContain('Run Check: Cato egress');
  });
});
