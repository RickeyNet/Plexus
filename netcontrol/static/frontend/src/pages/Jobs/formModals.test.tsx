import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import { PlaybookFormModal } from './PlaybookFormModal';
import { TemplateFormModal } from './TemplateFormModal';

const loaded = (data: unknown) => ({ data, isPending: false, isError: false, error: null });
const mutation = { isPending: false, mutate: () => {} };

// The real Modal portals into document.body, which the node test environment
// has none of; render it in place.
vi.mock('@/components/Modal', () => ({
  Modal: ({ isOpen, children }: { isOpen: boolean; children: ReactNode }) =>
    isOpen ? <div role="dialog">{children}</div> : null,
}));
// The editor needs a DOM; a textarea shows the text it was given.
vi.mock('@uiw/react-codemirror', () => ({
  default: ({ value }: { value: string }) => <textarea value={value} readOnly />,
  EditorView: { contentAttributes: { of: () => [] } },
}));
vi.mock('./PlaybookInputsEditor', () => ({ InputSchemaEditor: () => null, JobPermissionsEditor: () => null }));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: { role: 'operator' } }) }));
vi.mock('@/api/settings', () => ({ useAccessGroups: () => loaded([]) }));
// Both records are already in the query cache: the first render has their
// data, the same object on every render as the query client gives it.
const records = vi.hoisted(() => ({
  playbook: { id: 4, name: 'collect-facts', filename: 'collect_facts.py', type: 'python', description: 'Gathers facts', content: 'print(1)', tags: [] },
  template: { id: 9, name: 'snmp-user', description: 'SNMPv3 user', content: 'snmp-server user ops', device_type: '' },
}));
vi.mock('@/api/jobs', () => ({
  usePlaybook: () => loaded(records.playbook),
  useCreatePlaybook: () => mutation,
  useUpdatePlaybook: () => mutation,
  useTemplate: () => loaded(records.template),
  useCreateTemplate: () => mutation,
  useUpdateTemplate: () => mutation,
}));

describe('edit dialogs mounted with a cached record', () => {
  it('fills the task form', () => {
    const html = renderToStaticMarkup(<PlaybookFormModal mode="edit" playbookId={4} onClose={() => {}} />);
    expect(html).toContain('value="collect-facts"');
    expect(html).toContain('value="collect_facts.py"');
  });

  it('fills the instruction form', () => {
    const html = renderToStaticMarkup(<TemplateFormModal mode="edit" templateId={9} onClose={() => {}} />);
    expect(html).toContain('value="snmp-user"');
    expect(html).toContain('snmp-server user ops');
  });
});
