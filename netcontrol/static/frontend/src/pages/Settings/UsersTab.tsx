import { useId, useState } from 'react';

import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { DeleteButton } from '@/components/DeleteButton';
import { useDialogs } from '@/components/DialogProvider-context';
import {
  AdminUser,
  useAccessGroups,
  useAdminUsers,
  useDeleteAdminUser,
} from '@/api/settings';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDate } from '@/lib/datetime';
import { usePendingKeys } from '@/lib/usePendingKeys';

import {
  CreateUserModal,
  EditUserModal,
  ResetPasswordModal,
} from './UserModals';

/** A user's effective features, collapsed to a count until expanded. */
function EffectiveFeatures({ features }: { features: string[] }) {
  const [open, setOpen] = useState(false);
  const listId = useId();
  const count = `${features.length} ${features.length === 1 ? 'feature' : 'features'}`;
  return (
    <>
      <div
        className="form-help"
        style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)', marginTop: 'var(--space-1)' }}
      >
        <span>Effective Features: {count}</span>
        {features.length > 0 && (
          <button
            type="button"
            className="btn btn-xs btn-ghost"
            aria-expanded={open}
            aria-controls={open ? listId : undefined}
            onClick={() => setOpen((v) => !v)}
          >
            {open ? 'Hide' : 'Show'}
          </button>
        )}
      </div>
      {open && (
        <div id={listId} style={{ display: 'flex', flexWrap: 'wrap', gap: 'var(--space-1)', marginTop: 'var(--space-1)' }}>
          {features.map((name) => (
            <Badge key={name} tone="success" size="sm">
              {name}
            </Badge>
          ))}
        </div>
      )}
    </>
  );
}

export function UsersTab() {
  const { confirm, alert } = useDialogs();
  const users = useAdminUsers();
  const groups = useAccessGroups();
  const remove = useDeleteAdminUser();
  const deleting = usePendingKeys<number>();

  const [showCreate, setShowCreate] = useState(false);
  const [editUser, setEditUser] = useState<AdminUser | null>(null);
  const [resetUser, setResetUser] = useState<AdminUser | null>(null);

  const groupNames: Record<number, string> = {};
  (groups.data || []).forEach((g) => {
    groupNames[g.id] = g.name;
  });

  return (
    <div className="stack stack-sm">
      <div className="toolbar">
        <span className="toolbar-spacer" />
        <button
          type="button"
          className="btn btn-sm btn-primary"
          onClick={() => setShowCreate(true)}
        >
          + New User
        </button>
      </div>

      {users.isLoading && <LoadingState text="Loading users…" />}
      {users.isError && !users.data && (
        <QueryError what="users" query={users} />
      )}
      {groups.isError && !groups.data && (
        <QueryError what="access groups" query={groups} />
      )}
      {users.data && users.data.length === 0 && (
        <EmptyState compact message="No user accounts found." />
      )}

      {users.data && users.data.length > 0 && (
        <DataTable compact aria-label="User accounts">
          <thead>
            <tr>
              <th>User</th>
              <th>Role</th>
              <th>Access Groups</th>
              <th>Created</th>
              <th style={{ textAlign: 'right' }}>Actions</th>
            </tr>
          </thead>
          <tbody>
            {users.data.map((u) => (
              <tr key={u.id}>
                <td>
                  <strong>{u.display_name || u.username}</strong>
                  <div className="form-help" style={{ margin: 0 }}>@{u.username}</div>
                  {(u.disabled || u.object_scope_restricted) && (
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 'var(--space-1)', marginTop: 'var(--space-1)' }}>
                      {u.disabled && (
                        <Badge
                          tone="danger"
                          size="sm"
                          title="Cannot sign in; its sessions and AI-access tokens are refused"
                        >
                          Disabled
                        </Badge>
                      )}
                      {u.object_scope_restricted && (
                        <Badge
                          tone="warning"
                          size="sm"
                          title="Sees only the inventory groups its access groups grant"
                        >
                          Limited to selected inventory groups
                        </Badge>
                      )}
                    </div>
                  )}
                </td>
                <td>{u.role}</td>
                <td>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 'var(--space-1)' }}>
                    {u.group_ids.length === 0 ? (
                      <span className="text-muted">No groups assigned (full default access)</span>
                    ) : (
                      u.group_ids.map((gid) => (
                        <Badge key={gid} tone="info" size="sm">
                          {groupNames[gid] || `Group ${gid}`}
                        </Badge>
                      ))
                    )}
                  </div>
                  <EffectiveFeatures features={u.feature_access} />
                </td>
                <td style={{ whiteSpace: 'nowrap' }}>{formatBackendDate(u.created_at)}</td>
                <td>
                  <div className="table-actions">
                    <button
                      type="button"
                      className="btn btn-sm btn-secondary"
                      aria-label={`Edit @${u.username}`}
                      onClick={() => setEditUser(u)}
                    >
                      Edit
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm btn-secondary"
                      aria-label={`Reset password of @${u.username}`}
                      onClick={() => setResetUser(u)}
                    >
                      Reset Password
                    </button>
                    <DeleteButton
                      aria-label={`Delete @${u.username}`}
                      busy={deleting.isPending(u.id)}
                      onClick={async () => {
                        if (!(await confirm({ title: 'Delete user account', message: `Delete @${u.username}?`, confirmLabel: 'Delete' }))) return;
                        await deleting.run(u.id, async () => {
                          try {
                            await remove.mutateAsync(u.id);
                          } catch (e) {
                            void alert({ message: `Failed to delete user: ${(e as Error).message}`, variant: 'error' });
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
        <CreateUserModal
          groups={groups.data || []}
          onClose={() => setShowCreate(false)}
        />
      )}
      {editUser && (
        <EditUserModal
          user={editUser}
          groups={groups.data || []}
          onClose={() => setEditUser(null)}
        />
      )}
      {resetUser && (
        <ResetPasswordModal
          user={resetUser}
          onClose={() => setResetUser(null)}
        />
      )}
    </div>
  );
}
