// Monitoring > Configure > Device definitions. Keep the row opened for
// editing (including its concurrency token) separate from list refreshes.
import { useId, useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import {
  definitionPath, useChangeDefinition, useDefinitionDiff, useDefinitionText, useDeviceDefinitions, useTestDefinition,
  type DefinitionHost, type DefinitionPreview, type DeviceDefinition,
} from '@/api/deviceDefinitions';
import { Callout } from '@/components/Callout';
import { DeviceLink } from '@/components/DeviceLink';
import { useDialogs } from '@/components/DialogProvider-context';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';
import { PageHelp } from '@/components/PageHelp';
import { QueryError } from '@/components/QueryError';
import { useConfirmDelete } from '@/components/useConfirmDelete';

const example = `schema: 1
key: example_switch
revision: 1
title: Example switch
vendor: Example
device_type: example_switch
match:
  sys_descr_any: [example]
`;

type Editor = { initial: string } | { row: DeviceDefinition };

export function DeviceDefinitionsTab() {
  const admin = useAuthStatus().data?.role === 'admin';
  const query = useDeviceDefinitions();
  const change = useChangeDefinition();
  const { confirm } = useDialogs();
  const remove = useConfirmDelete();
  const [editor, setEditor] = useState<Editor | null>(null);
  const [comparison, setComparison] = useState<DeviceDefinition | null>(null);
  const [importError, setImportError] = useState('');
  const [reading, setReading] = useState(false);
  const { definitions, hosts } = query.data ?? { definitions: [], hosts: [] };
  const custom = new Set(definitions.filter(d => d.source === 'custom').map(d => d.key));
  const byType = new Map<string, DefinitionHost[]>();
  for (const host of hosts) {
    const key = host.device_type?.trim().toLowerCase() ?? '';
    const list = byType.get(key) ?? [];
    list.push(host);
    byType.set(key, list);
  }

  async function importFile(file: File) {
    setImportError('');
    if (file.size > 65536) {
      setImportError('A definition is at most 64 KB.');
      return;
    }
    setReading(true);
    try {
      const text = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer());
      setEditor({ initial: text });
    } catch {
      setImportError('Could not read this file. Choose a UTF-8 YAML file.');
    } finally {
      setReading(false);
    }
  }

  async function toggle(row: DeviceDefinition, count: number) {
    const action = row.enabled ? 'Disable' : 'Enable';
    if (await confirm({
      title: `${action} device definition`,
      message: `${action} "${row.title}" for ${count} ${count === 1 ? 'device' : 'devices'}? ` +
        (row.enabled ? 'Subsequent polls will use the fallback rules.' : 'This replaces the current rules for these types.'),
      confirmLabel: action,
    })) change.mutate({ action: 'toggle', row });
  }

  return (
    <div className="stack">
      <PageHelp variant="heading" pageKey="device-definitions" title="SNMP device definitions"
        text="Definitions identify devices during discovery and tell the poller what to read for each device type. New definitions start disabled. Custom copies are kept across upgrades."
        guide="Monitoring#device-definitions" />
      <div className="toolbar">
        {admin && <>
          <button className="btn btn-primary" disabled={reading} onClick={() => setEditor({ initial: example })}>
            Add definition
          </button>
          <label className="form-label">Import YAML{' '}
            <input type="file" accept=".yaml,.yml" disabled={reading} onChange={event => {
              const file = event.target.files?.[0];
              event.target.value = '';
              if (file) void importFile(file);
            }} />
          </label>
        </>}
      </div>
      {query.error && <QueryError what="device definitions" query={query} />}
      {(query.isPending || reading) && <LoadingState />}
      {importError && <Callout tone="danger">{importError}</Callout>}
      {change.error && <Callout tone="danger">{change.error.message}</Callout>}
      {query.data && !definitions.length && <div className="empty-state">No device definitions yet.</div>}
      {definitions.map(row => {
        const own = row.source === 'custom';
        const used = row.active_types.flatMap(type => byType.get(type) ?? []);
        const count = row.types.reduce((n, type) => n + (byType.get(type)?.length ?? 0), 0);
        const newer = row.builtin_revision != null && row.based_on_revision != null &&
          row.builtin_revision > row.based_on_revision;
        return (
          <section key={`${row.source}:${row.key}`} className="card stack">
            <div className="toolbar">
              <strong>{row.title}</strong>
              <span className="badge badge-info">{own ? 'Custom' : 'Built-in'} · Revision {row.revision}</span>
              {own && <span>{row.problem ? 'Not loaded' : row.enabled ? 'Enabled' : 'Disabled'}</span>}
              <code>{row.key}</code>
            </div>
            <div>Device types: {row.types.join(', ') || 'Unavailable'}</div>
            {row.problem && <Callout tone="danger">{row.problem}</Callout>}
            {Object.entries(row.replaced_by).map(([type, title]) =>
              <div key={type}>Replaced for {type} by {title}</div>)}
            {own && row.same_match.length > 0 &&
              <Callout tone="warning">Same discovery match as {row.same_match.join(', ')}.</Callout>}
            {newer && <Callout tone="warning">
              The built-in changed since your copy (revision {row.based_on_revision} to {row.builtin_revision}).
            </Callout>}
            {used.length ? (
              <details>
                <summary>Used by {used.length} {used.length === 1 ? 'device' : 'devices'}</summary>
                <ul>{used.map(host => (
                  <li key={host.id}><DeviceLink hostId={host.id} name={host.hostname} address={host.ip_address} /></li>
                ))}</ul>
              </details>
            ) : <span className="text-muted">No devices using this definition</span>}
            <div className="toolbar">
              <a className="btn btn-secondary" href={`/api${definitionPath(row)}`} download={`${row.key}.yaml`}>Export</a>
              {own && row.builtin_revision != null &&
                <button className="btn btn-secondary" onClick={() => setComparison(row)}>Compare with built-in</button>}
              {admin && (own || !custom.has(row.key)) &&
                <button className="btn btn-secondary" disabled={reading} onClick={() => setEditor({ row })}>
                  {own ? 'Edit' : 'Customise'}
                </button>}
              {admin && own && <>
                <button className="btn btn-secondary" disabled={change.isPending || (!row.enabled && !!row.problem)}
                  onClick={() => void toggle(row, count)}>{row.enabled ? 'Disable' : 'Enable'}</button>
                <button className="btn btn-danger" disabled={change.isPending}
                  onClick={() => void remove('definition', row.title, () => change.mutateAsync({ action: 'delete', row }),
                    row.enabled ? `${used.length} devices will fall back to other rules.` : '')}>Delete</button>
              </>}
            </div>
          </section>
        );
      })}
      {admin && editor && <EditorModal editor={editor} hosts={hosts} close={() => setEditor(null)} />}
      {comparison && <Comparison row={comparison} close={() => setComparison(null)} />}
    </div>
  );
}

function Comparison({ row, close }: { row: DeviceDefinition; close: () => void }) {
  const query = useDefinitionDiff(row);
  return (
    <Modal isOpen onClose={close} title={`${row.title}: custom (−) and built-in (+)`} size="medium">
      {query.isPending ? <LoadingState /> : query.error ? <QueryError what="differences" query={query} /> :
        <pre className="drift-diff-viewer">{query.data.diff || 'No differences.'}</pre>}
    </Modal>
  );
}

interface EditorProps { hosts: DefinitionHost[]; close: () => void }

function EditorModal({ editor, ...props }: EditorProps & { editor: Editor }) {
  return (
    <Modal isOpen onClose={props.close} title={'row' in editor ? editor.row.title : 'Add device definition'} size="medium">
      {'row' in editor ? <LoadEditor row={editor.row} {...props} /> : <DraftEditor initial={editor.initial} {...props} />}
    </Modal>
  );
}

function LoadEditor({ row, ...props }: EditorProps & { row: DeviceDefinition }) {
  const query = useDefinitionText(row);
  if (query.isPending) return <LoadingState />;
  if (query.error && !query.data) return <QueryError what="definition" query={query} />;
  return <DraftEditor initial={query.data ?? ''} row={row} {...props} />;
}

function DraftEditor({ initial, row, hosts, close }: EditorProps & { initial: string; row?: DeviceDefinition }) {
  const id = useId();
  const { confirm } = useDialogs();
  const [body, setBody] = useState(initial);
  const [host, setHost] = useState('');
  const save = useChangeDefinition();
  const test = useTestDefinition();
  const editing = row?.source === 'custom';
  const disabled = !body.trim() || save.isPending || test.isPending;
  async function submit() {
    if (editing && row.enabled && !(await confirm({
      title: 'Update enabled definition', message: 'Subsequent polls will use these changes. Save now?', confirmLabel: 'Save',
    }))) return;
    save.mutate({ action: 'save', body, row }, { onSuccess: close });
  }
  return (
    <ModalForm id={id} className="stack" disabled={disabled} onSubmit={submit}>
      <div className="form-group">
        <label className="form-label" htmlFor={`${id}-yaml`}>Definition YAML</label>
        <textarea id={`${id}-yaml`} className="form-input" rows={15} style={{ fontFamily: 'monospace' }}
          spellCheck={false} value={body} disabled={save.isPending}
          onChange={event => { setBody(event.target.value); test.reset(); save.reset(); }} />
        <small>{editing ? 'Keep the key and increase the revision when making changes.' :
          'Use a unique key, or keep the built-in key to override it when enabled.'}</small>
      </div>
      <div className="toolbar">
        <label className="form-label" htmlFor={`${id}-host`}>Test device</label>
        <select id={`${id}-host`} className="form-select" value={host}
          onChange={event => { setHost(event.target.value); test.reset(); }}>
          <option value="">Choose a device</option>
          {hosts.map(h => <option key={h.id} value={h.id}>{h.hostname} ({h.ip_address})</option>)}
        </select>
        <button type="button" className="btn btn-secondary" disabled={disabled || !host}
          onClick={() => test.mutate({ body, host_id: Number(host) })}>{test.isPending ? 'Reading…' : 'Test'}</button>
      </div>
      <small>Test reads directly from the server using the device’s SNMP profile. No results are saved.</small>
      {test.data && <Preview result={test.data} />}
      {(save.error || test.error) && <Callout tone="danger">
        <span style={{ whiteSpace: 'pre-wrap' }}>{(save.error || test.error)?.message}</span>
      </Callout>}
      <div className="toolbar">
        <ModalActions formId={id} onClose={close} primaryLabel={editing ? 'Save changes' : 'Save disabled'}
          primaryBusy={save.isPending} primaryDisabled={disabled} />
      </div>
    </ModalForm>
  );
}

function Preview({ result }: { result: DefinitionPreview }) {
  return (
    <div className="stack">
      <Callout tone={result.matched ? 'success' : 'warning'} title={result.matched ? 'Device matches' : 'No match'}>
        {result.reason}
      </Callout>
      <div>CPU: {result.cpu_percent ?? '—'}% · Memory: {result.memory?.memory_percent ?? '—'}% ·
        Uptime: {result.uptime_seconds ?? '—'} seconds</div>
      {Object.entries(result.identity).map(([field, source]) =>
        <div key={field}>{field}: {source ? `${source.value} (${source.oid})` : 'No answer'}</div>)}
      {Object.entries(result.tables).map(([name, rows]) => (
        <details key={name}>
          <summary>{name}: {rows ? `${rows.length} rows` : 'Incomplete read'}</summary>
          {rows?.map(item => <div key={item.index}>{item.index} {item.name} · {item.kind}: {item.status} ({item.class})</div>)}
        </details>
      ))}
      {result.poll_only_readers.length > 0 && <small>Only run during polls: {result.poll_only_readers.join(', ')}</small>}
      {result.readings.map(reading => (
        <div key={reading.metric}>{reading.metric}{reading.raw_counter && ' (raw count)'}:{' '}
          {reading.values.map(([name, number, text]) => `${name} ${text ?? number}`).join(', ') || 'No answer'}
        </div>
      ))}
    </div>
  );
}
