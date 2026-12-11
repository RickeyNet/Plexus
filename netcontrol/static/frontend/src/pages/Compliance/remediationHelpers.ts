import type { Tone } from '@/lib/severity';

import type {
  RemediationHostOutcome,
  RemediationOutcome,
  RemediationRisk,
  RemediationRule,
} from '@/api/complianceRemediation';

const RISKS: readonly RemediationRisk[] = ['low', 'medium', 'high'];

/** The rule's risk, or null for a custom rule nobody rated. */
export function ruleRisk(rule: Pick<RemediationRule, 'remediation_risk'> | null | undefined): RemediationRisk | null {
  const risk = rule?.remediation_risk;
  return risk && RISKS.includes(risk) ? risk : null;
}

export function riskLabel(risk: RemediationRisk | null): string {
  if (risk === 'high') return 'High risk';
  if (risk === 'medium') return 'Medium risk';
  if (risk === 'low') return 'Low risk';
  return 'Risk not rated';
}

export function riskTone(risk: RemediationRisk | null): Tone {
  if (risk === 'high') return 'danger';
  if (risk === 'medium') return 'warning';
  if (risk === 'low') return 'success';
  return 'neutral';
}

/** One command per non-blank line, trailing spaces dropped (as the server cleans them). */
export function parseCommands(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((line) => line.replace(/\s+$/, ''))
    .filter((line) => line.trim() !== '');
}

/** True when the edited commands differ from the rule's own. */
export function commandsEdited(original: readonly string[], edited: readonly string[]): boolean {
  const base = parseCommands(original.join('\n'));
  return base.length !== edited.length || base.some((line, i) => line !== edited[i]);
}

/** Hosts a fix pushes the same commands to; null commands: not known before the push. */
export interface CommandGroup {
  hostnames: string[];
  commands: string[] | null;
}

/** Hosts grouped by the commands the fix pushes to them, in the order given. */
export function groupHostCommands(
  hosts: readonly { hostname: string; commands: string[] | null }[],
): CommandGroup[] {
  const groups = new Map<string, CommandGroup>();
  for (const { hostname, commands } of hosts) {
    const key = JSON.stringify(commands);
    const group = groups.get(key);
    if (group) group.hostnames.push(hostname);
    else groups.set(key, { hostnames: [hostname], commands });
  }
  return [...groups.values()];
}

/** "a, b and 3 more": the first names of a long list. */
export function nameList(names: readonly string[], max = 20): string {
  const shown = names.slice(0, max).join(', ');
  return names.length > max ? `${shown} and ${names.length - max} more` : shown;
}

// Mirrors netcontrol/compliance_guidance.py: documentation addresses, example
// domains and <placeholder> tokens must not reach a device unedited.
const PLACEHOLDER_RE =
  /\b(?:192\.0\.2\.\d{1,3}|198\.51\.100\.\d{1,3}|203\.0\.113\.\d{1,3}|2001:db8:[0-9a-f:]*|(?:[a-z0-9-]+\.)*example\.(?:com|net|org))\b|<[^<>\s][^<>]*>/gi;

/** The example values in the commands, each once, in order. */
export function findPlaceholders(commands: readonly string[]): string[] {
  const found: string[] = [];
  for (const command of commands) {
    for (const match of command.matchAll(PLACEHOLDER_RE)) {
      if (!found.includes(match[0])) found.push(match[0]);
    }
  }
  return found;
}

/**
 * What the user must type to apply a fix, or null when a plain click will
 * do: a high-risk fix on one host asks for its hostname, on several hosts for
 * "APPLY <count>".
 */
export function confirmPhrase(risks: readonly (RemediationRisk | null)[], hostnames: readonly string[]): string | null {
  if (!risks.includes('high') || hostnames.length === 0) return null;
  return hostnames.length === 1 ? hostnames[0] : `APPLY ${hostnames.length}`;
}

/** Whether the typed text matches the phrase (surrounding spaces ignored). */
export function phraseMatches(phrase: string | null, typed: string): boolean {
  return phrase == null || typed.trim() === phrase;
}

const OUTCOME_LABELS: Record<RemediationOutcome, string> = {
  applied: 'Fixed',
  still_failing: 'Still failing',
  failed: 'Push failed',
  skipped: 'Skipped',
};

export function outcomeLabel(outcome: RemediationOutcome): string {
  return OUTCOME_LABELS[outcome] ?? outcome;
}

export function outcomeTone(outcome: RemediationOutcome): Tone {
  if (outcome === 'applied') return 'success';
  if (outcome === 'still_failing') return 'warning';
  if (outcome === 'failed') return 'danger';
  return 'neutral';
}

/** "2 fixed, 1 still failing, 1 skipped" for a settled bulk fix. */
export function outcomeSummary(rows: readonly RemediationHostOutcome[]): string {
  const order: RemediationOutcome[] = ['applied', 'still_failing', 'failed', 'skipped'];
  const parts = order
    .map((o) => [o, rows.filter((r) => r.outcome === o).length] as const)
    .filter(([, n]) => n > 0)
    .map(([o, n]) => `${n} ${outcomeLabel(o).toLowerCase()}`);
  return parts.length ? parts.join(', ') : 'No hosts';
}

/**
 * The first problem with the fix fields of profile rules (the JSON rule
 * editor), or null. Mirrors validate_remediation_fields on the server.
 */
export function validateRuleFixFields(rules: readonly unknown[]): string | null {
  for (const raw of rules) {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) continue;
    const rule = raw as Record<string, unknown>;
    const name = typeof rule.name === 'string' && rule.name ? rule.name : '(unnamed)';
    const commands = rule.remediation;
    if (commands != null && (!Array.isArray(commands) || commands.some((c) => typeof c !== 'string'))) {
      return `Rule ${name}: remediation must be a list of command lines`;
    }
    for (const field of ['remediation_description', 'remediation_impact'] as const) {
      if (rule[field] != null && typeof rule[field] !== 'string') return `Rule ${name}: ${field} must be text`;
    }
    const risk = rule.remediation_risk;
    if (risk != null && risk !== '' && !RISKS.includes(risk as RemediationRisk)) {
      return `Rule ${name}: remediation_risk must be low, medium or high`;
    }
    if (rule.remediation_needs_edit != null && typeof rule.remediation_needs_edit !== 'boolean') {
      return `Rule ${name}: remediation_needs_edit must be true or false`;
    }
  }
  return null;
}
