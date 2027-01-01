import type { ReactNode } from 'react';

import type { CloudProvider, MerakiOrg, MerakiOrgInput, OrgBuildOptions } from '@/api/meraki';
import { GuideLink } from '@/components/GuideLink';

import {
  APPGATE_OPTION_TOGGLES,
  APPGATE_URL_PLACEHOLDER,
  CATO_BASE_URL,
  CATO_OPTION_TOGGLES,
  DEFAULT_BASE_URL,
  FMC_OPTION_TOGGLES,
  FMC_URL_PLACEHOLDER,
  OPNSENSE_OPTION_TOGGLES,
  OPNSENSE_URL_PLACEHOLDER,
  OPTION_TOGGLES,
  PANORAMA_OPTION_TOGGLES,
  PANORAMA_URL_PLACEHOLDER,
  VSPHERE_URL_PLACEHOLDER,
} from './merakiHelpers';
import {
  appgateForm,
  bigipForm,
  fabricForm,
  catoForm,
  fmcForm,
  merakiForm,
  OPNSENSE_KEY_FIELD,
  OPNSENSE_SECRET_FIELD,
  opnsenseForm,
  panoramaForm,
  type RequiredRule,
  type SourceFormValues,
  vsphereForm,
} from './sourceForm';

export interface SourceField extends RequiredRule {
  label: string;
  /** `textarea`: several lines of text that is no secret (a certificate in PEM form). */
  type?: 'text' | 'password' | 'number' | 'checkbox' | 'url' | 'textarea';
  placeholder?: string;
  /** Muted line under the input; for a checkbox, the line under its label. */
  help?: ReactNode;
  autoComplete?: string;
  min?: number;
  max?: number;
}

export type SourceFormBlock =
  | { kind: 'fields'; fields: SourceField[]; columns?: 1 | 2; maxWidth?: number }
  | { kind: 'heading'; text: string }
  /** A muted paragraph. */
  | { kind: 'note'; content: ReactNode }
  /** Rendered as given. */
  | { kind: 'node'; content: ReactNode };

export interface SourceFormConfig {
  /** "Add <noun>" / "Edit <noun>". */
  noun: string;
  /** Label of the submit button when adding. */
  addLabel: string;
  /** Prefix of the input ids. */
  idPrefix: string;
  blocks: SourceFormBlock[];
  fromRecord: (existing: MerakiOrg | null, defaults: OrgBuildOptions) => SourceFormValues;
  toPayload: (values: SourceFormValues) => MerakiOrgInput;
  /** A rule the required-field check cannot express; the message blocks saving. */
  validate?: (values: SourceFormValues, isEdit: boolean) => string | null;
}

function toggleFields(toggles: readonly { key: string; label: string; hint: string }[]): SourceFormBlock {
  return {
    kind: 'fields',
    fields: toggles.map((t) => ({ name: t.key, label: t.label, help: t.hint, type: 'checkbox' })),
  };
}

/** The certificate check, next to the login: it must be seen when a sign-in fails on a self-signed certificate. */
function certificateField(label: string, device: string): SourceFormBlock {
  return {
    kind: 'fields',
    fields: [
      {
        name: 'verify_tls',
        label,
        type: 'checkbox',
        help: `Turn off only for ${device} with a self-signed certificate.`,
      },
    ],
  };
}

const NAME_FIELD = { name: 'name', label: 'Name', required: true } as const;

const MERAKI_KEY_HELP = (
  <details className="text-muted" style={{ fontSize: '0.85em', marginBottom: '0.75rem' }}>
    <summary style={{ cursor: 'pointer' }}>Where to find the API key and organization ID</summary>
    <strong style={{ display: 'block', marginTop: '0.5rem' }}>Dashboard API key</strong>
    <ol style={{ margin: '0.25rem 0 0', paddingLeft: '1.25rem' }}>
      <li>In the Meraki Dashboard, click your name (top right) &gt; My profile.</li>
      <li>
        Under &quot;API access&quot;, click &quot;Generate new API key&quot;. Copy it at once: the Dashboard shows it
        only once.
      </li>
      <li>API access must be enabled for the organization: Organization &gt; Settings &gt; Dashboard API access.</li>
    </ol>
    <strong style={{ display: 'block', marginTop: '0.5rem' }}>Organization ID</strong>
    <ol style={{ margin: '0.25rem 0 0', paddingLeft: '1.25rem' }}>
      <li>The footer of every Dashboard page shows the organization ID.</li>
      <li>Or open Organization &gt; Settings; the ID is shown next to the organization name.</li>
      <li>
        Or leave this field empty: if the key sees exactly one organization, Plexus detects it. If it sees several,
        save, then click Test Key on the source: it lists each organization with its ID, so you can edit the entry and
        paste the right one.
      </li>
    </ol>
  </details>
);

const MERAKI: SourceFormConfig = {
  noun: 'Meraki Organization',
  addLabel: 'Add Organization',
  idPrefix: 'meraki',
  ...merakiForm,
  blocks: [
    { kind: 'fields', fields: [{ ...NAME_FIELD, placeholder: 'Acme Corp' }] },
    {
      kind: 'fields',
      fields: [
        {
          name: 'secret',
          label: 'Dashboard API key',
          type: 'password',
          required: 'create',
          help: 'A read-only organization admin key is sufficient. Plexus only issues GET requests and stores the key encrypted; it is never shown again.',
        },
      ],
    },
    {
      kind: 'fields',
      columns: 2,
      fields: [
        { name: 'org_id', label: 'Organization ID', placeholder: 'Auto-detect if the key sees one organization' },
        { name: 'base_url', label: 'API base URL', type: 'url', placeholder: DEFAULT_BASE_URL },
      ],
    },
    { kind: 'node', content: MERAKI_KEY_HELP },
    { kind: 'heading', text: 'Scope' },
    {
      kind: 'fields',
      columns: 2,
      fields: [
        { name: 'network_tags', label: 'Only networks tagged', placeholder: 'All networks (comma-separated tags to limit)' },
        { name: 'network_name_contains', label: 'Only networks named like', placeholder: 'All networks' },
      ],
    },
    { kind: 'heading', text: 'Data to collect' },
    toggleFields(OPTION_TOGGLES),
    {
      kind: 'fields',
      maxWidth: 260,
      fields: [{ name: 'requests_per_second', label: 'API requests per second (1-10)', type: 'number', min: 1, max: 10 }],
    },
  ],
};

const CATO: SourceFormConfig = {
  noun: 'Cato Account',
  addLabel: 'Add Account',
  idPrefix: 'cato',
  ...catoForm,
  blocks: [
    { kind: 'fields', fields: [{ ...NAME_FIELD, placeholder: 'Acme Corp Cato' }] },
    {
      kind: 'fields',
      columns: 2,
      fields: [
        {
          name: 'org_id',
          label: 'Account ID',
          required: true,
          placeholder: 'The number in the Cato Management Application URL',
        },
        { name: 'secret', label: 'API key', type: 'password', required: 'create' },
      ],
    },
    {
      kind: 'note',
      content:
        'A key with View permission is sufficient. Plexus only sends read queries and stores the key encrypted; it is never shown again.',
    },
    {
      kind: 'fields',
      fields: [
        {
          name: 'base_url',
          label: 'API URL',
          type: 'url',
          placeholder: CATO_BASE_URL,
          help: 'Change this only if your account is on a regional Cato API host (for example api.us1.catonetworks.com).',
        },
      ],
    },
    { kind: 'heading', text: 'Scope' },
    { kind: 'fields', fields: [{ name: 'site_name_contains', label: 'Only sites named like', placeholder: 'All sites' }] },
    {
      kind: 'fields',
      fields: [
        {
          name: 'default_user_range',
          label: 'Default remote user range',
          placeholder: '10.41.0.0/16',
          help: 'The Default IP Range under Access > IP Allocation Policy; the Cato API does not report it. IPAM lists it as a VPN pool. Separate several networks with commas. Empty: the Cato default, 10.41.0.0/16, is assumed.',
        },
      ],
    },
    { kind: 'heading', text: 'Data to collect' },
    toggleFields(CATO_OPTION_TOGGLES),
  ],
};

const FMC: SourceFormConfig = {
  noun: 'Cisco FMC',
  addLabel: 'Add FMC',
  idPrefix: 'fmc',
  ...fmcForm,
  blocks: [
    {
      kind: 'note',
      content:
        'The Firewall Management Center that manages your FTDs. Plexus reads devices, interfaces, routing, NAT, access control, site-to-site and remote access VPN over the FMC REST API (read-only).',
    },
    { kind: 'fields', fields: [{ ...NAME_FIELD, placeholder: 'Production FMC' }] },
    {
      kind: 'fields',
      columns: 2,
      fields: [
        {
          name: 'base_url',
          label: 'FMC address',
          type: 'url',
          required: true,
          placeholder: FMC_URL_PLACEHOLDER,
          help: 'https only, host (and port) without a path.',
        },
        {
          name: 'org_id',
          label: 'Domain',
          placeholder: 'Global',
          help: 'A domain name (Global/Branch) or UUID. Blank reads the Global domain.',
        },
      ],
    },
    {
      kind: 'fields',
      columns: 2,
      fields: [
        { name: 'username', label: 'API username', required: true, placeholder: 'plexus-readonly', autoComplete: 'off' },
        { name: 'secret', label: 'Password', type: 'password', required: 'create' },
      ],
    },
    certificateField('Verify the FMC certificate', 'an FMC'),
    {
      kind: 'note',
      content:
        'Use a dedicated FMC user whose role allows REST API access. Plexus only sends GET requests, never deploys or edits anything, and stores the password encrypted; it is never shown again. An FMC allows about 120 API requests per minute per user, so give this user to Plexus alone.',
    },
    { kind: 'heading', text: 'Scope' },
    {
      kind: 'fields',
      fields: [{ name: 'device_name_contains', label: 'Only devices named like', placeholder: 'All devices' }],
    },
    { kind: 'heading', text: 'Data to collect' },
    toggleFields(FMC_OPTION_TOGGLES),
  ],
};

const PANORAMA: SourceFormConfig = {
  noun: 'Palo Alto Panorama',
  addLabel: 'Add Panorama',
  idPrefix: 'panorama',
  ...panoramaForm,
  blocks: [
    {
      kind: 'note',
      content:
        'The Panorama that manages your Palo Alto Networks firewalls. Plexus reads device groups, templates, interfaces, routing, security and NAT rules, site-to-site VPN and GlobalProtect over the Panorama API (read-only).',
    },
    { kind: 'fields', fields: [{ ...NAME_FIELD, placeholder: 'Production Panorama' }] },
    {
      kind: 'fields',
      columns: 2,
      fields: [
        {
          name: 'base_url',
          label: 'Panorama address',
          type: 'url',
          required: true,
          placeholder: PANORAMA_URL_PLACEHOLDER,
          help: 'https only, host (and port) without a path.',
        },
        {
          name: 'org_id',
          label: 'Device group',
          placeholder: 'All device groups',
          help: 'Blank reads every device group; a name limits the collection to that device group and its children.',
        },
      ],
    },
    {
      kind: 'fields',
      columns: 2,
      fields: [
        {
          name: 'username',
          label: 'Username',
          placeholder: 'plexus-readonly',
          autoComplete: 'off',
          help: 'Leave blank to sign in with an API key',
        },
        { name: 'secret', label: 'Password / API key', type: 'password', required: 'create' },
      ],
    },
    certificateField('Verify the Panorama certificate', 'a Panorama'),
    {
      kind: 'note',
      content:
        'Use a dedicated Panorama administrator with a read-only role that allows XML API access. With a username, enter its password; without one, enter a PAN-OS API key. Plexus only reads, never commits or edits anything, and stores the secret encrypted; it is never shown again.',
    },
    { kind: 'heading', text: 'Scope' },
    {
      kind: 'fields',
      fields: [{ name: 'device_name_contains', label: 'Only devices whose name contains', placeholder: 'All devices' }],
    },
    { kind: 'heading', text: 'Data to collect' },
    toggleFields(PANORAMA_OPTION_TOGGLES),
  ],
};

const APPGATE: SourceFormConfig = {
  noun: 'Appgate SDP',
  addLabel: 'Add Appgate',
  idPrefix: 'appgate',
  ...appgateForm,
  blocks: [
    {
      kind: 'note',
      content:
        'An Appgate SDP collective. Plexus reads Controllers, Gateways and the other appliances, sites, policies, entitlements, IP pools and the users connected right now over the Controller admin API (read-only).',
    },
    { kind: 'fields', fields: [{ ...NAME_FIELD, placeholder: 'Acme Appgate SDP' }] },
    {
      kind: 'fields',
      columns: 2,
      fields: [
        {
          name: 'base_url',
          label: 'Controller address',
          type: 'url',
          required: true,
          placeholder: APPGATE_URL_PLACEHOLDER,
          help: (
            <>
              Admin interface of a Controller; <code>/admin</code> is added by Plexus
            </>
          ),
        },
        {
          name: 'org_id',
          label: 'Identity provider',
          placeholder: 'local',
          help: 'The identity provider the admin user signs in with',
        },
      ],
    },
    {
      kind: 'fields',
      columns: 2,
      fields: [
        { name: 'username', label: 'Username', required: true, placeholder: 'plexus-readonly', autoComplete: 'off' },
        {
          name: 'secret',
          label: 'Password',
          type: 'password',
          required: 'create',
          help: 'MFA must be disabled for this API user',
        },
      ],
    },
    certificateField('Verify the Controller certificate', 'a Controller'),
    {
      kind: 'note',
      content:
        'Use a dedicated admin user with a read-only admin role. Plexus only reads, never changes anything, and stores the password encrypted; it is never shown again.',
    },
    { kind: 'heading', text: 'Scope' },
    { kind: 'fields', fields: [{ name: 'site_name_contains', label: 'Only sites named like', placeholder: 'All sites' }] },
    { kind: 'heading', text: 'Data to collect' },
    toggleFields(APPGATE_OPTION_TOGGLES),
  ],
};

const OPNSENSE: SourceFormConfig = {
  noun: 'OPNsense firewall',
  addLabel: 'Add OPNsense',
  idPrefix: 'opnsense',
  ...opnsenseForm,
  blocks: [
    {
      kind: 'note',
      content:
        'An OPNsense firewall. Plexus reads its interfaces, gateways, VPN tunnels, routes, firmware version and security audit over the OPNsense API (read-only), and can store its configuration as a config backup.',
    },
    { kind: 'fields', fields: [{ ...NAME_FIELD, placeholder: 'Branch firewall' }] },
    {
      kind: 'fields',
      fields: [
        {
          name: 'base_url',
          label: 'Firewall address',
          type: 'url',
          required: true,
          placeholder: OPNSENSE_URL_PLACEHOLDER,
          help: 'https only, the web GUI host (and port) without a path.',
        },
      ],
    },
    {
      kind: 'fields',
      columns: 2,
      fields: [
        { name: OPNSENSE_KEY_FIELD, label: 'API key', type: 'password', required: 'create' },
        { name: OPNSENSE_SECRET_FIELD, label: 'API secret', type: 'password', required: 'create' },
      ],
    },
    {
      kind: 'note',
      content:
        'System > Access > Users > API keys. Use a user limited to read privileges. Plexus only reads, never changes anything, and stores the key and secret encrypted; they are never shown again. To keep the stored credential, leave both blank.',
    },
    certificateField('Verify the TLS certificate', 'a firewall'),
    { kind: 'heading', text: 'Data to collect' },
    toggleFields(OPNSENSE_OPTION_TOGGLES),
  ],
};

const CA_FIELD: SourceField = {
  name: 'ca_pem',
  label: 'CA certificate (optional)',
  type: 'textarea',
  placeholder: '-----BEGIN CERTIFICATE-----',
  help: 'Only when the server certificate is signed by your own CA: paste that CA certificate in PEM form. Plexus always checks the certificate; the check cannot be turned off. Saving another certificate needs the password again.',
};

function fabricFields(label: string, placeholder: string): SourceFormBlock[] {
  return [
    { kind: 'fields', fields: [{ ...NAME_FIELD, placeholder: 'East fabric' }] },
    {
      kind: 'fields',
      fields: [{
        name: 'base_url', label, type: 'url', required: true, placeholder,
        help: 'HTTPS host and optional port. Enter the password again if you change the address or CA certificate.',
      }],
    },
    {
      kind: 'fields', columns: 2,
      fields: [
        { name: 'username', label: 'Username', required: true, autoComplete: 'off' },
        { name: 'secret', label: 'Password', type: 'password', required: 'create' },
      ],
    },
    { kind: 'fields', fields: [CA_FIELD] },
  ];
}

const ACI: SourceFormConfig = {
  noun: 'Cisco ACI',
  addLabel: 'Add Cisco ACI',
  idPrefix: 'aci',
  ...fabricForm('cisco_aci'),
  blocks: [
    {
      kind: 'note',
      content: (
        <>
          Use a local read-only APIC account with fabric inventory access and a direct HTTPS connection.
          Plexus verifies the server certificate and stores the password encrypted. Changing the APIC address,
          login or trusted CA clears configuration history, availability, health scores and fault entries.{' '}
          <GuideLink guide="Cisco-ACI#account-and-permissions" newTab>
            Account and permissions (new tab)
          </GuideLink>
        </>
      ),
    },
    ...fabricFields('APIC address', 'https://apic.example.com'),
  ],
};

const SDWAN: SourceFormConfig = {
  noun: 'Cisco Catalyst SD-WAN',
  addLabel: 'Add Cisco Catalyst SD-WAN',
  idPrefix: 'sdwan',
  ...fabricForm('cisco_sdwan'),
  blocks: [
    {
      kind: 'note',
      content: (
        <>
          Use a local read-only account on single-tenant Manager 20.18.1. Plexus checks the server certificate
          and stores the password encrypted.{' '}
          <GuideLink guide="Cisco-Catalyst-SD-WAN#where-it-connects-and-what-you-need" newTab>
            Account and permissions (new tab)
          </GuideLink>
        </>
      ),
    },
    ...fabricFields('Manager address', 'https://manager.example.com'),
  ],
};

const BIGIP: SourceFormConfig = {
  noun: 'F5 BIG-IP',
  addLabel: 'Add F5 BIG-IP',
  idPrefix: 'bigip',
  ...bigipForm,
  blocks: [
    {
      kind: 'note',
      content: (
        <>
          Use a read-only account with iControl REST access to the partitions you want to collect.
          Plexus reads the appliance and its peers and stores the password encrypted.{' '}
          <GuideLink guide="F5-BIG-IP#where-it-is-and-what-you-need" newTab>Account and permissions (new tab)</GuideLink>
        </>
      ),
    },
    { kind: 'fields', fields: [{ ...NAME_FIELD, placeholder: 'East load balancer' }] },
    {
      kind: 'fields',
      fields: [{
        name: 'base_url', label: 'BIG-IP management address', type: 'url', required: true,
        placeholder: 'https://bigip-a.example.com',
        help: 'HTTPS host and optional port. Saving another address needs the password again.',
      }],
    },
    {
      kind: 'fields', columns: 2,
      fields: [
        { name: 'username', label: 'Username', required: true, autoComplete: 'off' },
        { name: 'secret', label: 'Password', type: 'password', required: 'create' },
      ],
    },
    {
      kind: 'fields',
      fields: [
        { name: 'login_provider', label: 'Login provider', placeholder: 'tmos', help: 'Leave as tmos unless your account uses another provider.' },
        CA_FIELD,
        {
          name: 'org_id', label: 'Chassis ID', placeholder: 'Filled in on the first collection', autoComplete: 'off',
          help: 'Plexus stops collecting if another appliance answers. Clear this value to confirm a replacement.',
        },
      ],
    },
  ],
};

const VSPHERE: SourceFormConfig = {
  noun: 'VMware vCenter or ESXi host',
  addLabel: 'Add vSphere source',
  idPrefix: 'vsphere',
  ...vsphereForm,
  blocks: [
    {
      kind: 'note',
      content:
        'A VMware vCenter, or one ESXi host on its own. Plexus signs in with a read-only account and reads the data centers, clusters, hosts, virtual machines, datastores and virtual switches. It never changes anything on the server.',
    },
    { kind: 'fields', fields: [{ ...NAME_FIELD, placeholder: 'Acme vCenter' }] },
    {
      kind: 'fields',
      fields: [
        {
          name: 'base_url',
          label: 'vCenter or ESXi address',
          type: 'url',
          required: true,
          placeholder: VSPHERE_URL_PLACEHOLDER,
          help: 'https only, the host (and port) without a path. Saving another address needs the password again.',
        },
      ],
    },
    {
      kind: 'fields',
      columns: 2,
      fields: [
        {
          name: 'username',
          label: 'Username',
          required: true,
          placeholder: 'plexus-reader@vsphere.local',
          autoComplete: 'off',
        },
        { name: 'secret', label: 'Password', type: 'password', required: 'create' },
      ],
    },
    {
      kind: 'note',
      content:
        'Use a dedicated account with the Read-only role at the top of the inventory, applied to everything below. Plexus stores the password encrypted; it is never shown again.',
    },
    {
      kind: 'fields',
      fields: [
        CA_FIELD,
        {
          name: 'org_id',
          label: 'vCenter instance ID',
          placeholder: 'Filled in when the vCenter first answers',
          autoComplete: 'off',
          help: 'Once set, Plexus refuses any other server that answers at this address. Clear it after you replace the vCenter. It stays empty for an ESXi host.',
        },
      ],
    },
  ],
};

/** Scheduled collection, the same for every provider. */
const SCHEDULE_BLOCKS: SourceFormBlock[] = [
  { kind: 'heading', text: 'Scheduled collection' },
  {
    kind: 'fields',
    fields: [
      {
        name: 'auto_collect',
        label: 'Auto-collect',
        type: 'checkbox',
        help: 'Collect this source on a schedule, so its map and availability stay current. Off: only Collect Now collects it.',
      },
    ],
  },
  {
    kind: 'fields',
    maxWidth: 320,
    fields: [
      {
        name: 'collect_interval_minutes',
        label: 'Interval (minutes)',
        type: 'number',
        min: 0,
        max: 1440,
        help: '0 uses the default interval set in the Sources dialog. Otherwise 5 to 1440 minutes.',
      },
    ],
  },
];

/** Status-only reads between collections: the sources that have one (Meraki, Cato). */
const STATUS_BLOCKS: SourceFormBlock[] = [
  {
    kind: 'fields',
    maxWidth: 320,
    fields: [
      {
        name: 'status_interval_seconds',
        label: 'Status read interval (s)',
        type: 'text',
        placeholder: 'Default',
        help: 'How often the state of its devices, uplinks and tunnels is read between collections. Blank uses the Source status interval of Settings > Monitoring; 0 turns status reads off for this source.',
      },
    ],
  },
];

function withSchedule(config: SourceFormConfig, statusRead = false): SourceFormConfig {
  return { ...config, blocks: [...config.blocks, ...SCHEDULE_BLOCKS, ...(statusRead ? STATUS_BLOCKS : [])] };
}

export const SOURCE_FORM_CONFIGS: Record<CloudProvider, SourceFormConfig> = {
  meraki: withSchedule(MERAKI, true),
  cato: withSchedule(CATO, true),
  fmc: withSchedule(FMC),
  panorama: withSchedule(PANORAMA),
  appgate: withSchedule(APPGATE),
  opnsense: withSchedule(OPNSENSE),
  vsphere: withSchedule(VSPHERE),
  bigip: withSchedule(BIGIP),
  cisco_sdwan: withSchedule(SDWAN),
  cisco_aci: withSchedule(ACI),
};

/** Every field of a form, for the required-field check. */
export function sourceFormFields(config: SourceFormConfig): SourceField[] {
  return config.blocks.flatMap((b) => (b.kind === 'fields' ? b.fields : []));
}
