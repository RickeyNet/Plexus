import { useState } from 'react';

import { useDeleteCertificate, type Certificate } from '@/api/certificates';
import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { DeleteButton } from '@/components/DeleteButton';
import { useConfirmDelete } from '@/components/useConfirmDelete';
import { clickableProps } from '@/lib/clickable';
import { formatBackendDate } from '@/lib/datetime';
import { usePendingKeys } from '@/lib/usePendingKeys';

import { CertificateDetailModal } from './CertificateDetailModal';
import { certificateWhere, daysLeftText, keyText, SOURCE_LABEL, TIER_TONE, trustText } from './certificates';
import { ManualCertificateModal } from './ManualCertificateModal';
import { RowActions } from './ServiceMonitoringParts';

interface CertificateTableProps {
  certificates: Certificate[];
  /** monitoring.write: edit manual entries, delete entries. */
  canWrite: boolean;
  /** Hide the host column (the device page lists one host's). */
  hideHost?: boolean;
}

// The certificate list of Monitoring -> Devices -> Certificates and of the device page:
// one row per certificate, a click opens its detail.
export function CertificateTable({ certificates, canWrite, hideHost = false }: CertificateTableProps) {
  const confirmDelete = useConfirmDelete();
  const del = useDeleteCertificate();
  const deleting = usePendingKeys<number>();
  const [detail, setDetail] = useState<Certificate | null>(null);
  const [editing, setEditing] = useState<Certificate | null>(null);

  function handleDelete(c: Certificate) {
    if (c.id == null) return;
    const id = c.id;
    return deleting.run(id, () =>
      confirmDelete(c.source === 'manual' ? 'certificate entry' : 'certificate', certificateWhere(c), () => del.mutateAsync(id)),
    );
  }

  return (
    <>
      <DataTable aria-label="Certificates">
        <thead>
          <tr>
            <th>{hideHost ? 'Port / entry' : 'Where'}</th>
            <th>Common name</th>
            <th>Issuer</th>
            <th>Expires</th>
            <th>Days left</th>
            <th>Trust</th>
            <th>Key</th>
            <th>Source</th>
            {canWrite && <th aria-label="Actions" />}
          </tr>
        </thead>
        <tbody>
          {certificates.map((c) => (
            <tr key={c.key} className="row-clickable" {...clickableProps(() => setDetail(c), { role: null })}>
              <td>
                <strong>{hideHost && c.source === 'scan' ? `Port ${c.port}` : certificateWhere(c)}</strong>
                {c.status === 'missing' && <div className="text-muted" style={{ fontSize: 'var(--text-xs)' }}>No longer served</div>}
                {c.location && c.source !== 'scan' && <div className="text-muted" style={{ fontSize: 'var(--text-xs)' }}>{c.location}</div>}
              </td>
              <td>{c.common_name || '-'}</td>
              <td>{c.issuer_common_name || (c.source === 'manual' ? c.issuer : '') || '-'}</td>
              <td>{formatBackendDate(c.not_after)}</td>
              <td>
                <Badge tone={TIER_TONE[c.tier]} size="sm" solid={c.tier === 'expired'}>{daysLeftText(c.days_left)}</Badge>
                {c.covered_by && <div className="text-muted" style={{ fontSize: 'var(--text-xs)' }}>Alerted by {c.covered_by}</div>}
              </td>
              <td>
                {trustText(c)}
                {c.name_matches === false && <div className="text-muted" style={{ fontSize: 'var(--text-xs)' }}>Name does not match</div>}
              </td>
              <td>
                {keyText(c.key_type, c.key_bits)}
                {c.weak.length > 0 && <> <Badge tone="warning" size="sm" title={c.weak.join(', ')}>weak</Badge></>}
              </td>
              <td>{SOURCE_LABEL[c.source] ?? c.source}</td>
              {canWrite && (
                <RowActions>
                  {c.source === 'manual' && (
                    <button className="btn btn-sm btn-secondary" onClick={() => setEditing(c)}>Edit</button>
                  )}
                  {c.id != null && (
                    <DeleteButton busy={deleting.isPending(c.id)} aria-label={`Delete certificate ${certificateWhere(c)}`}
                      onClick={() => void handleDelete(c)} />
                  )}
                </RowActions>
              )}
            </tr>
          ))}
        </tbody>
      </DataTable>
      {detail && <CertificateDetailModal cert={detail} onClose={() => setDetail(null)} />}
      {editing && <ManualCertificateModal key={editing.key} cert={editing} onClose={() => setEditing(null)} />}
    </>
  );
}
