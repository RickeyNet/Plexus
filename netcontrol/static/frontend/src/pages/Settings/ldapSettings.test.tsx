import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';

import type { AuthConfig } from '@/api/settings';

import { LdapPanel } from './AuthTab';

const LDAP = {
  enabled: true,
  server: 'ldap.example.com',
  port: 636,
  use_ssl: true,
  use_starttls: false,
  tls_verify: 'demand',
  ca_cert_file: '',
  bind_dn: 'CN=svc,DC=example,DC=com',
  bind_password: '',
  base_dn: 'DC=example,DC=com',
  user_search_filter: '(sAMAccountName={username})',
  admin_group_dn: '',
  timeout: 10,
  fallback_to_local: true,
  fallback_on_reject: false,
  default_group_ids: [],
};

function render(ldap: Record<string, unknown>): string {
  const draft = { ldap } as unknown as AuthConfig;
  return renderToStaticMarkup(<MemoryRouter><LdapPanel draft={draft} setDraft={() => {}} groups={[]} /></MemoryRouter>);
}

function recheckInput(html: string): string {
  const id = /<label class="form-label" for="([^"]+)">Directory re-check \(min\)<\/label>/.exec(html)?.[1];
  expect(id).toBeTruthy();
  const input = new RegExp(`<input id="${id}"[^>]*>`).exec(html)?.[0];
  expect(input).toBeTruthy();
  return input ?? '';
}

describe('LDAP directory re-check field', () => {
  it('shows the saved interval with its help text', () => {
    const html = render({ ...LDAP, recheck_interval_minutes: 15 });
    expect(recheckInput(html)).toContain('value="15"');
    expect(html).toContain('0 turns it off');
  });

  it('shows the default when the setting is not saved yet', () => {
    const input = recheckInput(render(LDAP));
    expect(input).toContain('value="60"');
    expect(input).toContain('min="0"');
    expect(input).toContain('max="1440"');
  });
});
