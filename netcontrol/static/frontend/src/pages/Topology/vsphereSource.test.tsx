import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import { ORG_PROVIDERS, type MerakiOrg } from '@/api/meraki';

import { addSourceOptions } from './addSourceOptions';
import { providerLabel, providerScopeName, providerSourceName } from './helpers';
import {
  deleteSourceMessage,
  describeProgress,
  FALLBACK_VSPHERE_OPTIONS,
  sourceTypeLabel,
} from './merakiHelpers';
import { defaultOptionsFor, isSourceFormReady, vsphereForm } from './sourceForm';
import { SOURCE_FORM_CONFIGS, sourceFormFields } from './sourceFormConfigs';
import { SourceFormModal } from './SourceFormModal';
import { checkFailureTitle, collectedText } from './sourceSetup';

// The real Modal portals into document.body, which the node test environment
// has none of; render its body in place instead.
vi.mock('@/components/Modal', () => ({
  Modal: ({ children, footer }: { children: ReactNode; footer?: ReactNode }) => (
    <div role="dialog">
      {children}
      {footer}
    </div>
  ),
}));

const CERTIFICATE = '-----BEGIN CERTIFICATE-----\nTUlJQmV4YW1wbGU=\n-----END CERTIFICATE-----';
const INSTANCE_ID = '5b1f0c1e-7a44-4d0e-9b6a-0f3c2d9e8a11';

function stored(over: Partial<MerakiOrg> = {}): MerakiOrg {
  return {
    id: 9,
    name: 'Acme vCenter',
    provider: 'vsphere',
    org_id: INSTANCE_ID,
    base_url: 'https://vcenter.example.com',
    has_api_key: true,
    options: { username: 'plexus-reader@vsphere.local', ca_pem: '' },
    building: false,
    auto_collect: true,
    collect_interval_seconds: 0,
    next_collection_at: null,
    ...over,
  };
}

function renderForm(existing: MerakiOrg | null): string {
  return renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <SourceFormModal
        provider="vsphere"
        existing={existing}
        defaultOptions={FALLBACK_VSPHERE_OPTIONS}
        onClose={() => {}}
      />
    </QueryClientProvider>,
  );
}

describe('adding a vSphere source', () => {
  it('is offered with the other sources', () => {
    expect(ORG_PROVIDERS).toContain('vsphere');
    const option = addSourceOptions({ org: true, cloud: false }).find((o) => o.provider === 'vsphere');
    expect(option).toMatchObject({ kind: 'org', label: 'VMware vCenter or ESXi host' });
    expect(option?.description).toMatch(/vCenter or one ESXi host/);
    expect(defaultOptionsFor('vsphere', undefined)).toEqual(FALLBACK_VSPHERE_OPTIONS);
    expect(
      defaultOptionsFor('vsphere', { vsphere_default_options: { username: 'reader', ca_pem: '' } }),
    ).toEqual({ username: 'reader', ca_pem: '' });
  });

  it('needs a name, an address, a user name and, when adding, the password', () => {
    const fields = sourceFormFields(SOURCE_FORM_CONFIGS.vsphere);
    const blank = vsphereForm.fromRecord(null, FALLBACK_VSPHERE_OPTIONS);
    expect(blank).toMatchObject({ name: '', base_url: '', org_id: '', secret: '', username: '', ca_pem: '' });
    expect(isSourceFormReady(fields, blank, false)).toBe(false);

    const filled = {
      ...blank,
      name: 'Acme vCenter',
      base_url: 'https://vcenter.example.com',
      username: 'plexus-reader@vsphere.local',
    };
    expect(isSourceFormReady(fields, filled, false)).toBe(false);
    expect(isSourceFormReady(fields, { ...filled, secret: 'invented-password' }, false)).toBe(true);
    // An edit keeps the stored password when the field is left blank.
    expect(isSourceFormReady(fields, filled, true)).toBe(true);
  });

  it('sends the password as the write-only secret and the rest as options', () => {
    const blank = vsphereForm.fromRecord(null, FALLBACK_VSPHERE_OPTIONS);
    const body = vsphereForm.toPayload({
      ...blank,
      name: ' Acme vCenter ',
      base_url: ' https://vcenter.example.com ',
      username: ' plexus-reader@vsphere.local ',
      secret: ' invented-password ',
      ca_pem: `\n${CERTIFICATE}\n`,
    });
    expect(body).toMatchObject({
      name: 'Acme vCenter',
      provider: 'vsphere',
      org_id: '',
      base_url: 'https://vcenter.example.com',
      api_key: 'invented-password',
    });
    expect(body.options).toEqual({ username: 'plexus-reader@vsphere.local', ca_pem: CERTIFICATE });
    expect(JSON.stringify(body.options)).not.toContain('invented-password');
  });

  it('has no switch that turns the certificate check off', () => {
    const names = sourceFormFields(SOURCE_FORM_CONFIGS.vsphere).map((f) => f.name);
    expect(names).not.toContain('verify_tls');
    expect(names).toEqual(expect.arrayContaining(['name', 'base_url', 'username', 'secret', 'ca_pem', 'org_id']));
    expect(Object.keys(FALLBACK_VSPHERE_OPTIONS).sort()).toEqual(['ca_pem', 'username']);
  });

  it('renders the password hidden and the CA certificate as a text area', () => {
    const html = renderForm(null);
    expect(html).toMatch(/<input[^>]*id="[^"]*vsphere-secret"[^>]*type="password"/);
    expect(html).toContain('aria-label="Show Password"');
    expect(html).toMatch(/<textarea[^>]*id="[^"]*vsphere-ca-pem"/);
    expect(html).not.toMatch(/type="checkbox"[^>]*verify/i);
    expect(html).toContain('Add vSphere source');
    expect(html).toContain('Plexus stores the password encrypted');
  });
});

describe('editing a vSphere source', () => {
  it('opens with a blank password and keeps the stored one when it stays blank', () => {
    const values = vsphereForm.fromRecord(stored(), FALLBACK_VSPHERE_OPTIONS);
    expect(values).toMatchObject({
      name: 'Acme vCenter',
      base_url: 'https://vcenter.example.com',
      org_id: INSTANCE_ID,
      username: 'plexus-reader@vsphere.local',
      secret: '',
    });
    const body = vsphereForm.toPayload(values);
    expect(body.api_key).toBeUndefined();
    expect(body.org_id).toBe(INSTANCE_ID);
    expect(body.options).toEqual({ username: 'plexus-reader@vsphere.local', ca_pem: '' });
    expect(renderForm(stored())).toContain('placeholder="(unchanged if empty)"');
  });

  it('sends an emptied instance ID, which unpins the vCenter', () => {
    const values = vsphereForm.fromRecord(stored(), FALLBACK_VSPHERE_OPTIONS);
    expect(vsphereForm.toPayload({ ...values, org_id: ' ' }).org_id).toBe('');
  });

  it('refuses a CA certificate that is a private key or no certificate', () => {
    const values = vsphereForm.fromRecord(stored(), FALLBACK_VSPHERE_OPTIONS);
    expect(vsphereForm.validate(values)).toBeNull();
    expect(vsphereForm.validate({ ...values, ca_pem: CERTIFICATE })).toBeNull();
    // Only the label of a key block, put together here, with no key material:
    // the form refuses on the label alone.
    const keyLabel = ['PRIVATE', 'KEY'].join(' ');
    expect(vsphereForm.validate({ ...values, ca_pem: `BEGIN ${keyLabel}\nnot a key\nEND ${keyLabel}` })).toMatch(
      /never a private key/,
    );
    expect(vsphereForm.validate({ ...values, ca_pem: 'vcenter-ca' })).toMatch(/PEM form/);
  });
});

describe('testing a vSphere source', () => {
  it('heads a refused password, an untrusted certificate and a missing right differently', () => {
    const password = checkFailureTitle({ reason: 'password' });
    const certificate = checkFailureTitle({ reason: 'certificate' });
    const permission = checkFailureTitle({ reason: 'permission' });
    expect(password).toBe('The user name or password was refused');
    expect(certificate).toBe('The server certificate is not trusted');
    expect(permission).toBe('The account cannot read the inventory');
    expect(new Set([password, certificate, permission]).size).toBe(3);
  });

  it('keeps the general heading for any other failure and for the other sources', () => {
    for (const check of [{ reason: '' }, {}, null, undefined, { reason: 'something new' }]) {
      expect(checkFailureTitle(check)).toBe('The credentials did not work');
    }
  });
});

describe('the schedule of a vSphere source', () => {
  it('has the auto-collect switch and its own interval, and no status reads', () => {
    const names = sourceFormFields(SOURCE_FORM_CONFIGS.vsphere).map((f) => f.name);
    expect(names).toEqual(expect.arrayContaining(['auto_collect', 'collect_interval_minutes']));
    expect(names).not.toContain('status_interval_seconds');
  });

  it('opens on the stored schedule and sends minutes as seconds', () => {
    const values = vsphereForm.fromRecord(
      stored({ auto_collect: false, collect_interval_seconds: 900 }),
      FALLBACK_VSPHERE_OPTIONS,
    );
    expect(values).toMatchObject({ auto_collect: false, collect_interval_minutes: 15 });

    const body = vsphereForm.toPayload({ ...values, auto_collect: true, collect_interval_minutes: 30 });
    expect(body).toMatchObject({ auto_collect: true, collect_interval_seconds: 1800 });
    // The schedule is the entry's own, never a build option.
    expect(body.options).toEqual({ username: 'plexus-reader@vsphere.local', ca_pem: '' });
    expect(vsphereForm.toPayload({ ...values, collect_interval_minutes: 0 }).collect_interval_seconds).toBe(0);
  });

  it('a new source is collected on the schedule unless turned off', () => {
    const blank = vsphereForm.fromRecord(null, FALLBACK_VSPHERE_OPTIONS);
    expect(blank).toMatchObject({ auto_collect: true, collect_interval_minutes: 0 });
    expect(vsphereForm.toPayload({ ...blank, auto_collect: false }).auto_collect).toBe(false);
  });
});

describe('collecting and removing a vSphere source', () => {
  it('words the first collection in hosts and virtual machines', () => {
    expect(collectedText('vsphere', { hosts: 3, virtual_machines: 4, sites: 0, devices: 0 })).toBe(
      '3 hosts, 4 virtual machines',
    );
    expect(collectedText('vsphere', { hosts: 1, virtual_machines: 1 })).toBe('1 host, 1 virtual machine');
    expect(collectedText('vsphere', {})).toBe('0 hosts, 0 virtual machines');
    expect(collectedText('meraki', { sites: 2, devices: 9 })).toBe('2 sites, 9 devices');
  });

  it('names the phases of a collection', () => {
    expect(describeProgress({ progress: { phase: 'signing in' } }, 'vsphere').label).toBe('Signing in');
    expect(describeProgress({ progress: { phase: 'reading the inventory' } }, 'vsphere').label).toBe(
      'Reading the inventory',
    );
  });

  it('is named for what it is, not as a Meraki organization', () => {
    expect(providerLabel('vsphere')).toBe('VMware vSphere');
    expect(providerSourceName('vsphere')).toBe('VMware vSphere API');
    expect(providerScopeName('vsphere')).toBe('vCenter or ESXi host');
    expect(sourceTypeLabel('vsphere')).toBe('VMware vSphere');
  });

  it('says what deleting it removes, and that the server is left alone', () => {
    const message = deleteSourceMessage({ name: 'Acme vCenter', type: 'vsphere' });
    expect(message).toContain('Delete "Acme vCenter"?');
    expect(message).toContain('stored password and collection history are deleted');
    expect(message).toContain('Nothing changes on the vCenter or ESXi host');
    expect(message).not.toContain('topology map');
    // Every other source keeps its wording.
    expect(deleteSourceMessage({ name: 'Acme', type: 'meraki' })).toContain('Its devices leave the topology map');
  });
});
