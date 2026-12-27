// The draft of a diagnosis runbook in the editor, kept apart from the
// components so it is unit tested. In a draft a branch names a step or a
// finding by its `key`, not by position or code, so moving, removing or
// renaming never points a branch somewhere else.
import type { Runbook, RunbookBody, RunbookStep, RunbookStepKind } from '@/api/diagnosis';
import type { RunningCheckRead } from '@/api/runningChecks';
import { BASELINE_METRICS } from '@/pages/Monitoring/baselineRules';
import { isYesOrNo } from '@/pages/Monitoring/runningChecks';

/** The names in a comma separated list of alerts. */
export function alertNames(text: string): string[] {
  return text.split(',').map((n) => n.trim()).filter(Boolean);
}

/** `netcontrol/diagnosis_runbooks.py` `MAX_STEPS`. */
export const MAX_STEPS = 15;

export const STEP_KINDS: readonly { value: RunbookStepKind; label: string }[] = [
  { value: 'show', label: 'Read show commands' },
  { value: 'check', label: 'Check the running state' },
  { value: 'poll', label: 'Check a polled value' },
  { value: 'ping', label: 'Ping' },
  { value: 'path', label: 'Read the path test' },
];

/** The metrics a poll step may read (`running_checks.POLL_METRICS`). */
export const POLL_METRICS = [...BASELINE_METRICS, { value: 'uptime_seconds', label: 'Uptime (seconds)' }];

/** What a show step may read by name (`diagnosis_runbooks.SHOW_TOPICS`). */
export const SHOW_TOPICS = [
  ['system', 'Version and uptime'], ['cpu', 'CPU'], ['memory', 'Memory'], ['log', 'Log'],
  ['interfaces', 'Interface state'], ['counters', 'Interface error counters'], ['err_disabled', 'Error-disabled ports'],
  ['neighbors', 'Neighbors and ARP'], ['routes', 'Routes'], ['bgp', 'BGP'], ['ospf', 'OSPF'], ['eigrp', 'EIGRP'],
  ['isis', 'IS-IS'], ['vpn', 'VPN'], ['qos', 'QoS'], ['spanning_tree', 'Spanning tree'], ['mac_table', 'MAC table'],
  ['port_channel', 'Port channels'], ['environment', 'Environment'], ['modules', 'Modules'],
  ['redundancy', 'Redundancy'], ['gateway', 'Gateway redundancy'], ['ntp', 'Time sync'], ['poe', 'PoE'],
  ['dhcp', 'DHCP'], ['sessions', 'Sessions'],
].map(([value, label]) => ({ value, label }));

export const OUTCOMES = [
  { key: 'on_pass', label: 'If it passes' },
  { key: 'on_fail', label: 'If it fails' },
  { key: 'on_not_read', label: 'If it cannot be read' },
] as const;

export type Outcome = (typeof OUTCOMES)[number]['key'];

/** `next`, `step:<step key>` or `finish:<finding key>`. */
export type Target = string;

export interface StepDraft extends Record<Outcome, Target> {
  key: string;
  kind: RunbookStepKind;
  label: string;
  /** One command per line. */
  commands: string;
  /** What a show step reads with each device type's own commands. */
  topics: string[];
  read: Exclude<RunningCheckRead, 'metric'>;
  command: string;
  pattern: string;
  regex: boolean;
  protocol: string;
  virtual_ip: string;
  prefix: string;
  vrf: string;
  next_hop: string;
  metric: string;
  operator: string;
  expected: string;
  target: 'device' | 'silent_hop';
}

export interface FindingDraft {
  key: string;
  code: string;
  sentence: string;
}

export interface RunbookForm {
  name: string;
  description: string;
  device_types: string[];
  findings: FindingDraft[];
  /** The key of a finding. */
  defaultFinding: string;
  /** Comma-separated, as typed. */
  on_alerts: string;
  steps: StepDraft[];
}

let lastKey = 0;
const newKey = () => `k${++lastKey}`;

export function newStep(): StepDraft {
  return {
    key: newKey(),
    kind: 'show',
    label: '',
    commands: '',
    topics: [],
    read: 'neighbors',
    command: '',
    pattern: '',
    regex: false,
    protocol: '',
    virtual_ip: '',
    prefix: '',
    vrf: '',
    next_hop: '',
    metric: 'cpu_percent',
    operator: '>=',
    expected: '1',
    target: 'device',
    on_pass: 'next',
    on_fail: 'next',
    on_not_read: 'next',
  };
}

export const newFinding = (code = '', sentence = ''): FindingDraft => ({ key: newKey(), code, sentence });

export function emptyForm(): RunbookForm {
  const fallback = newFinding('inconclusive', 'The steps did not point to one cause.');
  return {
    name: '',
    description: '',
    on_alerts: '',
    device_types: [],
    findings: [fallback],
    defaultFinding: fallback.key,
    steps: [newStep()],
  };
}

const text = (value: unknown, fallback = '') => (value == null ? fallback : String(value));

function draftStep(step: RunbookStep): StepDraft {
  const p = step.params;
  const read = (p.params ?? {}) as Record<string, unknown>;
  const draft = newStep();
  return {
    ...draft,
    kind: step.kind,
    label: step.label,
    commands: Array.isArray(p.commands) ? p.commands.join('\n') : '',
    topics: Array.isArray(p.topics) ? p.topics.map(String) : [],
    read: (p.read as StepDraft['read'] | undefined) ?? draft.read,
    command: text(read.command),
    pattern: text(read.pattern),
    regex: read.regex === true,
    protocol: text(read.protocol),
    virtual_ip: text(read.virtual_ip),
    prefix: text(read.prefix),
    vrf: text(read.vrf),
    next_hop: text(read.next_hop),
    metric: text(p.metric, draft.metric),
    operator: text(p.operator, draft.operator),
    expected: text(p.expected, draft.expected),
    target: (p.target as StepDraft['target'] | undefined) ?? draft.target,
  };
}

export function formFromRunbook(runbook: Runbook): RunbookForm {
  const findings = Object.entries(runbook.findings).map(([code, sentence]) => newFinding(code, sentence));
  const steps = runbook.steps.map(draftStep);
  const findingKey = (code: string) => findings.find((f) => f.code === code)?.key ?? '';
  runbook.steps.forEach((step, i) => {
    for (const { key } of OUTCOMES) {
      const [kind, value] = step[key].split(':');
      if (kind === 'step') steps[i][key] = `step:${steps[Number(value) - 1]?.key ?? ''}`;
      else if (kind === 'finish') steps[i][key] = `finish:${findingKey(value)}`;
      else steps[i][key] = step[key];
    }
  });
  return {
    name: runbook.name,
    description: runbook.description,
    on_alerts: runbook.on_alerts.join(', '),
    device_types: [...runbook.device_types],
    findings,
    defaultFinding: findingKey(runbook.default_finding),
    steps,
  };
}

export function moveStep(steps: StepDraft[], index: number, by: -1 | 1): StepDraft[] {
  const to = index + by;
  if (to < 0 || to >= steps.length) return steps;
  const next = [...steps];
  [next[index], next[to]] = [next[to], next[index]];
  return next;
}

export interface TargetOption {
  value: Target;
  label: string;
}

/**
 * What one branch of the step at `index` may lead to: the next step, a later
 * step or a finding. A branch left pointing elsewhere (its step moved earlier
 * or was removed) stays listed, so what is shown is what is stored.
 */
export function targetOptions(form: RunbookForm, index: number, current: Target): TargetOption[] {
  const stepName = (i: number) => {
    const label = form.steps[i].label.trim();
    return `Step ${i + 1}${label ? `: ${label}` : ''}`;
  };
  const options: TargetOption[] = [
    { value: 'next', label: index === form.steps.length - 1 ? 'End with the default finding' : 'Go to the next step' },
    ...form.steps.slice(index + 1).map((s, i) => ({ value: `step:${s.key}`, label: `Go to ${stepName(index + 1 + i)}` })),
    ...form.findings.map((f) => ({ value: `finish:${f.key}`, label: `End: ${f.code.trim() || '(finding with no code)'}` })),
  ];
  if (!options.some((o) => o.value === current)) {
    const at = form.steps.findIndex((s) => `step:${s.key}` === current);
    let label = current.startsWith('step:') ? 'A removed step: choose again' : 'A removed finding: choose again';
    if (at >= 0) label = `${stepName(at)} (not a later step)`;
    options.unshift({ value: current, label });
  }
  return options;
}

// A blank is not 0: null is refused by the server.
const number = (value: string) => (value.trim() === '' || !Number.isFinite(Number(value)) ? null : Number(value));

function paramsFor(step: StepDraft): Record<string, unknown> {
  switch (step.kind) {
    case 'show':
      return {
        commands: step.commands.split('\n').map((c) => c.trim()).filter(Boolean),
        ...(step.topics.length && { topics: step.topics }),
      };
    case 'check': {
      const params = {
        command: { command: step.command.trim(), pattern: step.pattern, regex: step.regex },
        neighbors: { protocol: step.protocol },
        gateway: { virtual_ip: step.virtual_ip.trim() },
        route: { prefix: step.prefix.trim(), vrf: step.vrf.trim(), next_hop: step.next_hop.trim() },
      }[step.read];
      const yesOrNo = isYesOrNo(step.read, step.virtual_ip);
      return {
        read: step.read,
        params,
        operator: yesOrNo ? '==' : step.operator,
        expected: yesOrNo ? (Number(step.expected) === 0 ? 0 : 1) : number(step.expected),
      };
    }
    case 'poll':
      return { metric: step.metric, operator: step.operator, expected: number(step.expected) };
    case 'ping':
      return { target: step.target };
    default:
      return {};
  }
}

/** Why a draft cannot be saved: by step key, and for the runbook as a whole. */
export interface RunbookErrors {
  form: string;
  steps: Record<string, string>;
}

export const NO_ERRORS: RunbookErrors = { form: '', steps: {} };

/**
 * The body to send, or what cannot be put into one (a branch to something
 * removed, two findings with one code). Everything else the server checks.
 */
export function bodyFromForm(form: RunbookForm): { body: RunbookBody } | { errors: RunbookErrors } {
  const errors: RunbookErrors = { form: '', steps: {} };
  const codes = form.findings.map((f) => f.code.trim());
  const twice = codes.find((code, i) => codes.indexOf(code) !== i);
  if (twice !== undefined) errors.form = twice ? `Two findings have the code '${twice}'` : 'Two findings have no code';
  const defaultCode = form.findings.find((f) => f.key === form.defaultFinding)?.code.trim();
  if (defaultCode === undefined) errors.form = 'Choose the default finding';

  const steps = form.steps.map((step, index) => {
    const targets: Record<Outcome, string> = { on_pass: 'next', on_fail: 'next', on_not_read: 'next' };
    for (const { key, label } of OUTCOMES) {
      const [kind, ref] = step[key].split(':');
      let sent: string | undefined = 'next';
      if (kind === 'step') {
        const at = form.steps.findIndex((s) => s.key === ref);
        sent = at < 0 ? undefined : `step:${at + 1}`;
      } else if (kind === 'finish') {
        const finding = form.findings.find((f) => f.key === ref);
        sent = finding && `finish:${finding.code.trim()}`;
      }
      if (sent === undefined) {
        errors.steps[step.key] = `Step ${index + 1}: "${label}" leads to something that was removed. Choose again.`;
      } else targets[key] = sent;
    }
    return { kind: step.kind, label: step.label.trim(), params: paramsFor(step), ...targets };
  });

  if (errors.form || Object.keys(errors.steps).length) return { errors };
  return {
    body: {
      name: form.name.trim(),
      description: form.description.trim(),
      on_alerts: alertNames(form.on_alerts),
      device_types: form.device_types,
      findings: Object.fromEntries(form.findings.map((f) => [f.code.trim(), f.sentence.trim()])),
      default_finding: defaultCode ?? '',
      steps,
    },
  };
}

/** A refusal of the server: one that begins "Step N:" belongs to that step of the draft sent. */
export function errorsFromRefusal(message: string, steps: StepDraft[]): RunbookErrors {
  const at = /^Step (\d+): /.exec(message);
  const step = at ? steps[Number(at[1]) - 1] : undefined;
  return step ? { form: '', steps: { [step.key]: message } } : { form: message, steps: {} };
}
