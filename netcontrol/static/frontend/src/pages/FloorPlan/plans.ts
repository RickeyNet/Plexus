// The plans of a floor on the Floor Plans page: which plan is open, the
// wording of the Make Main and Delete Plan confirmations, and the image
// upload rules and loop (one request per file, in order) of the upload dialogs.
import type { GeoFloorPlan } from '@/api/floorPlan';
import { countLabel } from '@/lib/formatCount';

/** The image types a plan takes, as the file inputs' `accept`. */
export const PLAN_IMAGE_ACCEPT = 'image/jpeg,image/png,image/gif,image/webp,image/svg+xml';

/** The server's limit per image (`MAX_IMAGE_BYTES` in `netcontrol/floor_images.py`). */
export const MAX_PLAN_IMAGE_BYTES = 20 * 1024 * 1024;

/**
 * The plan the page shows: the one chosen, else the main plan, else the first,
 * else none. Derived while rendering, so a chosen plan that is gone (deleted,
 * or of another floor) falls back without a state reset.
 */
export function activePlan(
  plans: readonly GeoFloorPlan[] | null | undefined,
  chosenId: number | null,
): GeoFloorPlan | null {
  if (!plans || plans.length === 0) return null;
  return plans.find((p) => p.id === chosenId) ?? plans.find((p) => p.is_main) ?? plans[0];
}

/** The Delete Plan confirmation; `pinCount` null when the pins did not load. */
export function deletePlanMessage(plan: GeoFloorPlan, pinCount: number | null, planCount: number): string {
  const pins = pinCount === null ? 'all its device pins' : `its ${countLabel(pinCount, 'device pin', 'device pins')}`;
  const lines = [`Delete plan "${plan.name}" and ${pins}?`];
  if (plan.is_main && planCount > 1) {
    lines.push('This is the main plan: the next plan becomes the main one, and the AP Planner draws this floor on it.');
  }
  lines.push('Hosts are not changed.');
  return lines.join('\n\n');
}

/** The Make Main confirmation; `apCount` is the floor's Wi-Fi access points. */
export function makeMainMessage(plan: GeoFloorPlan, apCount: number | null | undefined): string {
  const lines = [
    `Make "${plan.name}" the main plan of this floor? The AP Planner and its map exports draw this floor on the main plan.`,
  ];
  if (apCount && apCount > 0) {
    lines.push(
      `The floor's ${countLabel(apCount, 'access point keeps its position', 'access points keep their positions')}. ` +
        'Check them on the new drawing in the AP Planner.',
    );
  }
  return lines.join('\n\n');
}

/** Why a file is refused before it is sent, or null when it may be sent. */
export function planImageProblem(file: File): string | null {
  if (file.size > MAX_PLAN_IMAGE_BYTES) {
    return 'The file is larger than 20 MB. Save it at a lower resolution or as JPEG, then upload it again.';
  }
  return null;
}

export interface FailedUpload {
  /** The file's name as chosen. */
  name: string;
  /** The server's message, or why the file was not sent. */
  message: string;
}

export interface UploadOutcome<T> {
  /** What the server returned for each file that worked, in the order chosen. */
  created: T[];
  failed: FailedUpload[];
}

/**
 * What the upload dialog does with a finished run: hands over the plans it
 * made (the page opens the first), then closes when no file failed, else
 * shows the failures and stays open.
 */
export function settleUpload<T>(
  outcome: UploadOutcome<T>,
  on: {
    uploaded: (created: T[]) => void;
    close: () => void;
    failures: (added: number, failed: FailedUpload[]) => void;
  },
): void {
  if (outcome.created.length > 0) on.uploaded(outcome.created);
  if (outcome.failed.length === 0) on.close();
  else on.failures(outcome.created.length, outcome.failed);
}

/**
 * Uploads the files one request at a time, in order. A file that fails is
 * recorded and the next one still goes; `onFile(n)` tells which file (from 1)
 * is being sent. Stops before the next file once `stopped()` is true.
 */
export async function uploadInOrder<T>(
  files: readonly File[],
  upload: (file: File) => Promise<T>,
  onFile?: (n: number) => void,
  stopped?: () => boolean,
): Promise<UploadOutcome<T>> {
  const outcome: UploadOutcome<T> = { created: [], failed: [] };
  for (const [i, file] of files.entries()) {
    if (stopped?.()) break;
    onFile?.(i + 1);
    const problem = planImageProblem(file);
    if (problem) {
      outcome.failed.push({ name: file.name, message: problem });
      continue;
    }
    try {
      outcome.created.push(await upload(file));
    } catch (e) {
      outcome.failed.push({ name: file.name, message: e instanceof Error ? e.message : String(e) });
    }
  }
  return outcome;
}
