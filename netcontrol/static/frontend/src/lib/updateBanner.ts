import { type CurrentVersion, type UpdateAnnouncement, isSameVersion } from '@/api/adminUpdates';

export type UpdateBannerState =
  | { kind: 'none' }
  | { kind: 'announced'; update: UpdateAnnouncement }
  | { kind: 'restarting' }
  | { kind: 'updated'; version: CurrentVersion };

export interface UpdateBannerInput {
  /** The first build this page load saw; null before /api/version first answered. */
  baseline: CurrentVersion | null;
  /** The last successful /api/version answer (react-query keeps it while polls fail). */
  latest: CurrentVersion | null | undefined;
  /** The last poll failed: the server did not answer. */
  failing: boolean;
  /** An update was announced and no answer since has said it is over. */
  announced: boolean;
}

/**
 * What the shell's update banner says, from the version polls alone:
 * announced -> restarting (polls fail) -> updated (a new build answers), or
 * nothing when the server answers again on the same build with no update
 * running (the update failed and was rolled back, or changed nothing). A new
 * build is reported even when no announcement was seen.
 */
export function updateBannerState({
  baseline,
  latest,
  failing,
  announced,
}: UpdateBannerInput): UpdateBannerState {
  if (announced && failing) return { kind: 'restarting' };
  if (latest?.update) return { kind: 'announced', update: latest.update };
  if (latest && baseline && !isSameVersion(latest, baseline)) {
    return { kind: 'updated', version: latest };
  }
  return { kind: 'none' };
}
