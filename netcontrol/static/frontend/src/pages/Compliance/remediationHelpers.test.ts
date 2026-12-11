import { describe, expect, it } from 'vitest';

import {
  commandsEdited,
  confirmPhrase,
  findPlaceholders,
  groupHostCommands,
  nameList,
  outcomeSummary,
  parseCommands,
  phraseMatches,
  riskLabel,
  riskTone,
  ruleRisk,
  validateRuleFixFields,
} from './remediationHelpers';

describe('risk', () => {
  it('reads only known levels', () => {
    expect(ruleRisk({ remediation_risk: 'high' })).toBe('high');
    expect(ruleRisk({ remediation_risk: null })).toBeNull();
    expect(ruleRisk(undefined)).toBeNull();
    expect(riskLabel(null)).toBe('Risk not rated');
    expect(riskTone('high')).toBe('danger');
    expect(riskTone('low')).toBe('success');
  });
});

describe('commands per host', () => {
  it('groups the hosts that get the same commands', () => {
    const vty = ['line vty 0 4', 'transport input ssh'];
    expect(
      groupHostCommands([
        { hostname: 'sw1', commands: vty },
        { hostname: 'sw2', commands: null },
        { hostname: 'sw3', commands: [...vty] },
      ]),
    ).toEqual([
      { hostnames: ['sw1', 'sw3'], commands: vty },
      { hostnames: ['sw2'], commands: null },
    ]);
  });

  it('cuts a long list of names', () => {
    expect(nameList(['a', 'b'])).toBe('a, b');
    expect(nameList(['a', 'b', 'c'], 2)).toBe('a, b and 1 more');
  });
});

describe('commands', () => {
  it('parses lines and drops blanks and trailing spaces', () => {
    expect(parseCommands('line vty 0 4  \n\n transport input ssh\r\n')).toEqual([
      'line vty 0 4',
      ' transport input ssh',
    ]);
  });

  it('tells edited commands from the rule’s own', () => {
    expect(commandsEdited(['no ip http server'], ['no ip http server'])).toBe(false);
    expect(commandsEdited(['no ip http server'], ['no ip http server', 'no ip http secure-server'])).toBe(true);
    expect(commandsEdited(['ntp server 192.0.2.50'], ['ntp server 192.0.2.51'])).toBe(true);
  });

  it('finds example values', () => {
    expect(
      findPlaceholders(['ntp server 192.0.2.50 prefer', 'ip domain-name lab.example.com', 'snmp-server host <receiver>']),
    ).toEqual(['192.0.2.50', 'lab.example.com', '<receiver>']);
    expect(findPlaceholders(['no ip http server', 'logging host 192.0.2.50', 'logging host 192.0.2.50'])).toEqual([
      '192.0.2.50',
    ]);
    expect(findPlaceholders(['ntp server ntp1.corp.invalid'])).toEqual([]);
  });
});

describe('confirmation', () => {
  it('asks for the hostname or APPLY <count> only for high risk', () => {
    expect(confirmPhrase(['low', 'medium'], ['sw-a'])).toBeNull();
    expect(confirmPhrase(['high'], ['sw-a'])).toBe('sw-a');
    expect(confirmPhrase(['low', 'high'], ['sw-a', 'sw-b', 'sw-c'])).toBe('APPLY 3');
    expect(confirmPhrase(['high'], [])).toBeNull();
  });

  it('matches typed text exactly, ignoring surrounding spaces', () => {
    expect(phraseMatches('sw-a', ' sw-a ')).toBe(true);
    expect(phraseMatches('sw-a', 'SW-A')).toBe(false);
    expect(phraseMatches(null, '')).toBe(true);
  });
});

describe('outcomes', () => {
  it('summarises a settled bulk fix', () => {
    const row = (outcome: 'applied' | 'still_failing' | 'failed' | 'skipped') => ({
      host_id: 1,
      hostname: 'sw',
      outcome,
      error: null,
    });
    expect(outcomeSummary([row('applied'), row('applied'), row('skipped')])).toBe('2 fixed, 1 skipped');
    expect(outcomeSummary([])).toBe('No hosts');
  });
});

describe('rule editor validation', () => {
  it('checks the fix fields', () => {
    expect(validateRuleFixFields([{ name: 'a', remediation: ['x'], remediation_risk: 'low' }])).toBeNull();
    expect(validateRuleFixFields([{ name: 'a', remediation_risk: 'severe' }])).toMatch(/low, medium or high/);
    expect(validateRuleFixFields([{ name: 'a', remediation: 'no ip http server' }])).toMatch(/list of command/);
    expect(validateRuleFixFields([{ name: 'a', remediation_needs_edit: 'yes' }])).toMatch(/true or false/);
  });
});
