// Settings > Notifications: the public base URL, the address alert emails and chat messages build their links on.
import { useState } from 'react';

import { usePublicUrl, useUpdatePublicUrl } from '@/api/settings';
import { GuideLink } from '@/components/GuideLink';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';

import { FormRow, TextField } from './FormFields';
import { SaveBar } from './SaveBar';
import { SectionCard } from './SectionCard';
import type { FormStatus } from './StatusLine';
import { useSavedDraft } from './useSavedDraft';

/**
 * One text field and Save. The server checks the value; a refused one shows
 * the server's reason under the field until the value is edited or saved
 * again.
 */
export function PublicUrlSection() {
  const query = usePublicUrl();
  const update = useUpdatePublicUrl();
  const { draft, setDraft, dirty, discard, markSaved } = useSavedDraft(query.data?.base_url);
  const [status, setStatus] = useState<FormStatus | null>(null);

  let body;
  if (query.isError && !query.data) {
    body = <QueryError what="public base URL" query={query} />;
  } else if (draft === null) {
    body = <LoadingState />;
  } else {
    body = (
      <form
        onSubmit={(e) => {
          e.preventDefault();
          setStatus(null);
          update.mutate(draft, {
            onSuccess: (saved) => {
              markSaved(saved.base_url);
              setStatus({
                kind: 'success',
                message: saved.base_url ? `Public base URL saved: ${saved.base_url}` : 'Public base URL cleared.',
              });
            },
          });
        }}
      >
        <FormRow>
          <TextField
            label="Public base URL"
            wide
            value={draft}
            onChange={(v) => {
              setDraft(v);
              if (update.isError) update.reset();
            }}
            placeholder="https://plexus.example.com"
            autoComplete="off"
            error={update.isError ? (update.error as Error).message : null}
            help="Used to build links in alert emails and chat messages. Leave empty to send in-app paths."
          />
        </FormRow>
        <SaveBar
          name="Public base URL"
          dirty={dirty}
          busy={update.isPending}
          status={status}
          onDiscard={() => {
            update.reset();
            discard();
          }}
        />
      </form>
    );
  }

  return (
    <SectionCard
      title="Links in alerts"
      description={
        <>
          The address people open Plexus at, such as <code>https://plexus.example.com</code>.{' '}
          <GuideLink guide="Alert-Notification-Channels#public-base-url">Public base URL</GuideLink>
        </>
      }
    >
      {body}
    </SectionCard>
  );
}
