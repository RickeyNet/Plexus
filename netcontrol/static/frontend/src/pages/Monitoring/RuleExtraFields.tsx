import type { AlertRuleMatch } from '@/api/monitoring';
import { useTags } from '@/api/customData';
import { useGeoSites } from '@/api/floorPlan';
import { DeleteButton } from '@/components/DeleteButton';
import { DEVICE_TYPES } from '@/lib/deviceTypes';

import {
  MATCH_OPTIONS,
  MAX_CONDITION_GROUPS,
  MAX_GROUP_CONDITIONS,
  WEEKDAYS,
  newCondition,
  newGroup,
  type GroupDraft,
} from './ruleConditions';

const OPERATORS = ['>=', '>', '<=', '<', '==', '!='];

/**
 * The compound conditions of a rule: groups of comparisons on other device
 * metrics, each joined by its own All / Any, and joined with the rule's own
 * condition by `match`.
 */
export function CompoundConditionsFields({
  formId,
  match,
  onMatch,
  groups,
  onGroups,
  metricOptions,
}: {
  formId: string;
  match: AlertRuleMatch;
  onMatch: (m: AlertRuleMatch) => void;
  groups: GroupDraft[];
  onGroups: (g: GroupDraft[]) => void;
  metricOptions: { value: string; label: string }[];
}) {
  function setGroup(index: number, group: GroupDraft) {
    onGroups(groups.map((g, i) => (i === index ? group : g)));
  }

  return (
    <fieldset className="form-group" style={{ border: 0, padding: 0, margin: '0 0 0.75rem' }}>
      <legend className="form-label">More conditions (optional)</legend>
      {groups.length > 0 && (
        <div className="form-group" style={{ maxWidth: '22rem' }}>
          <label className="form-label" htmlFor={`${formId}-match`}>Fire when the condition above and the groups below match</label>
          <select id={`${formId}-match`} className="form-select" value={match} onChange={(e) => onMatch(e.target.value as AlertRuleMatch)}>
            {MATCH_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
        </div>
      )}
      {groups.map((group, gi) => (
        <div key={gi} className="card card-sm" style={{ marginBottom: '0.5rem' }}>
          <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'flex-end', flexWrap: 'wrap', marginBottom: '0.4rem' }}>
            <div className="form-group" style={{ flex: '1 1 12rem', marginBottom: 0 }}>
              <label className="form-label" htmlFor={`${formId}-group-${gi}-match`}>Group {gi + 1}: conditions that must match</label>
              <select
                id={`${formId}-group-${gi}-match`}
                className="form-select"
                value={group.match}
                onChange={(e) => setGroup(gi, { ...group, match: e.target.value as AlertRuleMatch })}
              >
                {MATCH_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
            </div>
            <DeleteButton
              label="Remove group"
              aria-label={`Remove group ${gi + 1}`}
              onClick={() => onGroups(groups.filter((_, i) => i !== gi))}
            />
          </div>
          {group.conditions.map((c, ci) => {
            const id = `${formId}-group-${gi}-cond-${ci}`;
            const setCondition = (next: typeof c) =>
              setGroup(gi, { ...group, conditions: group.conditions.map((x, i) => (i === ci ? next : x)) });
            const options = metricOptions.some((o) => o.value === c.metric)
              ? metricOptions
              : [...metricOptions, { value: c.metric, label: c.metric }];
            return (
              <div key={ci} style={{ display: 'flex', gap: '0.4rem', alignItems: 'flex-end', flexWrap: 'wrap', marginBottom: '0.3rem' }}>
                <div className="form-group" style={{ flex: '2 1 12rem', marginBottom: 0 }}>
                  <label className="form-label" htmlFor={`${id}-metric`}>Metric</label>
                  <select id={`${id}-metric`} className="form-select" value={c.metric} onChange={(e) => setCondition({ ...c, metric: e.target.value })}>
                    {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
                  </select>
                </div>
                <div className="form-group" style={{ flex: '0 1 5rem', marginBottom: 0 }}>
                  <label className="form-label" htmlFor={`${id}-operator`}>Operator</label>
                  <select id={`${id}-operator`} className="form-select" value={c.operator} onChange={(e) => setCondition({ ...c, operator: e.target.value })}>
                    {OPERATORS.map((o) => <option key={o} value={o}>{o}</option>)}
                  </select>
                </div>
                <div className="form-group" style={{ flex: '1 1 6rem', marginBottom: 0 }}>
                  <label className="form-label" htmlFor={`${id}-value`}>Value</label>
                  <input id={`${id}-value`} className="form-input" type="number" step="any" value={c.value} onChange={(e) => setCondition({ ...c, value: e.target.value })} />
                </div>
                <DeleteButton
                  label="Remove"
                  aria-label={`Remove condition ${ci + 1} of group ${gi + 1}`}
                  onClick={() => {
                    const rest = group.conditions.filter((_, i) => i !== ci);
                    onGroups(rest.length ? groups.map((g, i) => (i === gi ? { ...group, conditions: rest } : g)) : groups.filter((_, i) => i !== gi));
                  }}
                />
              </div>
            );
          })}
          {group.conditions.length < MAX_GROUP_CONDITIONS && (
            <button
              type="button"
              className="btn btn-sm btn-secondary"
              onClick={() => setGroup(gi, { ...group, conditions: [...group.conditions, newCondition()] })}
            >
              + Add condition
            </button>
          )}
        </div>
      ))}
      {groups.length < MAX_CONDITION_GROUPS && (
        <button type="button" className="btn btn-sm btn-secondary" onClick={() => onGroups([...groups, newGroup()])}>
          + Add condition group
        </button>
      )}
      <div className="form-help">
        Each condition compares another device metric read by the same poll. A metric the poll did not read
        decides nothing: the rule neither fires nor resolves on it.
      </div>
    </fieldset>
  );
}

export interface ScopeScheduleDraft {
  siteId: string;
  tagId: string;
  deviceType: string;
  days: number;
  start: string;
  end: string;
  timeZone: string;
}

/**
 * The narrower scope (site, tag, device type) on top of the group and
 * device, and the weekdays and hours the rule is watched.
 */
export function ScopeScheduleFields({
  formId,
  draft,
  onChange,
}: {
  formId: string;
  draft: ScopeScheduleDraft;
  onChange: (next: ScopeScheduleDraft) => void;
}) {
  const sites = useGeoSites();
  const tags = useTags();
  const set = (patch: Partial<ScopeScheduleDraft>) => onChange({ ...draft, ...patch });
  const deviceTypes = DEVICE_TYPES.some((t) => t.value === draft.deviceType) || !draft.deviceType
    ? DEVICE_TYPES
    : [...DEVICE_TYPES, { value: draft.deviceType, label: draft.deviceType }];

  return (
    <>
      <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
        <div className="form-group" style={{ flex: '1 1 10rem' }}>
          <label className="form-label" htmlFor={`${formId}-scope-site`}>Scope: Site</label>
          <select id={`${formId}-scope-site`} className="form-select" value={draft.siteId} onChange={(e) => set({ siteId: e.target.value })}>
            <option value="">Any site</option>
            {(sites.data ?? []).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </select>
        </div>
        <div className="form-group" style={{ flex: '1 1 10rem' }}>
          <label className="form-label" htmlFor={`${formId}-scope-tag`}>Scope: Tag</label>
          <select id={`${formId}-scope-tag`} className="form-select" value={draft.tagId} onChange={(e) => set({ tagId: e.target.value })}>
            <option value="">Any tag</option>
            {(tags.data ?? []).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
          </select>
        </div>
        <div className="form-group" style={{ flex: '1 1 10rem' }}>
          <label className="form-label" htmlFor={`${formId}-scope-type`}>Scope: Device type</label>
          <select id={`${formId}-scope-type`} className="form-select" value={draft.deviceType} onChange={(e) => set({ deviceType: e.target.value })}>
            <option value="">Any device type</option>
            {deviceTypes.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
          </select>
        </div>
      </div>
      <fieldset className="form-group" style={{ border: 0, padding: 0, margin: '0 0 0.75rem' }}>
        <legend className="form-label">Active on (none checked: every day)</legend>
        <div style={{ display: 'flex', gap: '0.6rem', flexWrap: 'wrap' }}>
          {WEEKDAYS.map((day, bit) => (
            <label key={day} style={{ display: 'flex', alignItems: 'center', gap: '0.25rem', fontSize: '0.88em' }}>
              <input
                type="checkbox"
                checked={Boolean(draft.days >> bit & 1)}
                onChange={(e) => set({ days: e.target.checked ? draft.days | (1 << bit) : draft.days & ~(1 << bit) })}
              />
              {day}
            </label>
          ))}
        </div>
      </fieldset>
      <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
        <div className="form-group" style={{ flex: '1 1 7rem' }}>
          <label className="form-label" htmlFor={`${formId}-sched-start`}>Active from</label>
          <input id={`${formId}-sched-start`} className="form-input" type="time" value={draft.start} onChange={(e) => set({ start: e.target.value })} />
        </div>
        <div className="form-group" style={{ flex: '1 1 7rem' }}>
          <label className="form-label" htmlFor={`${formId}-sched-end`}>Until</label>
          <input id={`${formId}-sched-end`} className="form-input" type="time" value={draft.end} onChange={(e) => set({ end: e.target.value })} />
        </div>
        <div className="form-group" style={{ flex: '2 1 12rem' }}>
          <label className="form-label" htmlFor={`${formId}-sched-tz`}>Time zone</label>
          <input
            id={`${formId}-sched-tz`}
            className="form-input"
            value={draft.timeZone}
            maxLength={64}
            onChange={(e) => set({ timeZone: e.target.value })}
            placeholder="UTC, or e.g. Europe/Amsterdam"
          />
        </div>
      </div>
      <div className="text-muted" style={{ fontSize: '0.82em', marginTop: '-0.4rem', marginBottom: '0.6rem' }}>
        A site, tag or device type narrows the group and device above: the rule covers devices that match all
        of them. Leave both times empty to watch all day; an end before the start runs past midnight. Outside
        its schedule the rule is paused: nothing new is raised and an open alert stays until a poll in hours
        finds it gone.
      </div>
    </>
  );
}
