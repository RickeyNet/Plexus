import { useId, useRef, useState } from 'react';

import { useDeleteSnmpMib, useSnmpMibs, useUploadSnmpMib, type SnmpMib } from '@/api/monitoring';
import { Callout } from '@/components/Callout';
import { DeleteButton } from '@/components/DeleteButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { usePendingKeys } from '@/lib/usePendingKeys';

const MAX_MIB_BYTES = 2 * 1024 * 1024;

/**
 * Monitoring > Configure > OID Profiles, MIBs: the uploaded MIB modules,
 * whose objects a profile entry and the walk tool name. Uploading and
 * deleting one is admin-only (netcontrol/snmp_mibs.py reads the file).
 */
export function MibsPanel({ isAdmin }: { isAdmin: boolean }) {
  const fid = useId();
  const { confirm, alert } = useDialogs();
  const query = useSnmpMibs();
  const upload = useUploadSnmpMib();
  const del = useDeleteSnmpMib();
  const deleting = usePendingKeys<number>();
  const fileRef = useRef<HTMLInputElement>(null);
  const [message, setMessage] = useState<{ tone: 'success' | 'warning' | 'danger'; text: string } | null>(null);

  async function handleFile(file: File | undefined) {
    if (!file) return;
    setMessage(null);
    if (file.size > MAX_MIB_BYTES) {
      setMessage({ tone: 'danger', text: `${file.name} is larger than 2 MB. Upload one MIB module per file.` });
      return;
    }
    try {
      const saved = await upload.mutateAsync({ filename: file.name, content: await file.text() });
      const missing = saved.unresolved.length
        ? ` Some objects were left out because they hang from ${saved.unresolved.join(', ')}: upload the MIB that defines them, then this one again.`
        : '';
      setMessage({
        tone: missing ? 'warning' : 'success',
        text: `${saved.module}: ${saved.object_count} objects read.${missing}`,
      });
    } catch (e) {
      setMessage({ tone: 'danger', text: (e as Error).message });
    } finally {
      if (fileRef.current) fileRef.current.value = '';
    }
  }

  async function handleDelete(m: SnmpMib) {
    if (!(await confirm({ title: 'Delete MIB', message: `Delete MIB ${m.module}? Profiles keep their numeric OIDs.`, confirmLabel: 'Delete MIB' }))) return;
    await deleting.run(m.id, async () => {
      try {
        await del.mutateAsync(m.id);
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });
  }

  const mibs = query.data?.mibs ?? [];
  return (
    <div className="card">
      <h4 style={{ marginTop: 0 }}>MIBs</h4>
      <p className="text-muted" style={{ marginBottom: '0.75rem' }}>
        Upload a vendor or standard MIB module so OIDs are picked by name in a profile and named in a walk. A module
        that imports from another needs that one uploaded first.
      </p>
      {isAdmin && (
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-file`}>Upload a MIB file</label>
          <input
            id={`${fid}-file`}
            ref={fileRef}
            type="file"
            className="form-input"
            accept=".mib,.my,.txt,text/plain"
            disabled={upload.isPending}
            onChange={(e) => void handleFile(e.target.files?.[0])}
          />
        </div>
      )}
      {upload.isPending && <p className="text-muted" role="status">Reading the MIB…</p>}
      {message && <Callout tone={message.tone}>{message.text}</Callout>}
      {query.error && !query.data ? (
        <QueryError what="MIBs" query={query} />
      ) : query.isPending ? (
        <LoadingState />
      ) : mibs.length === 0 ? (
        <div className="empty-state">{isAdmin ? 'No MIB uploaded. Choose a MIB file above.' : 'No MIB uploaded.'}</div>
      ) : (
        <table className="data-table">
          <thead><tr><th>Module</th><th>File</th><th>Objects</th><th>Uploaded</th>{isAdmin && <th aria-label="Actions" />}</tr></thead>
          <tbody>
            {mibs.map((m) => (
              <tr key={m.id}>
                <td><code>{m.module}</code></td>
                <td>{m.filename}</td>
                <td>
                  {m.object_count}
                  {m.unresolved && <span className="text-muted" title={`Not resolved: ${m.unresolved}`}> (some left out)</span>}
                </td>
                <td>{m.uploaded_at}{m.uploaded_by ? ` by ${m.uploaded_by}` : ''}</td>
                {isAdmin && (
                  <td style={{ textAlign: 'right' }}>
                    <DeleteButton busy={deleting.isPending(m.id)} aria-label={`Delete MIB ${m.module}`} onClick={() => void handleDelete(m)} />
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
