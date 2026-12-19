import type { TopFlappingInterface } from '../../api/dashboard';

/** Row key: the interface number, or the list position when the stored interface id was not a number (the server then sends no name either). */
export function flapRowKey(row: TopFlappingInterface, index: number): string {
  return row.if_index == null ? `${row.host_id}:row${index}` : `${row.host_id}:${row.if_index}`;
}
