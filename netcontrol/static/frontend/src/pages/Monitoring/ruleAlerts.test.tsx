// Configure > Rules: each rule's open alerts as a link to the Alerts list
// filtered to them, and the device a rule, suppression or SLA target is
// scoped to as a link to its page.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';

import { RuleAlertCount } from './RuleAlertCount';
import { ScopeLabel } from './ScopeLabel';
import { ruleOpenAlerts } from './ruleAlerts';

const data = { by_rule: { '7': 3 }, by_metric: { syslog_link_down: 2, trap_custom_4: 1 } };

const html = (node: React.ReactNode) => renderToStaticMarkup(<MemoryRouter>{node}</MemoryRouter>);

describe('ruleOpenAlerts', () => {
  it('counts an alert rule by id and a syslog or trap rule by its metric, each linking the filtered Alerts list', () => {
    expect(ruleOpenAlerts(data, { ruleId: 7 })).toEqual({ count: 3, to: '/monitoring/alerts?rule=7' });
    expect(ruleOpenAlerts(data, { metric: 'syslog_link_down' })).toEqual({
      count: 2,
      to: '/monitoring/alerts?metric=syslog_link_down',
    });
    expect(ruleOpenAlerts(data, { metric: 'trap_custom_4' })?.to).toBe('/monitoring/alerts?metric=trap_custom_4');
  });

  it('is null with none open or before the counts load', () => {
    expect(ruleOpenAlerts(data, { ruleId: 8 })).toBeNull();
    expect(ruleOpenAlerts(data, { metric: 'syslog_other' })).toBeNull();
    expect(ruleOpenAlerts(undefined, { ruleId: 7 })).toBeNull();
  });
});

describe('RuleAlertCount', () => {
  it('links the count, named for the rule', () => {
    const out = html(<RuleAlertCount counts={{ data, isPending: false }} rule={{ ruleId: 7 }} name="CPU high" />);
    expect(out).toContain('href="/monitoring/alerts?rule=7"');
    expect(out).toContain('aria-label="3 open alerts of CPU high"');
    expect(out).toContain('>3 open</a>');
  });

  it('shows 0 unlinked with none open, and - when the counts could not be read', () => {
    expect(html(<RuleAlertCount counts={{ data, isPending: false }} rule={{ ruleId: 9 }} name="x" />)).toBe(
      '<span class="text-muted">0</span>',
    );
    expect(html(<RuleAlertCount counts={{ isPending: false }} rule={{ ruleId: 7 }} name="x" />)).toBe(
      '<span class="text-muted">-</span>',
    );
  });
});

describe('ScopeLabel', () => {
  it('links a one-device scope to the device page', () => {
    const out = html(<ScopeLabel hostId={12} hostName="edge-a.example.com" everything="All devices" />);
    expect(out).toContain('Device: <a href="/devices/12" data-discover="true">edge-a.example.com</a>');
  });

  it('names a group or everything as text', () => {
    expect(html(<ScopeLabel groupName="East" everything="Global" />)).toBe('Group: East');
    expect(html(<ScopeLabel everything="All devices" />)).toBe('All devices');
  });
});
