import { toneColor } from '@/lib/severity';

import { findingOutcome } from './scanHelpers';

/** The Result cell of a findings table: PASS, FAIL, UNREADABLE or N/A in its tone. */
export function FindingResultCell({
  passed,
  unreadable,
  notApplicable,
}: {
  passed: boolean | null;
  unreadable?: boolean;
  notApplicable?: boolean;
}) {
  const { label, tone } = findingOutcome({ passed, unreadable, not_applicable: notApplicable });
  return <td style={{ color: toneColor(tone), fontWeight: 600, whiteSpace: 'nowrap' }}>{label}</td>;
}
