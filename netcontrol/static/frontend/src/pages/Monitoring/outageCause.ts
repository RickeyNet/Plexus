// The likely outage cause an availability alert keeps (`outage_cause`, JSON
// text, written by netcontrol.alert_outage_cause and netcontrol.outage_review),
// made ready to show on the alert page.

/** The same names as the notices use (`notification_channels._CAUSE_LABELS`). */
const CAUSE_LABELS: Record<string, string> = {
  regional_isp_outage: 'Regional ISP outage',
  isp_link_down: 'ISP link down',
  circuit_degradation: 'Circuit degradation',
  vpn: 'VPN or hub problem',
  power: 'Power problem',
  unknown: 'Unknown',
};

export interface CauseView {
  label: string;
  unknown: boolean;
  confidence: string;
  evidence: string[];
}

export interface OutageCauseView extends CauseView {
  /**
   * What was thought before a re-check changed the cause: null when no cause
   * was given then; absent when the cause was never changed.
   */
  before?: CauseView | null;
}

function causeView(value: unknown): CauseView | null {
  if (typeof value !== 'object' || value === null) return null;
  const { cause, confidence, evidence } = value as Record<string, unknown>;
  if (typeof cause !== 'string' || typeof confidence !== 'string' || !Array.isArray(evidence)) return null;
  return {
    label: CAUSE_LABELS[cause] ?? cause.replaceAll('_', ' '),
    unknown: cause === 'unknown',
    confidence,
    evidence: evidence.map(String),
  };
}

/** The stored cause; null for an alert with none, or with one that cannot be read. */
export function parseOutageCause(stored: string | null | undefined): OutageCauseView | null {
  if (!stored) return null;
  let value: unknown;
  try {
    value = JSON.parse(stored);
  } catch {
    return null;
  }
  const now = causeView(value);
  if (!now) return null;
  const earlier = (value as { thought_at_the_time?: unknown }).thought_at_the_time;
  if (earlier === undefined) return now;
  if (earlier === null) return { ...now, before: null };
  const before = causeView(earlier);
  return before ? { ...now, before } : now;
}
