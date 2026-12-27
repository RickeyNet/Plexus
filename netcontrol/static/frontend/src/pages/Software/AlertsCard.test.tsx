// @vitest-environment jsdom
// The device line of an alert on the Software Alerts card: name, model, version
// and site, and what is left of it when the model and site are unknown.
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import type { SoftwareAlert } from '@/api/software';

import { AlertsCard } from './Software';

function alertRow(overrides: Partial<SoftwareAlert>): SoftwareAlert {
  return {
    id: 1,
    device_key: 'host:1',
    advisory_id: 'EXAMPLE-ADV-1',
    kind: 'advisory',
    severity: 'high',
    first_seen: '2026-01-01 00:00:00',
    last_seen: '2026-01-02 00:00:00',
    acknowledged_at: '',
    acknowledged_by: '',
    resolved_at: '',
    acknowledged: false,
    resolved: false,
    title: 'Example advisory',
    url: '',
    cvss: null,
    advisory_source: '',
    fixed_versions: [],
    cves: [],
    bug_ids: [],
    device_name: 'core-sw-01',
    model: 'C9300',
    version: '17.9.4',
    platform: 'iosxe',
    site: 'Lab',
    org_name: '',
    device_source: 'inventory',
    host_id: 1,
    ...overrides,
  };
}

let root: Root;
let host: HTMLElement;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  host = document.createElement('div');
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

async function mutedLines(alert: SoftwareAlert) {
  await act(async () =>
    root.render(
      <AlertsCard alerts={[alert]} search="" canWrite={false} onAcknowledge={() => {}} isAcknowledging={() => false} />,
    ),
  );
  return [...host.querySelectorAll('div.text-muted')].map((line) => line.textContent);
}

describe('AlertsCard device line', () => {
  it('names the device, its model, version and site', async () => {
    expect(await mutedLines(alertRow({}))).toContain('core-sw-01 (C9300) runs 17.9.4 · Lab');
  });

  it('leaves out a missing model and site', async () => {
    expect(await mutedLines(alertRow({ model: null, site: null }))).toContain('core-sw-01 runs 17.9.4');
  });
});
