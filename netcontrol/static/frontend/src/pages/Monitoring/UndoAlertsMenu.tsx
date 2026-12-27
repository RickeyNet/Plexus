import { useAlertBulkChanges } from '@/api/monitoring';
import { Menu, MenuItem } from '@/components/Menu';
import { formatBackendDateTime } from '@/lib/datetime';
import { countLabel } from '@/lib/formatCount';

import { useUndoAlertChange } from './useUndoAlertChange';

/** The bulk acknowledges and resolves that can still be undone, newest first; nothing when there is none. */
export function UndoAlertsMenu() {
  const changes = useAlertBulkChanges().data?.changes;
  const { undo } = useUndoAlertChange();
  if (!changes?.length) return null;
  return (
    <div className="toolbar">
      <Menu
        label="Undo an alert change"
        width={320}
        trigger={
          <button type="button" className="btn btn-sm btn-secondary">
            Undo alert change
          </button>
        }
      >
        {changes.map((c) => (
          <MenuItem
            key={c.id}
            description={`${formatBackendDateTime(c.created_at)}${c.created_by ? ` by ${c.created_by}` : ''}`}
            onSelect={() => void undo(c.id)}
          >
            {`${c.action === 'resolve' ? 'Resolved' : 'Acknowledged'}: ${countLabel(c.alerts, 'alert', 'alerts')} to return`}
          </MenuItem>
        ))}
      </Menu>
    </div>
  );
}
