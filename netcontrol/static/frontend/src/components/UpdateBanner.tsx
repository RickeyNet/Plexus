import { useEffect, useState } from 'react';

import { type CurrentVersion, formatVersion, useAppVersion } from '@/api/adminUpdates';
import { useAuthStatus } from '@/api/auth';
import { Callout } from '@/components/Callout';
import { type UpdateBannerState, updateBannerState } from '@/lib/updateBanner';

// The first build this page load saw, kept across remounts of the shell (a
// sign-out and back in) so a build that changed meanwhile is still reported.
let pageBaseline: CurrentVersion | null = null;

function reloadPage() {
  window.location.reload();
}

/** The banner's content for a state; null when there is nothing to say. */
export function UpdateBannerView({
  state,
  onReload,
}: {
  state: UpdateBannerState;
  onReload: () => void;
}) {
  switch (state.kind) {
    case 'announced':
      return (
        <Callout tone="warning" role="note">
          {state.update.action === 'rollback'
            ? 'Plexus is being rolled back to the previous version.'
            : `Plexus is being updated${state.update.target_version ? ` to ${state.update.target_version}` : ''}.`}{' '}
          It restarts shortly and is unavailable for a minute or two. Save your work.
        </Callout>
      );
    case 'restarting':
      return (
        <Callout tone="warning" role="note">
          Plexus is restarting for an update. This page reconnects by itself.
        </Callout>
      );
    case 'updated':
      return (
        <Callout
          tone="success"
          role="note"
          action={
            <button type="button" className="btn btn-primary btn-sm" onClick={onReload}>
              Reload
            </button>
          }
        >
          {`Plexus was updated to ${formatVersion(state.version)}. Reload to load the new interface.`}
        </Callout>
      );
    default:
      return null;
  }
}

/**
 * Tells every signed-in user that an update is running, that Plexus is
 * restarting, or that it was updated (reload). It polls /api/version only:
 * that endpoint does not refresh the session's idle timer. Other users are
 * never reloaded automatically, as they may have unsaved forms.
 */
export function UpdateBanner() {
  const auth = useAuthStatus();
  const version = useAppVersion({ enabled: auth.data?.authenticated === true });
  const latest = version.data;

  const [baseline, setBaseline] = useState<CurrentVersion | null>(() => pageBaseline);
  if (!baseline && latest) {
    setBaseline({ version: latest.version, git_sha: latest.git_sha ?? null });
  }
  useEffect(() => {
    if (baseline && !pageBaseline) pageBaseline = baseline;
  }, [baseline]);

  const state = updateBannerState({
    baseline,
    latest,
    failing: version.isError,
    // react-query keeps the last answer while polls fail, so an
    // announcement stays until an answer says the update is over.
    announced: latest?.update != null,
  });

  // The live region stays mounted so screen readers announce what appears in it.
  return (
    <div role="status" aria-live="polite">
      <UpdateBannerView state={state} onReload={reloadPage} />
    </div>
  );
}
