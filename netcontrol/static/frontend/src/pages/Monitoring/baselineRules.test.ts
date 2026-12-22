// The baseline rule form and the alert metric a rule raises. Invented data.
import { describe, expect, it } from 'vitest';

import type { BaselineRule } from '@/api/baselines';

import {
  EMPTY_BASELINE_RULE_FORM,
  baselineAlertMetric,
  baselineMetricLabel,
  baselineMetricOfAlert,
  bodyFromBaselineForm,
  formFromBaselineRule,
  sensitivityLabel,
} from './baselineRules';

const RULE: BaselineRule = {
  id: 3,
  name: 'Core CPU',
  description: 'edge routers',
  metric_name: 'cpu_percent',
  host_id: null,
  group_id: 4,
  sensitivity: 2.5,
  min_samples: 50,
  learning_days: 21,
  enabled: true,
  severity: 'critical',
  cooldown_minutes: 15,
};

describe('baseline rule form', () => {
  it('round-trips a stored rule', () => {
    const form = formFromBaselineRule(RULE);
    expect(form.group_id).toBe('4');
    expect(form.host_id).toBe('');
    const { id: _id, ...stored } = RULE;
    expect(bodyFromBaselineForm(form)).toEqual(stored);
  });

  it('sends the defaults for blank numbers and the nearest bound for wild ones', () => {
    const body = bodyFromBaselineForm({
      ...EMPTY_BASELINE_RULE_FORM,
      name: ' CPU ',
      sensitivity: '',
      learning_days: '400',
      min_samples: 'x',
      cooldown_minutes: '-5',
    });
    expect(body).toMatchObject({
      name: 'CPU',
      sensitivity: 2,
      learning_days: 90,
      min_samples: 100,
      cooldown_minutes: 0,
      host_id: null,
      group_id: null,
    });
  });

  it('reads an unknown severity as warning', () => {
    expect(formFromBaselineRule({ ...RULE, severity: 'loud' }).severity).toBe('warning');
  });
});

describe('baseline alert metric', () => {
  it('is the rule metric behind a baseline_ prefix, and back', () => {
    expect(baselineAlertMetric('cpu_percent')).toBe('baseline_cpu_percent');
    expect(baselineMetricOfAlert('baseline_cpu_percent')).toBe('cpu_percent');
    expect(baselineMetricOfAlert('cpu')).toBeNull();
    expect(baselineMetricOfAlert('baseline_')).toBeNull();
    expect(baselineMetricOfAlert(null)).toBeNull();
  });

  it('labels known metrics and keeps other names', () => {
    expect(baselineMetricLabel('cpu_percent')).toBe('CPU %');
    expect(baselineMetricLabel('ups_output_load_pct')).toBe('ups_output_load_pct');
    expect(sensitivityLabel(2)).toBe('±2 standard deviations');
    expect(sensitivityLabel(1)).toBe('±1 standard deviation');
  });
});
