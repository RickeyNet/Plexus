import { lazy, Suspense, useMemo, useState } from 'react';

import { Badge } from '@/components/Badge';
import { DeleteButton } from '@/components/DeleteButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { isGitOwned } from '@/api/gitSources';
import { useAuthStatus } from '@/api/auth';
import { useDeletePlaybook, usePlaybooks, type Playbook } from '@/api/jobs';
import { canWriteFeature } from '@/lib/tabGating';
import { EmptyState } from '@/components/EmptyState';
import { GitOwnedBadge } from '@/components/GitOwnedBadge';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { usePendingKeys } from '@/lib/usePendingKeys';

import { parseTags } from './helpers';

// CodeMirror + python/yaml language grammars + dracula theme together weigh
// ~400 KB. Defer loading them until the user actually opens the editor.
const PlaybookFormModal = lazy(() =>
  import('./PlaybookFormModal').then((m) => ({ default: m.PlaybookFormModal })),
);

export function PlaybooksTab() {
  const { confirm, alert } = useDialogs();
  const query = usePlaybooks();
  const deleteMut = useDeletePlaybook();
  const deleting = usePendingKeys<number>();
  const auth = useAuthStatus().data;
  // Creating and deleting tasks is admin only; editing needs playbooks.write.
  const isAdmin = auth?.role === 'admin';
  const canEdit = canWriteFeature('playbooks', auth);
  const [search, setSearch] = useState('');
  const [editing, setEditing] = useState<{ mode: 'create' } | { mode: 'edit'; id: number } | null>(null);

  const filtered = useMemo(() => {
    const items = query.data ?? [];
    const q = search.trim().toLowerCase();
    if (!q) return items;
    return items.filter((pb) => {
      const tags = parseTags(pb.tags).join(' ').toLowerCase();
      return (
        pb.name.toLowerCase().includes(q) ||
        (pb.description ?? '').toLowerCase().includes(q) ||
        pb.filename.toLowerCase().includes(q) ||
        tags.includes(q)
      );
    });
  }, [query.data, search]);

  async function handleDelete(pb: Playbook) {
    const ok = await confirm({
      title: 'Delete task',
      message: `Delete task "${pb.name}"? This cannot be undone.`,
      confirmLabel: 'Delete',
    });
    if (!ok) return;
    await deleting.run(pb.id, async () => {
      try {
        await deleteMut.mutateAsync(pb.id);
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });
  }

  return (
    <div>
      <div className="toolbar">
        <input
          className="form-input"
          placeholder="Search tasks…"
          aria-label="Search tasks"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          style={{ width: 240 }}
        />
        <span className="toolbar-spacer" />
        {isAdmin && (
          <button className="btn btn-primary" onClick={() => setEditing({ mode: 'create' })}>+ New Task</button>
        )}
      </div>

      {query.error && !query.data ? (
        <QueryError what="tasks" query={query} />
      ) : (
        query.isPending && <LoadingState />
      )}
      {query.data && (filtered.length === 0 ? (
        <EmptyState message={search.trim() ? 'No matching tasks' : 'No tasks'} />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
          {filtered.map((pb) => (
            <PlaybookRow
              key={pb.id}
              pb={pb}
              canEdit={canEdit}
              isAdmin={isAdmin}
              onEdit={() => setEditing({ mode: 'edit', id: pb.id })}
              isDeleting={deleting.isPending(pb.id)}
              onDelete={() => void handleDelete(pb)}
            />
          ))}
        </div>
      ))}

      {editing && (
        <Suspense fallback={null}>
          <PlaybookFormModal
            mode={editing.mode}
            playbookId={editing.mode === 'edit' ? editing.id : null}
            onClose={() => setEditing(null)}
          />
        </Suspense>
      )}
    </div>
  );
}

function PlaybookRow({
  pb,
  canEdit,
  isAdmin,
  isDeleting,
  onEdit,
  onDelete,
}: {
  pb: Playbook;
  canEdit: boolean;
  isAdmin: boolean;
  isDeleting: boolean;
  onEdit: () => void;
  onDelete: () => void;
}) {
  const tags = parseTags(pb.tags);
  const isAnsible = pb.type === 'ansible';
  return (
    <div className="card card-sm" style={{ display: 'flex', justifyContent: 'space-between', gap: 'var(--space-4)', alignItems: 'center' }}>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
          <Badge tone={isAnsible ? 'info' : 'primary'}>{isAnsible ? 'Ansible' : 'Python'}</Badge>
          <span style={{ fontWeight: 600 }}>{pb.name}</span>
          <GitOwnedBadge record={pb} />
          {pb.approval_required && (
            <Badge tone="warning" title="Jobs from this task wait for approval before they run">Approval required</Badge>
          )}
          {tags.map((tag) => (
            <span key={tag} className="badge badge-secondary">{tag}</span>
          ))}
        </div>
        {pb.description && <div className="text-muted" style={{ marginTop: '0.25rem', fontSize: '0.9rem' }}>{pb.description}</div>}
        <div className="text-muted" style={{ fontSize: '0.75rem', marginTop: '0.25rem' }}>File: {pb.filename}</div>
      </div>
      <div style={{ display: 'flex', gap: '0.4rem' }}>
        {isGitOwned(pb) ? (
          isAdmin && isAnsible && <button className="btn btn-sm btn-secondary" onClick={onEdit}>Environment</button>
        ) : (
          <>
            {canEdit && <button className="btn btn-sm btn-secondary" onClick={onEdit}>Edit</button>}
            {isAdmin && <DeleteButton busy={isDeleting} onClick={onDelete} />}
          </>
        )}
      </div>
    </div>
  );
}
