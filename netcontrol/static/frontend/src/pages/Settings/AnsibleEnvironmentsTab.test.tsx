// An unsuccessful check must show the installed versions, not echo the expected pins.
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderToStaticMarkup } from 'react-dom/server';
import { expect, it } from 'vitest';

import type { AnsibleEnvironment } from '@/api/ansibleEnvironments';
import { DialogContext } from '@/components/DialogProvider-context';

import { AnsibleEnvironmentsTab } from './AnsibleEnvironmentsTab';

function render(id: number) {
  const client = new QueryClient();
  const row: AnsibleEnvironment = {
    id, name: id === 0 ? 'Built-in' : 'Read only', description: '', version: 2, revision: 3,
    digest: 'a'.repeat(64), used_by: ['Read ports'], checked_at: '2026-12-01 10:00:00',
    pins: { ansible_core: '2.22.1', collections: ['ansible.utils==6.1.1'], packages: [] },
    check_result: {
      ok: false, error: 'Collections differ.', ansible_core: '2.21.0', collections: ['ansible.utils==6.0.0'],
    },
  };
  client.setQueryData(['ansible-environments'], { environments: [row] });
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <DialogContext.Provider value={{ confirm: async () => false, alert: async () => {} }}>
        <AnsibleEnvironmentsTab />
      </DialogContext.Provider>
    </QueryClientProvider>,
  );
}

it('shows the task and failed check readings separately from the editable pins', () => {
  const html = render(5);
  expect(html).toContain('Used by tasks: Read ports');
  expect(html).toContain('Check failed');
  expect(html).toContain('Installed Ansible: 2.21.0');
  expect(html).toContain('Installed collections: ansible.utils==6.0.0');
  expect(html).toContain('ansible.utils==6.1.1');
  expect(html).toContain('>Edit<');
  expect(html).toContain('>Delete<');
});

it('allows checking and copying Built-in but not overwriting or removing it', () => {
  const html = render(0);
  expect(html).toContain('>New environment<');
  expect(html).toContain('>Check<');
  expect(html).toContain('>Copy<');
  expect(html).not.toContain('>Edit<');
  expect(html).not.toContain('>Delete<');
});
