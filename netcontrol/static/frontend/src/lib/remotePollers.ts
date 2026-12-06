/**
 * Pure helpers of the remote poller screens: the "Polled by" select value,
 * state labels and the commands that start an agent.
 */
import type {
  FailoverChoice,
  FailoverInfo,
  HostPollerMode,
  PollRowPoller,
  PollerChoice,
  PollerState,
} from '@/api/remotePollers';

/** The select value: `inherit`, `central` or `poller:<id>`. */
export type PolledByValue = string;

/** The poller id of a `poller:<id>` select value, else null. */
function pollerIdOf(value: string): number | null {
  const match = /^poller:(\d+)$/.exec(value);
  return match ? Number(match[1]) : null;
}

export function polledByValue(mode: HostPollerMode, pollerId: number | null): PolledByValue {
  if (mode === 'poller' && pollerId != null) return `poller:${pollerId}`;
  return mode === 'poller' ? 'central' : mode;
}

/** A group's value: its poller, else `central`. */
export function groupPolledByValue(pollerId: number | null | undefined): PolledByValue {
  return pollerId != null ? `poller:${pollerId}` : 'central';
}

export function parsePolledBy(value: PolledByValue): { mode: HostPollerMode; poller_id: number | null } {
  const pollerId = pollerIdOf(value);
  if (pollerId != null) return { mode: 'poller', poller_id: pollerId };
  return { mode: value === 'inherit' ? 'inherit' : 'central', poller_id: null };
}

/** The failover select value: `central`, `none` or `poller:<id>` (a backup). */
export function failoverValue(choice: FailoverChoice): string {
  if (choice.failover_policy === 'poller' && choice.backup_poller_id != null) return `poller:${choice.backup_poller_id}`;
  return choice.failover_policy === 'none' ? 'none' : 'central';
}

export function parseFailover(value: string): FailoverChoice {
  const pollerId = pollerIdOf(value);
  if (pollerId != null) return { failover_policy: 'poller', backup_poller_id: pollerId };
  return { failover_policy: value === 'none' ? 'none' : 'central', backup_poller_id: null };
}

/** The options of a poller's failover select: central, a backup (any other poller), none. */
export function failoverOptions(
  pollers: { id: number; name: string; enabled: boolean }[],
  selfId: number | null = null,
): { value: string; label: string }[] {
  return [
    { value: 'central', label: 'Central polls its hosts' },
    ...pollers
      .filter((p) => p.id !== selfId)
      .map((p) => ({ value: `poller:${p.id}`, label: `Backup: ${p.name}${p.enabled ? '' : ' (disabled: central)'}` })),
    { value: 'none', label: 'None: its hosts wait' },
  ];
}

/** Where a failed poller's hosts are polled meanwhile, e.g. "polled centrally". */
export function failoverTarget(info: FailoverInfo): string {
  return info.to === 'poller' ? `polled by ${info.poller_name ?? 'its backup poller'}` : 'polled centrally';
}

function choiceLabel(choice: PollerChoice): string {
  return choice.enabled ? choice.name : `${choice.name} (disabled: polled centrally)`;
}

/** The options of the "Polled by" select of a host or a group. */
export function polledByOptions(
  kind: 'host' | 'group',
  choices: PollerChoice[],
  groupPollerId: number | null = null,
): { value: PolledByValue; label: string }[] {
  const options: { value: PolledByValue; label: string }[] = [];
  if (kind === 'host') {
    const groupPoller = choices.find((c) => c.id === groupPollerId);
    options.push({ value: 'inherit', label: `Its group's (${groupPoller ? choiceLabel(groupPoller) : 'central'})` });
  }
  options.push({ value: 'central', label: 'Central (this server)' });
  for (const choice of choices) options.push({ value: `poller:${choice.id}`, label: choiceLabel(choice) });
  return options;
}

export const STATE_LABEL: Record<PollerState, string> = {
  online: 'Online',
  offline: 'Offline',
  disabled: 'Disabled',
  never: 'Not connected yet',
};

export const STATE_TONE: Record<PollerState, 'success' | 'danger' | 'neutral' | 'warning'> = {
  online: 'success',
  offline: 'danger',
  disabled: 'neutral',
  never: 'warning',
};

/** What the Devices tab says about a host a remote poller polls; '' when central. */
export function polledByText(poller: PollRowPoller | null | undefined): string {
  if (!poller) return '';
  if (poller.failover) {
    const target = failoverTarget(poller.failover);
    return `${target.charAt(0).toUpperCase()}${target.slice(1)} (failover from ${poller.name}).`;
  }
  if (poller.state === 'offline') {
    return `Polled by ${poller.name}, which is offline: no new data since it last checked in (not reported down).`;
  }
  if (poller.state === 'never') return `Polled by ${poller.name}, which has not checked in yet.`;
  return `Polled by ${poller.name}.`;
}

/** The image name of the compose file's default build (PLEXUS_IMAGE); the container user is uid 1000. */
export const AGENT_IMAGE = 'plexus-app:local';

/**
 * Writes the token file from standard input: the token is pasted at the
 * prompt of `cat`, so it is never on a command line (shell history, process
 * list), and the umask in the subshell creates the file owner-only. The old
 * file is removed first so a rotated token does not inherit its mode.
 */
export const TOKEN_FILE_COMMAND = '( umask 077; rm -f poller_token; cat > poller_token )';

/**
 * The commands that start an agent for `origin`, once TOKEN_FILE_COMMAND has
 * written the token file: the agent reads the token from that file, so it
 * never shows in a process list.
 */
export function agentCommands(origin: string): { label: string; hint: string; text: string }[] {
  const url = origin.replace(/\/+$/, '');
  return [
    {
      label: 'Docker',
      hint: 'On the remote site. Uses the Plexus image; no database, no inbound port.',
      text: [
        'sudo chown 1000 poller_token',
        'docker run -d --name plexus-poller --restart unless-stopped \\',
        '  -v "$PWD/poller_token:/run/secrets/poller_token:ro" \\',
        `  -e PLEXUS_CENTRAL_URL=${url} \\`,
        '  -e PLEXUS_POLLER_TOKEN_FILE=/run/secrets/poller_token \\',
        `  ${AGENT_IMAGE} python -m netcontrol.remote_poller`,
      ].join('\n'),
    },
    {
      label: 'Python',
      hint: 'From a Plexus checkout with its requirements installed.',
      text: `python -m netcontrol.remote_poller --central-url ${url} --token-file poller_token`,
    },
  ];
}

export const POLLER_NAME_MAX = 100;

export function validatePollerName(name: string): string | undefined {
  const trimmed = name.trim();
  if (!trimmed) return 'Enter a name.';
  if (trimmed.length > POLLER_NAME_MAX) return `Use at most ${POLLER_NAME_MAX} characters.`;
  return undefined;
}
