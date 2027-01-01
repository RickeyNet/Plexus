import { groupLabel, type InventoryGroupFull } from '@/api/inventory';
import { CustomDataFilter } from '@/components/CustomDataFilter';
import { toggleTag } from '@/lib/customData';
import {
  describeFilter,
  draftToFilter,
  EMPTY_DRAFT,
  type FilterDraft,
  HOST_STATUSES,
  type SearchMode,
  type TagMatch,
} from '@/lib/dynamicGroupFilter';

interface BuilderProps {
  formId: string;
  draft: FilterDraft;
  groups: InventoryGroupFull[];
  onChange: (patch: Partial<FilterDraft>) => void;
}

/**
 * The criteria of a dynamic group filter (`lib/dynamicGroupFilter.ts`), as a
 * dynamic group and a design check's selection of devices both hold them.
 * Criteria combine with AND; the choices within one are alternatives.
 */
export function DynamicGroupFilterBuilder({ formId, draft, groups, onChange }: BuilderProps) {
  return (
    <div role="group" aria-labelledby={`${formId}-criteria`} style={{ padding: '0.75rem', background: 'var(--bg-secondary)', border: '1px solid var(--border)', borderRadius: 6, marginBottom: '0.5rem' }}>
      <div id={`${formId}-criteria`} style={{ fontWeight: 600, marginBottom: '0.5rem' }}>
        Criteria (a host must match every criterion set)
      </div>

      <div className="form-group">
        <span className="form-label" id={`${formId}-groups`}>Inventory groups</span>
        <div role="group" aria-labelledby={`${formId}-groups`} style={{ maxHeight: 140, overflowY: 'auto', border: '1px solid var(--border)', borderRadius: 6, padding: '0.25rem 0.5rem' }}>
          {groups.length === 0 && <div className="text-muted">No inventory groups</div>}
          {groups.map((g) => (
            <label key={g.id} style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', padding: '0.1rem 0' }}>
              <input
                type="checkbox"
                checked={draft.groups.includes(g.id)}
                onChange={() => onChange({ groups: toggleTag(draft.groups, g.id) })}
              />
              {groupLabel(g)}
            </label>
          ))}
        </div>
        <label style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', marginTop: '0.25rem' }}>
          <input
            type="checkbox"
            checked={draft.includeSubgroups}
            onChange={(e) => onChange({ includeSubgroups: e.target.checked })}
          />
          Include sub-groups
        </label>
      </div>

      <div className="form-group">
        <span className="form-label">Tags, custom fields, manufacturer, device type, role, lifecycle status and site</span>
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
          <CustomDataFilter objectType="host" value={draft.data} onChange={(data) => onChange({ data })} deviceFacets />
          <label htmlFor={`${formId}-tag-match`} className="text-muted">Tags must match</label>
          <select
            id={`${formId}-tag-match`}
            className="form-select form-select-sm"
            style={{ width: 'auto' }}
            value={draft.tagMatch}
            onChange={(e) => onChange({ tagMatch: e.target.value as TagMatch })}
          >
            <option value="all">all selected</option>
            <option value="any">any selected</option>
          </select>
        </div>
        <small className="text-muted">{describeFilter(draftToFilter({ ...EMPTY_DRAFT, data: draft.data, tagMatch: draft.tagMatch }))}</small>
      </div>

      <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap' }}>
        <div className="form-group" style={{ flex: '1 1 200px' }}>
          <label className="form-label" htmlFor={`${formId}-platforms`}>Platforms (drivers)</label>
          <input
            id={`${formId}-platforms`}
            className="form-input"
            value={draft.platforms}
            onChange={(e) => onChange({ platforms: e.target.value })}
            placeholder="e.g. cisco_ios, juniper_junos"
          />
        </div>
        <div className="form-group" style={{ flex: '1 1 200px' }}>
          <span className="form-label" id={`${formId}-statuses`}>Status</span>
          <div role="group" aria-labelledby={`${formId}-statuses`} style={{ display: 'flex', gap: '0.75rem' }}>
            {HOST_STATUSES.map((s) => (
              <label key={s} style={{ display: 'flex', alignItems: 'center', gap: '0.35rem' }}>
                <input
                  type="checkbox"
                  checked={draft.statuses.includes(s)}
                  onChange={() => onChange({ statuses: toggleTag<string>(draft.statuses, s) })}
                />
                {s}
              </label>
            ))}
          </div>
        </div>
      </div>

      <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap' }}>
        <div className="form-group" style={{ flex: '2 1 240px' }}>
          <label className="form-label" htmlFor={`${formId}-search`}>Hostname or IP</label>
          <div style={{ display: 'flex', gap: '0.5rem' }}>
            <select
              aria-label="Match mode"
              className="form-select"
              style={{ width: 'auto' }}
              value={draft.searchMode}
              onChange={(e) => onChange({ searchMode: e.target.value as SearchMode })}
            >
              <option value="contains">contains</option>
              <option value="regex">matches regex</option>
            </select>
            <input
              id={`${formId}-search`}
              className="form-input"
              value={draft.searchValue}
              onChange={(e) => onChange({ searchValue: e.target.value })}
              placeholder={draft.searchMode === 'regex' ? 'e.g. ^access-sw[0-9]+' : 'e.g. access-'}
            />
          </div>
          {draft.searchMode === 'regex' && (
            <small className="text-muted">RE2 syntax, case-insensitive; lookarounds and backreferences are not supported.</small>
          )}
        </div>
        <div className="form-group" style={{ flex: '1 1 200px' }}>
          <label className="form-label" htmlFor={`${formId}-prefixes`}>IP within prefixes</label>
          <input
            id={`${formId}-prefixes`}
            className="form-input"
            value={draft.prefixes}
            onChange={(e) => onChange({ prefixes: e.target.value })}
            placeholder="e.g. 192.0.2.0/24, 2001:db8::/32"
          />
        </div>
      </div>
    </div>
  );
}
