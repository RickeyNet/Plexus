/** Manage named sets of pins and see what the isolated runner actually found. */
import { useId, useState } from 'react';

import {
  type AnsibleEnvironment,
  useAnsibleEnvironments,
  useCheckEnvironment,
  useDeleteEnvironment,
  useSaveEnvironment,
} from '@/api/ansibleEnvironments';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { Disclosure } from '@/components/Disclosure';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';
import { QueryError } from '@/components/QueryError';
import { useConfirmDelete } from '@/components/useConfirmDelete';
import { formatBackendDateTime } from '@/lib/datetime';

import { SectionCard } from './SectionCard';

type Editor = { source?: AnsibleEnvironment; copy?: boolean };

function EnvironmentModal({ source, copy, close }: Editor & { close: () => void }) {
  const id = useId();
  const editing = copy ? undefined : source;
  const save = useSaveEnvironment();
  const [name, setName] = useState(editing?.name ?? '');
  const [description, setDescription] = useState(source?.description ?? '');
  const [core, setCore] = useState(source?.pins.ansible_core ?? '');
  const [collections, setCollections] = useState(source?.pins.collections.join('\n') ?? '');
  const [packages, setPackages] = useState(source?.pins.packages.join('\n') ?? '');
  const lines = (value: string) => value.split('\n').map((line) => line.trim()).filter(Boolean);
  const submit = () => save.mutate({
    editing,
    draft: {
      name, description,
      pins: { ansible_core: core.trim(), collections: lines(collections), packages: lines(packages) },
    },
  }, { onSuccess: close });
  const cancel = () => { if (!save.isPending) close(); };

  return (
    <Modal
      isOpen onClose={cancel} size="medium"
      title={editing ? `Edit ${editing.name}` : copy ? 'Copy environment' : 'New environment'}
      footer={<ModalActions onClose={cancel} formId={id} primaryLabel="Save" primaryBusy={save.isPending} />}
    >
      <ModalForm id={id} onSubmit={submit} disabled={save.isPending} className="stack">
        {editing && <p>Changing pins creates a new version. Earlier versions keep their original pins.</p>}
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-name`}>Name</label>
          <input id={`${id}-name`} className="form-input" value={name} maxLength={100} required
            onChange={(e) => setName(e.target.value)} />
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-description`}>Description (optional)</label>
          <input id={`${id}-description`} className="form-input" value={description} maxLength={1000}
            onChange={(e) => setDescription(e.target.value)} />
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-core`}>Ansible core version</label>
          <input id={`${id}-core`} className="form-input" value={core} placeholder="2.22.1" required
            onChange={(e) => setCore(e.target.value)} />
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-collections`}>Collections</label>
          <textarea id={`${id}-collections`} className="form-input" rows={5} value={collections}
            onChange={(e) => setCollections(e.target.value)} placeholder={'ansible.netcommon==8.8.0\nansible.utils==6.1.1'} />
          <div className="form-help">One namespace.name==version per line. Include dependencies.</div>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-packages`}>Python packages</label>
          <textarea id={`${id}-packages`} className="form-input" rows={3} value={packages}
            onChange={(e) => setPackages(e.target.value)} placeholder="requests==2.34.2" />
          <div className="form-help">One name==version per line. No URLs, paths, options or ranges.</div>
        </div>
        <p className="form-help">
          Saving records the pins. Check needs a matching image on the runner. System packages, sources
          requiring passwords and multi-file playbooks are not supported.
        </p>
        {save.error && <Callout tone="danger">{save.error.message}</Callout>}
      </ModalForm>
    </Modal>
  );
}

function EnvironmentSection({ row, open }: { row: AnsibleEnvironment; open: (editor: Editor) => void }) {
  const check = useCheckEnvironment();
  const remove = useDeleteEnvironment();
  const confirmDelete = useConfirmDelete();
  const busy = check.isPending || remove.isPending;
  const result = row.check_result;
  return (
    <SectionCard
      title={`${row.name} · Version ${row.version}`}
      description={row.description}
      actions={
        <>
          <BusyButton className="btn btn-sm btn-secondary" busy={check.isPending} busyLabel="Checking…"
            disabled={remove.isPending} onClick={() => check.mutate(row)}>Check</BusyButton>
          <button className="btn btn-sm btn-secondary" onClick={() => open({ source: row, copy: true })}>Copy</button>
          {row.id !== 0 && (
            <>
              <button className="btn btn-sm btn-secondary" disabled={busy} onClick={() => open({ source: row })}>Edit</button>
              <BusyButton className="btn btn-sm btn-danger" busy={remove.isPending} disabled={check.isPending}
                onClick={() => void confirmDelete('environment', row.name, () => remove.mutateAsync(row))}>Delete</BusyButton>
            </>
          )}
        </>
      }
    >
      <div className="stack stack-sm" style={{ overflowWrap: 'anywhere' }}>
        <Disclosure title="Pinned content" summary={`Ansible ${row.pins.ansible_core}`}>
          <p>Collections: {row.pins.collections.join(', ') || 'None'}</p>
          <p>Python packages: {row.pins.packages.join(', ') || 'None'}</p>
          <p>Content digest: <code>{row.digest}</code></p>
        </Disclosure>
        {row.used_by.length > 0 && <p>Used by tasks: {row.used_by.join(', ')}</p>}
        {check.error && <Callout tone="danger">{check.error.message}</Callout>}
        {result ? (
          <Callout tone={result.ok ? 'success' : 'danger'}
            title={`${result.ok ? 'Check passed' : 'Check failed'} · ${formatBackendDateTime(row.checked_at)}`}>
            {result.server && <div>Server: {result.server}</div>}
            {result.error && <div>{result.error}</div>}
            {result.ansible_core && <div>Installed Ansible: {result.ansible_core}</div>}
            {result.collections && <div>Installed collections: {result.collections.join(', ') || 'None'}</div>}
          </Callout>
        ) : <span className="text-muted">Not checked</span>}
      </div>
    </SectionCard>
  );
}

export function AnsibleEnvironmentsTab() {
  const query = useAnsibleEnvironments();
  const [editor, setEditor] = useState<Editor | null>(null);
  if (!query.data) {
    return query.isError ? <QueryError what="Ansible environments" query={query} /> : <LoadingState />;
  }
  return (
    <div className="stack">
      <div>
        <button type="button" className="btn btn-primary" onClick={() => setEditor({})}>New environment</button>
      </div>
      {query.isError && <QueryError what="Ansible environments" query={query} />}
      {query.data.environments.map((row) => <EnvironmentSection key={row.id} row={row} open={setEditor} />)}
      {editor && <EnvironmentModal {...editor} close={() => setEditor(null)} />}
    </div>
  );
}
