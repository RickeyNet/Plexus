import type { ReactNode } from 'react';

import { Callout, type CalloutTone } from '@/components/Callout';

import { scanPollProblem } from './scanHelpers';

/**
 * The banner a background scan reports in (host and Meraki scan progress): a
 * Callout with a Dismiss action once the scan has settled.
 */
export function ScanBanner({
  tone,
  children,
  onDismiss,
}: {
  tone: CalloutTone;
  children: ReactNode;
  onDismiss?: () => void;
}) {
  return (
    <Callout
      tone={tone}
      action={
        onDismiss && (
          <button type="button" className="btn btn-sm btn-ghost" onClick={onDismiss}>
            Dismiss
          </button>
        )
      }
    >
      {children}
    </Callout>
  );
}

/**
 * The banner for a scan job whose poll failed before the job was seen to
 * settle: the job record is gone, or the server could not be reached and the
 * poll goes on.
 */
export function ScanPollProblemBanner({ error, onDismiss }: { error: unknown; onDismiss: () => void }) {
  const problem = scanPollProblem(error);
  return (
    <ScanBanner tone={problem.final ? 'danger' : 'warning'} onDismiss={onDismiss}>
      {problem.message}
    </ScanBanner>
  );
}
