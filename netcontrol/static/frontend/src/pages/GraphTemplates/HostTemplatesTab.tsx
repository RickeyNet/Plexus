import { useState } from 'react';

import { Callout } from '@/components/Callout';
import { DeleteButton } from '@/components/DeleteButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { useDeleteHostTemplate } from '@/api/graphTemplates';
import type { HostTemplate, useHostTemplates } from '@/api/graphTemplates';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';

import { parseDeviceTypes } from './helpers';
import { HostTemplateModal } from './HostTemplateModal';

export function HostTemplatesTab({ query }: { query: ReturnType<typeof useHostTemplates> }) {
  const { confirm, alert } = useDialogs();
  const deleteMut = useDeleteHostTemplate();
  const [modalId, setModalId] = useState<number | 'new' | null>(null);

  const items: HostTemplate[] = query.data?.host_templates ?? [];

  async function handleDelete(ht: HostTemplate) {
    if (
      !(await confirm({
        title: 'Delete host template',
        message: `Delete host template "${ht.name}"?`,
        confirmLabel: 'Delete',
      }))
    )
      return;
    deleteMut.mutate(ht.id, {
      onError: (e) => { void alert({ message: (e as Error).message, variant: 'error' }); },
    });
  }

  return (
    <div>
      <div className="toolbar" style={{ justifyContent: 'flex-end' }}>
        <button type="button" className="btn btn-primary" onClick={() => setModalId('new')}>+ New Host Template</button>
      </div>

      {query.isPending && <LoadingState />}
      {query.error && <Callout tone="danger">Failed: {(query.error as Error).message}</Callout>}
      {query.data && (items.length === 0 ? (
        <EmptyState message="No host templates configured." />
      ) : (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(320px, 1fr))', gap: '1rem' }}>
          {items.map((ht) => {
            const dtypes = parseDeviceTypes(ht.device_types);
            const dtLabel = dtypes.length ? dtypes.join(', ') : 'All devices';
            const gtCount = (ht.graph_templates ?? []).length;
            return (
              <div key={ht.id} className="card">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.5rem' }}>
                  <h4 style={{ margin: 0 }}>{ht.name}</h4>
                  <span className={`badge ${ht.auto_apply ? 'badge-success' : 'badge-secondary'}`}>
                    {ht.auto_apply ? 'Auto-apply' : 'Manual'}
                  </span>
                </div>
                <p className="text-muted" style={{ margin: '0 0 0.5rem', fontSize: '0.85rem' }}>{ht.description || ''}</p>
                <div style={{ display: 'flex', gap: '0.75rem', fontSize: '0.8rem' }}>
                  <span>Devices: {dtLabel}</span>
                  <span>{gtCount} graph template{gtCount !== 1 ? 's' : ''}</span>
                </div>
                {gtCount > 0 && (
                  <div style={{ marginTop: '0.5rem', fontSize: '0.8rem' }}>
                    {(ht.graph_templates ?? []).map((g) => (
                      <span key={g.id} className="badge badge-secondary" style={{ margin: '0.1rem' }}>{g.name}</span>
                    ))}
                  </div>
                )}
                <div style={{ display: 'flex', gap: '0.5rem', marginTop: '0.75rem' }}>
                  <button type="button" className="btn btn-sm btn-secondary" onClick={() => setModalId(ht.id)}>Edit</button>
                  <DeleteButton onClick={() => handleDelete(ht)} />
                </div>
              </div>
            );
          })}
        </div>
      ))}

      <HostTemplateModal
        mode={modalId === 'new' ? 'create' : modalId != null ? 'edit' : null}
        templateId={typeof modalId === 'number' ? modalId : null}
        onClose={() => setModalId(null)}
      />
    </div>
  );
}
