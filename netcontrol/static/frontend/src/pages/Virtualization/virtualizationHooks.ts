import { useAuthStatus } from '@/api/auth';
import { canUseFeature, canWriteFeature } from '@/lib/tabGating';
import { useMediaQuery } from '@/lib/useMediaQuery';
import { PHONE_QUERY } from '@/lib/virtualizationHealth';

export { useConfirmDelete } from '@/components/useConfirmDelete';

/** Whether the user may change virtualization records (admin or `virtualization.write`). */
export function useCanWriteVirtualization(): boolean {
  return canWriteFeature('virtualization', useAuthStatus().data);
}

/** Whether the user may open an entity's history page (Monitoring > Availability & SLA > Integrations). */
export function useCanOpenHistory(): boolean {
  return canUseFeature('monitoring', useAuthStatus().data);
}

/** True at phone width: the lists then stack each record's health under its name. */
export function useIsPhone(): boolean {
  return useMediaQuery(PHONE_QUERY);
}
