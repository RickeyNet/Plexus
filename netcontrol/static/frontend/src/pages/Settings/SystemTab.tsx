import { useEffect, useState } from 'react';

import {
  type CheckResult,
  type CurrentVersion,
  type UpdateChannel,
  type UpdatesConfig,
  formatVersion,
  isSameVersion,
  isUpdateBusy,
  useAppVersion,
  useApplyUpdate,
  useCheckForUpdates,
  useRollbackUpdate,
  useSaveUpdatesConfig,
  useUpdateProgress,
  useUpdatesConfig,
  useUpdatesStatus,
} from '@/api/adminUpdates';
import { BusyButton } from '@/components/BusyButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { useSecondsSince } from '@/lib/useSecondsSince';

import { SaveBar } from './SaveBar';
import { FormStatus } from './StatusLine';
import { AGENT_MISSING, UpdateProgressPanel } from './UpdateProgressPanel';
import { useSavedDraft } from './useSavedDraft';

const CHANNEL_LABELS: Record<UpdateChannel, string> = {
  release: 'GitHub Releases (stable)',
  edge: 'Edge (latest build of main)',
  git: 'Git (build a branch on the host)',
  disabled: 'Disabled (air-gapped)',
};

const CHANNEL_HELP: Record<UpdateChannel, string> = {
  release:
    'Polls api.github.com for the latest tagged release. Install pulls the matching image (<image repo>:<tag>). Requires outbound HTTPS to github.com and the registry.',
  edge:
    'Compares this build with the newest commit of the tracked branch that passed CI on GitHub. Install pulls the image CI published for that commit (<image repo>:sha-<commit>). A commit whose CI run failed or is still going is not offered.',
  git:
    'Runs `git fetch` on the configured remote/branch and reports how many commits HEAD is behind. Install checks out the branch and rebuilds the image on the host (slow on small servers).',
  disabled:
    'No upstream checks and no in-app install. Air-gapped installs start with this; update them with a new bundle (`sudo bash install.sh`, deploy/airgap/README.md).',
};

const mutedSmall = { fontSize: '0.78rem' } as const;

/** Seconds between a successful watched update and the page reload. */
const RELOAD_DELAY_S = 5;

function reloadPage() {
  window.location.reload();
}

export function SystemTab() {
  const { confirm } = useDialogs();
  const status = useUpdatesStatus();
  const configQ = useUpdatesConfig();
  const save = useSaveUpdatesConfig();
  const check = useCheckForUpdates();
  const progressQ = useUpdateProgress();
  const apply = useApplyUpdate();
  const rollback = useRollbackUpdate();

  const { draft, setDraft, dirty: draftChanged, discard, markSaved } =
    useSavedDraft<UpdatesConfig>(configQ.data);
  const [saveStatus, setSaveStatus] = useState<FormStatus | null>(null);
  const [actionMsg, setActionMsg] = useState<string | null>(null);
  // The queued request plus the version running when it was queued. The
  // restarted container shows up as /api/version moving off that version;
  // the updater's result.json for this request ends the watch either way.
  const [watch, setWatch] = useState<{ id: string; base: CurrentVersion } | null>(null);

  // Set when the watched update succeeded: the page reloads RELOAD_DELAY_S
  // later. `watch` lives in memory only, so the reloaded page cannot loop.
  const [reloadDue, setReloadDue] = useState(false);

  const appVersion = useAppVersion({ fast: watch != null });
  const progress = progressQ.data;
  if (watch) {
    const v = appVersion.data;
    const finished =
      progress?.result?.id === watch.id && progress.result.status !== 'running'
        ? progress.result
        : null;
    const moved = v != null && !isSameVersion(v, watch.base);
    if (finished?.status === 'failed') {
      setWatch(null);
      setActionMsg(`Update failed: ${finished.message}`);
    } else if (finished) {
      // Only the updater's result ends a good run: the new version answers
      // before the host has checked it, and a failed check puts the
      // previous one back.
      const now = moved ? v : (progress?.current ?? v);
      setWatch(null);
      setActionMsg(now ? `Restarted into ${formatVersion(now)}.` : 'Update finished.');
      setReloadDue(true);
    }
  }
  const watchedVersion = watch ? appVersion.data : undefined;
  const restartedInto =
    watch && watchedVersion && !isSameVersion(watchedVersion, watch.base)
      ? formatVersion(watchedVersion)
      : null;

  // While the watched update restarts Plexus its polls fail; react-query
  // keeps the last answers, so the steps and log stay on screen meanwhile.
  const down = watch != null && (progressQ.isError || appVersion.isError);
  const downFor = useSecondsSince(down);
  const sinceDone = useSecondsSince(reloadDue);
  useEffect(() => {
    if (!reloadDue) return;
    const timer = window.setTimeout(reloadPage, RELOAD_DELAY_S * 1000);
    return () => window.clearTimeout(timer);
  }, [reloadDue]);

  if (status.isError && !status.data) {
    return (
      <QueryError what="update status" query={status} />
    );
  }
  if (configQ.isError && !configQ.data) {
    return (
      <QueryError what="update config" query={configQ} />
    );
  }
  if (!status.data || !configQ.data || !draft) {
    return <LoadingState />;
  }

  const cur = status.data.current;
  const saved = configQ.data;
  const last = check.data ?? status.data.last_check ?? null;
  const busy = isUpdateBusy(progress);

  const onSave = async () => {
    setSaveStatus(null);
    try {
      markSaved(await save.mutateAsync(draft));
      setSaveStatus({ kind: 'success', message: 'Channel settings saved' });
    } catch (e) {
      setSaveStatus({ kind: 'error', message: `Save failed: ${(e as Error).message}` });
    }
  };

  const onInstall = async (target: string) => {
    const how =
      saved.channel === 'git'
        ? `check out ${saved.git_remote}/${saved.git_branch} and rebuild the image on the host`
        : `pull ${saved.image_repo}:${saved.channel === 'edge' ? `sha-${target}` : target}`;
    const ok = await confirm({
      title: 'Install update',
      message: `Install ${target}? The host will snapshot the database, ${how}, bring its compose file, nginx configuration and deploy scripts to that version, and restart the services that changed. The UI is unavailable for a minute or two. If the new version does not start, the previous one is put back.`,
      confirmLabel: `Install ${target}`,
      confirmVariant: 'primary',
    });
    if (!ok) return;
    setActionMsg(null);
    apply.mutate(target, {
      onSuccess: (req) => {
        setWatch({ id: req.id, base: cur });
        setActionMsg(`Install of ${target} queued.`);
      },
      onError: (e) => setActionMsg(`Install failed: ${(e as Error).message}`),
    });
  };

  const onRollback = async () => {
    const target = progress?.rollback?.target ?? 'the previous version';
    const ok = await confirm({
      title: 'Roll back',
      message: `Roll back to ${target}? This restores the previous code/image only. If the newer version already migrated the database, restore its pre-upgrade snapshot first (see deploy/DEPLOYMENT.md).`,
      confirmLabel: 'Roll back',
      confirmVariant: 'danger',
    });
    if (!ok) return;
    setActionMsg(null);
    rollback.mutate(undefined, {
      onSuccess: (req) => {
        setWatch({ id: req.id, base: cur });
        setActionMsg('Rollback queued.');
      },
      onError: (e) => setActionMsg(`Rollback failed: ${(e as Error).message}`),
    });
  };

  const showRepo = draft.channel === 'release' || draft.channel === 'edge';

  return (
    <div className="stack">
      <CurrentVersionBox version={cur.version} sha={cur.git_sha} />

      <section>
        <h4 style={{ margin: '0 0 0.5rem 0' }}>Update channel</h4>
        <div className="form-group" style={{ marginBottom: '0.5rem' }}>
          <label className="form-label" htmlFor="update-channel">
            Source
          </label>
          <select
            id="update-channel"
            className="form-select"
            style={{ maxWidth: 360 }}
            value={draft.channel}
            onChange={(e) =>
              setDraft({ ...draft, channel: e.target.value as UpdateChannel })
            }
          >
            {(Object.keys(CHANNEL_LABELS) as UpdateChannel[]).map((c) => (
              <option key={c} value={c}>
                {CHANNEL_LABELS[c]}
              </option>
            ))}
          </select>
          <div className="form-help">{CHANNEL_HELP[draft.channel]}</div>
        </div>

        {showRepo && (
          <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap' }}>
            <div className="form-group" style={{ flex: '0 0 280px' }}>
              <label className="form-label" htmlFor="update-repo">
                GitHub repository (owner/name)
              </label>
              <input
                id="update-repo"
                className="form-input"
                value={draft.repo}
                onChange={(e) => setDraft({ ...draft, repo: e.target.value })}
                placeholder="RickeyNet/Plexus"
              />
            </div>
            <div className="form-group" style={{ flex: '0 0 320px' }}>
              <label className="form-label" htmlFor="update-image-repo">
                Image repository
              </label>
              <input
                id="update-image-repo"
                className="form-input"
                value={draft.image_repo}
                onChange={(e) => setDraft({ ...draft, image_repo: e.target.value })}
                placeholder="ghcr.io/rickeynet/plexus"
              />
              <div className="form-help">
                Must match PLEXUS_UPDATE_IMAGE_REPO in the server&apos;s .env.
              </div>
            </div>
          </div>
        )}

        {(draft.channel === 'git' || draft.channel === 'edge') && (
          <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap' }}>
            {draft.channel === 'git' && (
              <div className="form-group" style={{ flex: '0 0 200px' }}>
                <label className="form-label" htmlFor="update-remote">
                  Remote
                </label>
                <input
                  id="update-remote"
                  className="form-input"
                  value={draft.git_remote}
                  onChange={(e) => setDraft({ ...draft, git_remote: e.target.value })}
                />
              </div>
            )}
            <div className="form-group" style={{ flex: '0 0 240px' }}>
              <label className="form-label" htmlFor="update-branch">
                Branch
              </label>
              <input
                id="update-branch"
                className="form-input"
                value={draft.git_branch}
                onChange={(e) => setDraft({ ...draft, git_branch: e.target.value })}
              />
            </div>
          </div>
        )}

        <SaveBar
          name="Update channel"
          dirty={draftChanged}
          busy={save.isPending}
          label="Save channel settings"
          status={saveStatus}
          onDiscard={discard}
          onSave={onSave}
        />
      </section>

      <section>
        <h4 style={{ margin: '0 0 0.5rem 0' }}>Check for updates</h4>
        <p
          className="text-muted"
          style={{ fontSize: '0.85rem', marginTop: 0, marginBottom: '0.5rem' }}
        >
          Checks the saved channel. Installing hands the upgrade to the host updater, which
          snapshots the database and runs <code>deploy/upgrade.sh</code>: the app image, the
          host's compose file, nginx configuration and deploy scripts, and every service that
          changed. It waits for the health check and puts the previous version back when the
          new one does not start. Docker itself and the host's operating system are not
          updated.
        </p>
        {progressQ.isError && !progress && (
          <QueryError what="updater status" query={progressQ} />
        )}
        {progress && !progress.agent_installed && (
          <p className="text-muted" style={{ ...mutedSmall, marginTop: 0 }}>
            {AGENT_MISSING}
          </p>
        )}
        <BusyButton
          className="btn btn-secondary btn-sm"
          busy={check.isPending}
          busyLabel="Checking…"
          disabled={saved.channel === 'disabled'}
          onClick={() => check.mutate()}
        >
          Check now
        </BusyButton>

        {last && (
          <CheckResultBox
            last={last}
            currentVersion={cur.version}
            install={
              last.ok && last.is_newer && last.latest_version && last.channel === saved.channel
                ? {
                    target: last.latest_version,
                    disabledReason: !progress
                      ? progressQ.isError
                        ? 'Updater status is unavailable.'
                        : 'Loading updater status…'
                      : !progress.agent_installed
                        ? AGENT_MISSING
                        : saved.channel === 'disabled'
                          ? 'Updates are disabled for this instance.'
                          : busy
                            ? 'An update is already queued or running.'
                            : null,
                    pending: apply.isPending,
                    onInstall,
                  }
                : null
            }
          />
        )}
      </section>

      <UpdateProgressPanel
        progress={progress}
        busy={busy}
        actionMsg={actionMsg}
        waitingForRestart={watch != null}
        restartedInto={restartedInto}
        outageSeconds={down ? downFor : null}
        reloadIn={reloadDue ? Math.max(0, RELOAD_DELAY_S - sinceDone) : null}
        onReloadNow={reloadPage}
        rollbackDisabled={busy || saved.channel === 'disabled'}
        rollbackPending={rollback.isPending}
        onRollback={onRollback}
      />
    </div>
  );
}

function CurrentVersionBox({
  version,
  sha,
}: {
  version: string;
  sha: string | null;
}) {
  return (
    <section>
      <h4 style={{ margin: '0 0 0.5rem 0' }}>Current version</h4>
      <div style={{ display: 'flex', gap: '1.25rem', alignItems: 'baseline' }}>
        <div>
          <div className="text-muted" style={mutedSmall}>
            Version
          </div>
          <div style={{ fontSize: '1.15rem', fontWeight: 600 }}>{version}</div>
        </div>
        {sha && (
          <div>
            <div className="text-muted" style={mutedSmall}>
              Git SHA
            </div>
            <div style={{ fontFamily: 'var(--font-mono, monospace)' }}>{sha}</div>
          </div>
        )}
      </div>
    </section>
  );
}

interface InstallAction {
  target: string;
  disabledReason: string | null;
  pending: boolean;
  onInstall: (target: string) => void;
}

function CheckResultBox({
  last,
  currentVersion,
  install,
}: {
  last: CheckResult;
  currentVersion: string;
  install: InstallAction | null;
}) {
  if (!last.ok) {
    return (
      <div className="error" style={{ marginTop: '0.75rem' }}>
        {last.error ?? 'Check failed.'}
      </div>
    );
  }

  const newer = last.is_newer;
  const tone = newer ? 'var(--primary)' : 'var(--text-muted)';
  const headline = newer
    ? `Update available: ${last.latest_version}`
    : `Up to date (latest: ${last.latest_version ?? currentVersion})`;

  return (
    <div
      style={{
        marginTop: '0.75rem',
        padding: '0.75rem',
        border: '1px solid var(--border)',
        borderLeft: `3px solid ${tone}`,
        borderRadius: 4,
      }}
    >
      <div style={{ fontWeight: 600, marginBottom: '0.25rem' }}>{headline}</div>
      {last.commits_behind != null && newer && (
        <div className="text-muted" style={{ fontSize: '0.85rem', marginBottom: '0.25rem' }}>
          {last.commits_behind} commit(s) behind upstream.
        </div>
      )}
      {last.published_at && (
        <div className="text-muted" style={{ ...mutedSmall, marginBottom: '0.25rem' }}>
          Published {formatBackendDateTime(last.published_at)}
        </div>
      )}
      {last.html_url && /^https?:\/\//i.test(last.html_url) && (
        <div style={{ fontSize: '0.85rem', marginBottom: '0.5rem' }}>
          <a href={last.html_url} target="_blank" rel="noreferrer">
            View on GitHub →
          </a>
        </div>
      )}
      {last.release_notes && (
        <details>
          <summary style={{ cursor: 'pointer', fontSize: '0.85rem' }}>
            Release notes / changes
          </summary>
          <pre
            style={{
              whiteSpace: 'pre-wrap',
              fontSize: '0.8rem',
              marginTop: '0.5rem',
              maxHeight: 320,
              overflow: 'auto',
            }}
          >
            {last.release_notes}
          </pre>
        </details>
      )}
      {install && (
        <div style={{ marginTop: '0.75rem' }}>
          <BusyButton
            className="btn btn-primary btn-sm"
            busy={install.pending}
            busyLabel="Queueing…"
            disabled={install.disabledReason != null}
            title={install.disabledReason ?? undefined}
            onClick={() => install.onInstall(install.target)}
          >
            {`Install ${install.target}`}
          </BusyButton>
          {install.disabledReason && (
            <div className="text-muted" style={{ ...mutedSmall, marginTop: '0.25rem' }}>
              {install.disabledReason}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
