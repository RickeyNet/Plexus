import { type FormEvent, useState } from 'react';
import { Link } from 'react-router';

import { type LabImageAllowlist, useLabImageAllowlist, useUpdateLabImageAllowlist } from '@/api/settings';
import { Callout } from '@/components/Callout';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { countLabel } from '@/lib/formatCount';

import { LinesField, SettingList } from './FormFields';
import { labImageEntries, MAX_LAB_IMAGE_ENTRIES, validateLabImageEntries } from './labImages';
import { SaveBar } from './SaveBar';
import { SectionCard } from './SectionCard';
import { FormStatus } from './StatusLine';
import { useSavedDraft } from './useSavedDraft';

export function LabImagesTab() {
  const query = useLabImageAllowlist();
  const update = useUpdateLabImageAllowlist();
  const { draft, setDraft, dirty, discard, markSaved } = useSavedDraft<LabImageAllowlist>(query.data);
  const [status, setStatus] = useState<FormStatus | null>(null);

  if (!draft) {
    if (query.isError) return <QueryError what="lab image allowlist" query={query} />;
    return <LoadingState />;
  }

  const error = validateLabImageEntries(draft.entries);
  const saved = query.data?.entries ?? [];

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (!dirty || update.isPending) return;
    if (error) {
      setStatus({ kind: 'error', message: 'Fix the highlighted entry, then save again.' });
      return;
    }
    setStatus(null);
    update.mutate(
      { entries: labImageEntries(draft.entries) },
      {
        onSuccess: (result) => {
          markSaved(result);
          setStatus({
            kind: 'success',
            message: `Lab image allowlist saved: ${countLabel(result.entries.length, 'entry', 'entries')}.`,
          });
        },
        onError: (err) =>
          setStatus({
            kind: 'error',
            message: `Could not save the lab image allowlist: ${(err as Error).message}`,
          }),
      },
    );
  };

  return (
    <form className="stack" onSubmit={onSubmit}>
      <SectionCard
        title="Allowed images"
        description="Users who are not admins may deploy a live lab device or topology only with an image this list allows. Admins may deploy any image."
      >
        <div className="stack stack-sm">
          {saved.length === 0 && (
            <Callout tone="info" role="note">
              The list is empty, so only admins can deploy live devices and topologies in the{' '}
              <Link to="/lab">Lab</Link>.
            </Callout>
          )}
          <SettingList>
            <LinesField
              label="Images and prefixes"
              lines={draft.entries}
              rows={8}
              placeholder={'registry.example.com/lab/frr:9.1\nregistry.example.com/lab/\nceos=registry.example.com/arista/ceos'}
              error={error ?? undefined}
              help={
                <>
                  One entry per line, up to {MAX_LAB_IMAGE_ENTRIES}. With a tag (<code>frrouting/frr:9.1.0</code>)
                  an entry allows that image only. Without one (<code>frrouting/frr</code>,{' '}
                  <code>registry.example.com/lab</code>) it allows any tag of that repository and every repository
                  below it, by whole path segments. A registry with a trailing slash (
                  <code>registry.example.com/</code>) allows all of its images. An image without a registry is on
                  docker.io, and a one-part name such as <code>ceos</code> is <code>docker.io/library/ceos</code>.
                  Node kinds and <code>=</code> before the image (
                  <code>ceos,arista_ceos=registry.example.com/arista/ceos</code>) allow it as those kinds only; an
                  entry without kinds allows any kind except ceos, arista_ceos and the vr-* kinds.
                </>
              }
              onChange={(lines) => setDraft({ entries: lines })}
            />
          </SettingList>
          <Callout tone="warning" role="note">
            containerlab runs some node kinds (ceos and the vr-* kinds) as privileged containers, so an image
            allowed as one of them runs with root rights on the lab host: such an entry must name the kind. Prefer
            entries with a tag or a registry you control.
          </Callout>
        </div>
      </SectionCard>

      <SaveBar
        name="Lab image allowlist"
        dirty={dirty}
        busy={update.isPending}
        label="Save Allowlist"
        status={status}
        onDiscard={discard}
      />
    </form>
  );
}
