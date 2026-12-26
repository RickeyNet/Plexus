import { useAuthStatus } from '@/api/auth';
import { canWriteFeature } from '@/lib/tabGating';

/**
 * Which way of stopping monitoring the user has: a device's mode is an
 * inventory change; a rule is a monitoring one that reaches beyond inventory
 * groups, so an account limited to some may not add it.
 */
export function useStopMonitoringAccess() {
  const auth = useAuthStatus().data;
  return {
    devices: canWriteFeature('inventory', auth),
    entities: canWriteFeature('monitoring', auth) && !auth?.object_scope?.restricted,
  };
}
