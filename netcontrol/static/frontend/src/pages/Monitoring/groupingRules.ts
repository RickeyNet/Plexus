// The form of an alert grouping rule (GroupingRulesTab.tsx).
import type { GroupingRelation, GroupingRuleBody } from '@/api/groupingRules';

export const GROUPING_RELATIONS: readonly { value: GroupingRelation; label: string }[] = [
  { value: 'same_device', label: 'On the same device' },
  { value: 'linked_devices', label: 'On linked devices' },
  { value: 'same_site', label: 'At the same site' },
];

export interface GroupingRuleForm {
  title: string;
  alert_a: string;
  alert_b: string;
  relation: GroupingRelation;
  window_minutes: string;
}

export const EMPTY_GROUPING_RULE_FORM: GroupingRuleForm = {
  title: '',
  alert_a: '',
  alert_b: '',
  relation: 'same_device',
  window_minutes: '5',
};

export function formFromGroupingRule(rule: GroupingRuleBody): GroupingRuleForm {
  const { title, alert_a, alert_b, relation, window_minutes } = rule;
  return { title, alert_a, alert_b, relation, window_minutes: String(window_minutes) };
}

/** What is sent: exactly these fields (the server refuses any other). */
export function bodyFromGroupingRuleForm(form: GroupingRuleForm): GroupingRuleBody {
  return {
    title: form.title.trim(),
    alert_a: form.alert_a.trim(),
    alert_b: form.alert_b.trim(),
    relation: form.relation,
    window_minutes: Number(form.window_minutes),
  };
}

/** Whether a test of `tested` still answers for the form that now says `body`. */
export function sameGroupingRule(tested: GroupingRuleBody | undefined, body: GroupingRuleBody): boolean {
  return tested != null && JSON.stringify(tested) === JSON.stringify(body);
}
