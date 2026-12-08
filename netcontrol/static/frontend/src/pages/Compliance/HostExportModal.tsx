import { useId, useMemo, useState } from 'react';

import {
  hostExportUrl,
  useComplianceProfiles,
  useInventoryGroups,
  type ComplianceExportFormat,
} from '@/api/compliance';
import { groupLabel } from '@/api/inventory';
import { Modal } from '@/components/Modal';

import { profileHasHostRules } from './merakiHelpers';

const FORMATS: { key: ComplianceExportFormat; label: string; hint: string }[] = [
  {
    key: 'xlsx',
    label: 'Excel workbook',
    hint: 'Tabs: Summary, By profile, By host, Remediation plan, then the findings to fix for each profile.',
  },
  { key: 'csv', label: 'CSV', hint: 'One file with every finding to fix, the profile in the first column.' },
];

/**
 * Download the latest host compliance status as a workbook or CSV: the
 * overall numbers, the counts per profile and per host, a remediation plan
 * (each failing rule, its fix commands and risk, and the hosts that fail it)
 * and the findings of each profile. Narrowed to one profile or inventory
 * group when chosen.
 */
export function HostExportModal({ onClose }: { onClose: () => void }) {
  const fid = useId();
  const profiles = useComplianceProfiles();
  const groups = useInventoryGroups(false);

  const [profileId, setProfileId] = useState<number | null>(null);
  const [groupId, setGroupId] = useState<number | null>(null);
  const [format, setFormat] = useState<ComplianceExportFormat>('xlsx');
  const [includePassed, setIncludePassed] = useState(false);

  const hostProfiles = useMemo(() => (profiles.data || []).filter(profileHasHostRules), [profiles.data]);
  const href = hostExportUrl({ format, profileId, groupId, includePassed });
  const parseId = (value: string) => (value ? parseInt(value, 10) : null);

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Export Host Compliance"
      size="small"
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <a className="btn btn-primary" href={href} download onClick={onClose}>
            Download {format === 'xlsx' ? 'Excel' : 'CSV'}
          </a>
        </>
      }
    >
      <p style={{ margin: '0 0 0.75rem', fontSize: '0.9em' }}>
        Uses the latest scan of each host against each profile. Run a scan first for current results.
      </p>
      <div className="form-group">
        <label className="form-label" htmlFor={`${fid}-profile`}>Profile</label>
        <select
          id={`${fid}-profile`}
          className="form-select"
          value={profileId ?? ''}
          onChange={(e) => setProfileId(parseId(e.target.value))}
        >
          <option value="">All profiles</option>
          {hostProfiles.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
      </div>
      <div className="form-group">
        <label className="form-label" htmlFor={`${fid}-group`}>Inventory group</label>
        <select
          id={`${fid}-group`}
          className="form-select"
          value={groupId ?? ''}
          onChange={(e) => setGroupId(parseId(e.target.value))}
        >
          <option value="">All groups</option>
          {(groups.data || []).map((g) => (
            <option key={g.id} value={g.id}>
              {groupLabel(g)}
            </option>
          ))}
        </select>
      </div>
      <div className="form-group">
        <label className="form-label" htmlFor={`${fid}-format`}>Format</label>
        <select
          id={`${fid}-format`}
          className="form-select"
          value={format}
          onChange={(e) => setFormat(e.target.value as ComplianceExportFormat)}
        >
          {FORMATS.map((f) => (
            <option key={f.key} value={f.key}>
              {f.label}
            </option>
          ))}
        </select>
        <div style={{ fontSize: '0.85em', color: 'var(--text-muted)', marginTop: '0.25rem' }}>
          {FORMATS.find((f) => f.key === format)?.hint}
        </div>
      </div>
      <div className="form-group">
        <label style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', cursor: 'pointer' }}>
          <input type="checkbox" checked={includePassed} onChange={(e) => setIncludePassed(e.target.checked)} />
          Also list the rules that pass
        </label>
      </div>
    </Modal>
  );
}
