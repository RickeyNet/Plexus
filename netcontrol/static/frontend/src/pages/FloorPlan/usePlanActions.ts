// Confirm-then-run actions on the open plan of a floor (Floor Plans page):
// make it the main plan, delete it. Each returns what happened, so the page
// moves the selection or shows the failure, as useConfirmDeleteFloor does.
import { type GeoFloor, type GeoFloorPlan, useDeleteFloorPlan, useUpdateFloorPlan } from '@/api/floorPlan';
import { useDialogs } from '@/components/DialogProvider-context';

import { deletePlanMessage, makeMainMessage } from './plans';

export type PlanActionResult =
  | { confirmed: false }
  | { confirmed: true; ok: true }
  | { confirmed: true; ok: false; error: string };

async function run(task: () => Promise<unknown>): Promise<PlanActionResult> {
  try {
    await task();
    return { confirmed: true, ok: true };
  } catch (e) {
    return { confirmed: true, ok: false, error: e instanceof Error ? e.message : String(e) };
  }
}

export function useConfirmDeletePlan() {
  const remove = useDeleteFloorPlan();
  const { confirm } = useDialogs();
  return async (floor: GeoFloor, plan: GeoFloorPlan, pinCount: number | null): Promise<PlanActionResult> => {
    const confirmed = await confirm({
      title: 'Delete plan',
      message: deletePlanMessage(plan, pinCount, floor.plans?.length ?? 1),
      confirmLabel: 'Delete Plan',
    });
    if (!confirmed) return { confirmed: false };
    return run(() => remove.mutateAsync({ floorId: floor.id, planId: plan.id }));
  };
}

export function useConfirmMakeMainPlan() {
  const update = useUpdateFloorPlan();
  const { confirm } = useDialogs();
  return async (floor: GeoFloor, plan: GeoFloorPlan): Promise<PlanActionResult> => {
    const confirmed = await confirm({
      title: 'Make main plan',
      message: makeMainMessage(plan, floor.ap_count),
      confirmLabel: 'Make Main',
      confirmVariant: 'primary',
    });
    if (!confirmed) return { confirmed: false };
    return run(() => update.mutateAsync({ floorId: floor.id, planId: plan.id, body: { main: true } }));
  };
}
