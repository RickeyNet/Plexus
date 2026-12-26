import { useMonitoringModeChanges } from '@/api/inventory';
import { Menu, MenuItem } from '@/components/Menu';
import { formatBackendDateTime } from '@/lib/datetime';
import { countLabel } from '@/lib/formatCount';

import { monitoringModeChangeLabel } from './devicesList';
import { useUndoMonitoringMode } from './useUndoMonitoringMode';

/** The bulk monitoring mode changes that can still be undone, newest first; nothing when there is none. */
export function UndoMonitoringMenu() {
  const changes = useMonitoringModeChanges(true).data?.changes;
  const { undo } = useUndoMonitoringMode();
  if (!changes?.length) return null;
  return (
    <Menu
      label="Undo a monitoring change"
      width={320}
      trigger={
        <button type="button" className="btn">
          Undo monitoring change
        </button>
      }
    >
      {changes.map((c) => (
        <MenuItem
          key={c.id}
          description={`${formatBackendDateTime(c.created_at)}${c.created_by ? ` by ${c.created_by}` : ''}`}
          onSelect={() => void undo(c.id)}
        >
          {`Set to ${monitoringModeChangeLabel(c.mode)}: ${countLabel(c.devices, 'device', 'devices')} to return`}
        </MenuItem>
      ))}
    </Menu>
  );
}
