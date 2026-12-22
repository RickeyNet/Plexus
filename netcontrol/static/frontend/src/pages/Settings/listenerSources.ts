import type { ListenerName, ListenerSourceSettings, ListenerSourcesState } from '@/api/settings';
import { parseAddressList } from '@/lib/virtualization';
import { isCidr, isIpAddress } from '@/pages/Jobs/jobInputs';

// The limits of netcontrol/listener_sources.py.
export const MAX_EXTRA_CIDRS = 256;
export const MAX_RATE_LIMIT = 1_000_000;

/** In the order the tab lists them. */
export const LISTENERS: readonly ListenerName[] = ['syslog', 'trap', 'flow', 'telemetry'];

export const LISTENER_LABEL: Record<ListenerName, string> = {
  syslog: 'Syslog',
  trap: 'SNMP traps',
  flow: 'NetFlow / IPFIX / sFlow',
  telemetry: 'Streaming telemetry',
};

export type RateLimitKey = `${ListenerName}_rate_limit`;

export const RATE_LIMIT_DEFAULT: Record<RateLimitKey, number> = {
  trap_rate_limit: 100,
  syslog_rate_limit: 1000,
  flow_rate_limit: 5000,
  telemetry_rate_limit: 1000,
};

export type ListenerSourceErrors = Partial<Record<keyof ListenerSourceSettings, string>>;

/** The networks typed one per line: trimmed, blanks and repeats dropped. */
export function extraNetworks(lines: string[]): string[] {
  return parseAddressList(lines.join('\n'));
}

/** The saved settings only: the counters are not sent back on save. */
export function listenerSourceSettings(draft: ListenerSourcesState): ListenerSourceSettings {
  return {
    policy: draft.policy,
    extra_cidrs: extraNetworks(draft.extra_cidrs),
    trap_rate_limit: draft.trap_rate_limit,
    syslog_rate_limit: draft.syslog_rate_limit,
    flow_rate_limit: draft.flow_rate_limit,
    telemetry_rate_limit: draft.telemetry_rate_limit,
  };
}

/** The checks the server makes on save (`sanitize_config(strict=True)`). */
export function validateListenerSources(draft: ListenerSourcesState): ListenerSourceErrors {
  const errors: ListenerSourceErrors = {};
  const networks = extraNetworks(draft.extra_cidrs);
  const invalid = networks.find((n) => !isIpAddress(n) && !isCidr(n));
  if (invalid !== undefined) {
    errors.extra_cidrs = `"${invalid}" is not an IP address or network, for example 198.51.100.0/24.`;
  } else if (networks.length > MAX_EXTRA_CIDRS) {
    errors.extra_cidrs = `At most ${MAX_EXTRA_CIDRS} extra networks (${networks.length} entered).`;
  }
  for (const listener of LISTENERS) {
    const key: RateLimitKey = `${listener}_rate_limit`;
    const value = draft[key];
    if (!Number.isInteger(value) || value < 0 || value > MAX_RATE_LIMIT) {
      errors[key] = `Enter a whole number from 0 to ${MAX_RATE_LIMIT.toLocaleString('en-US')}.`;
    }
  }
  return errors;
}

/**
 * A warning for settings that drop everything or nothing: the inventory
 * policy with no inventory address and no extra network, or `any`.
 */
export function policyWarning(state: ListenerSourcesState): string | null {
  if (state.policy === 'any') {
    return 'Every source address is accepted. A forged datagram from any address reaches the receivers; only the rate limits apply.';
  }
  if (state.inventory_addresses === 0 && extraNetworks(state.extra_cidrs).length === 0) {
    return 'No inventory host address is known and no extra network is set, so every syslog message, trap, flow datagram and telemetry stream is dropped.';
  }
  return null;
}
