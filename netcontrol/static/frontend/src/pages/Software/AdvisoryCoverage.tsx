import { Callout } from '@/components/Callout';
import type { SoftwareAdvisoryCoverage } from '@/api/software';

import { coverageReason, coverageSummary } from './coverage';

interface NoticeProps {
  entry: SoftwareAdvisoryCoverage;
  /** Admins get Open settings: only they can open the tracker settings. */
  isAdmin: boolean;
  onOpenSettings?: () => void;
}

function settingsAction({ entry, isAdmin, onOpenSettings }: NoticeProps) {
  if (!isAdmin || !onOpenSettings || !coverageReason(entry).hasSetting) return undefined;
  return (
    <button type="button" className="btn btn-secondary btn-sm" onClick={onOpenSettings}>
      Open settings
    </button>
  );
}

/**
 * Above the Devices table, once per platform nothing checks: a dash in the
 * Alerts column of its devices is not a clean result.
 */
export function UncheckedPlatformNotice(props: NoticeProps & { devices: number }) {
  const { entry, devices } = props;
  return (
    <Callout
      tone="warning"
      role="note"
      title={`${entry.label}: not checked for advisories (${devices} device${devices === 1 ? '' : 's'})`}
      action={settingsAction(props)}
    >
      {coverageReason(entry).text} No alert on these devices does not mean no vulnerabilities.
    </Callout>
  );
}

/** Under a device's header: what its platform is checked against, or why nothing checks it. */
export function DeviceCoverageLine(props: NoticeProps) {
  const { entry } = props;
  if (!entry.reason) {
    return (
      <div className="text-muted" data-testid="advisory-coverage" style={{ fontSize: '0.9em', marginBottom: '0.75rem' }}>
        {coverageSummary(entry)}
      </div>
    );
  }
  return (
    <div data-testid="advisory-coverage" style={{ marginBottom: '0.75rem' }}>
      <Callout
        tone="warning"
        role="note"
        title={`${entry.label} is not checked for advisories`}
        action={settingsAction(props)}
      >
        {coverageReason(entry).text}
      </Callout>
    </div>
  );
}
