import { useMemo, useState } from 'react';

import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { DeleteButton } from '@/components/DeleteButton';
import { useDialogs } from '@/components/DialogProvider-context';
import {
  AccessGroup,
  AdminCapabilities,
  useAccessGroups,
  useDeleteAccessGroup,
} from '@/api/settings';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { usePendingKeys } from '@/lib/usePendingKeys';
import { groupLabel, useInventoryGroupsFull } from '@/api/inventory';

import { AccessGroupModal } from './AccessGroupModal';
import { scopeSummary } from './accessGroupScope';

export function AccessGroupsTab({
  capabilities,
}: {
  capabilities: AdminCapabilities;
}) {
  const { confirm, alert } = useDialogs();
  const groups = useAccessGroups();
  const inventoryGroups = useInventoryGroupsFull(false);
  const groupNames = useMemo(
    () => new Map((inventoryGroups.data ?? []).map((g) => [g.id, groupLabel(g)])),
    [inventoryGroups.data],
  );
  const remove = useDeleteAccessGroup();
  const deleting = usePendingKeys<number>();

  const [showCreate, setShowCreate] = useState(false);
  const [editGroup, setEditGroup] = useState<AccessGroup | null>(null);

  return (
    <div className="stack stack-sm">
      <div className="toolbar">
        <span className="toolbar-spacer" />
        <button type="button" className="btn btn-sm btn-primary" onClick={() => setShowCreate(true)}>
          + New Group
        </button>
      </div>

      {groups.isLoading && <LoadingState text="Loading groups…" />}
      {groups.isError && !groups.data && (
        <QueryError what="access groups" query={groups} />
      )}
      {groups.data && groups.data.length === 0 && (
        <EmptyState compact message="No access groups defined." />
      )}

      {groups.data && groups.data.length > 0 && (
        <DataTable compact aria-label="Access groups">
          <thead>
            <tr>
              <th>Group</th>
              <th>Members</th>
              <th>Devices</th>
              <th>Features</th>
              <th style={{ textAlign: 'right' }}>Actions</th>
            </tr>
          </thead>
          <tbody>
            {groups.data.map((g) => (
              <tr key={g.id}>
                <td>
                  <strong>{g.name}</strong>
                  {g.description && <div className="form-help" style={{ margin: 0 }}>{g.description}</div>}
                </td>
                <td>{g.member_count || 0} member(s)</td>
                <td>{scopeSummary(g, groupNames)}</td>
                <td>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 'var(--space-1)' }}>
                    {g.feature_keys.length === 0 ? (
                      <span className="text-muted">No features assigned</span>
                    ) : (
                      g.feature_keys.map((feature) => (
                        <Badge key={feature} tone="info" size="sm">
                          {feature}
                        </Badge>
                      ))
                    )}
                  </div>
                </td>
                <td>
                  <div className="table-actions">
                    <button
                      type="button"
                      className="btn btn-sm btn-secondary"
                      aria-label={`Edit group ${g.name}`}
                      onClick={() => setEditGroup(g)}
                    >
                      Edit
                    </button>
                    <DeleteButton
                      aria-label={`Delete group ${g.name}`}
                      busy={deleting.isPending(g.id)}
                      onClick={async () => {
                        if (!(await confirm({ title: 'Delete access group', message: `Delete group '${g.name}'?`, confirmLabel: 'Delete' }))) return;
                        await deleting.run(g.id, async () => {
                          try {
                            await remove.mutateAsync(g.id);
                          } catch (e) {
                            void alert({ message: `Failed to delete group: ${(e as Error).message}`, variant: 'error' });
                          }
                        });
                      }}
                    />
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}

      {showCreate && (
        <AccessGroupModal
          mode="create"
          features={capabilities.feature_flags}
          onClose={() => setShowCreate(false)}
        />
      )}
      {editGroup && (
        <AccessGroupModal
          mode="edit"
          group={editGroup}
          features={capabilities.feature_flags}
          onClose={() => setEditGroup(null)}
        />
      )}
    </div>
  );
}
