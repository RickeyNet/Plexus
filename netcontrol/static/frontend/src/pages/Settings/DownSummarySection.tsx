// Settings > Notifications: from how many new down alerts of one source the channels get one summary.
import { useState } from 'react';

import { useSetDownSummaryLimit } from '@/api/settings';
import { GuideLink } from '@/components/GuideLink';

import { FormRow, TextField } from './FormFields';
import { SaveBar } from './SaveBar';
import { SectionCard } from './SectionCard';
import type { FormStatus } from './StatusLine';
import { useSavedDraft } from './useSavedDraft';

const MAX_LIMIT = 10_000;

export function DownSummarySection({ limit }: { limit: number | undefined }) {
  const update = useSetDownSummaryLimit();
  const { draft, setDraft, dirty, discard, markSaved } = useSavedDraft(
    limit === undefined ? undefined : String(limit),
  );
  const [status, setStatus] = useState<FormStatus | null>(null);
  const [invalid, setInvalid] = useState(false);

  if (draft === null) return null;
  return (
    <SectionCard
      title="Down summary"
      description={
        <>
          One notice instead of many when a source goes down.{' '}
          <GuideLink guide="Alert-Notification-Channels#down-summary">Down summary</GuideLink>
        </>
      }
    >
      <form
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          setStatus(null);
          const value = Number(draft);
          if (!draft.trim() || !Number.isInteger(value) || value < 0 || value > MAX_LIMIT) {
            setInvalid(true);
            return;
          }
          update.mutate(value, {
            onSuccess: (saved) => {
              markSaved(String(saved.down_summary_limit));
              setStatus({ kind: 'success', message: 'Down summary saved.' });
            },
            onError: (error) => setStatus({ kind: 'error', message: (error as Error).message }),
          });
        }}
      >
        <FormRow>
          <TextField
            label="Summarize from this many new down alerts"
            type="number"
            value={draft}
            onChange={(v) => {
              setDraft(v);
              setInvalid(false);
            }}
            error={invalid ? `Enter a whole number from 0 to ${MAX_LIMIT.toLocaleString('en-US')}.` : null}
            help="Counted per source in one collection. 0 sends one notice for each."
          />
        </FormRow>
        <SaveBar
          name="Down summary"
          dirty={dirty}
          busy={update.isPending}
          status={status}
          onDiscard={() => {
            setInvalid(false);
            discard();
          }}
        />
      </form>
    </SectionCard>
  );
}
