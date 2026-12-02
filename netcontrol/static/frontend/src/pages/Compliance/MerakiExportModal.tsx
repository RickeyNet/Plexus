import { useId, useMemo, useState } from 'react';

import {
  merakiExportUrl,
  useComplianceProfiles,
  useMerakiChecks,
  useMerakiComplianceOrgs,
  type MerakiExportFormat,
} from '@/api/compliance';
import { Modal } from '@/components/Modal';

import { profileHasMerakiRules } from './merakiHelpers';

const FORMATS: { key: MerakiExportFormat; label: string; hint: string }[] = [
  {
    key: 'xlsx',
    label: 'Excel workbook',
    hint: 'Tabs: Summary, By topic, By target, Remediation plan, then the findings to fix for each topic.',
  },
  { key: 'csv', label: 'CSV', hint: 'One file with every finding to fix, the topic in the first column.' },
];

/**
 * Download the latest Meraki compliance status as a workbook or CSV: the
 * overall numbers, the counts per topic and per target, a remediation plan
 * (each failing check, its requirement and the targets that fail it) and the
 * findings of each topic with what to change. Narrowed to one organization,
 * profile or topic when chosen.
 */
export function MerakiExportModal({ onClose }: { onClose: () => void }) {
  const fid = useId();
  const orgs = useMerakiComplianceOrgs();
  const profiles = useComplianceProfiles();
  const checks = useMerakiChecks();

  const [orgRef, setOrgRef] = useState<number | null>(null);
  const [profileId, setProfileId] = useState<number | null>(null);
  const [category, setCategory] = useState('');
  const [format, setFormat] = useState<MerakiExportFormat>('xlsx');
  const [includePassed, setIncludePassed] = useState(false);

  const merakiProfiles = useMemo(
    () => (profiles.data || []).filter(profileHasMerakiRules),
    [profiles.data],
  );
  const topics = Object.entries(checks.data?.categories || {});
  const href = merakiExportUrl({ format, orgRef, profileId, category, includePassed });
  const parseId = (value: string) => (value ? parseInt(value, 10) : null);

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Export Meraki Compliance"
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
        Uses the latest scan of each organization, network, switch and SSID. Run a scan first for current results.
      </p>
      <div className="form-group">
        <label className="form-label" htmlFor={`${fid}-org`}>Organization</label>
        <select
          id={`${fid}-org`}
          className="form-select"
          value={orgRef ?? ''}
          onChange={(e) => setOrgRef(parseId(e.target.value))}
        >
          <option value="">All organizations</option>
          {(orgs.data || []).map((o) => (
            <option key={o.id} value={o.id}>
              {o.name}
            </option>
          ))}
        </select>
      </div>
      <div className="form-group">
        <label className="form-label" htmlFor={`${fid}-profile`}>Profile</label>
        <select
          id={`${fid}-profile`}
          className="form-select"
          value={profileId ?? ''}
          onChange={(e) => setProfileId(parseId(e.target.value))}
        >
          <option value="">All profiles</option>
          {merakiProfiles.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
      </div>
      <div className="form-group">
        <label className="form-label" htmlFor={`${fid}-topic`}>Topic</label>
        <select
          id={`${fid}-topic`}
          className="form-select"
          value={category}
          onChange={(e) => setCategory(e.target.value)}
        >
          <option value="">All topics</option>
          {topics.map(([key, label]) => (
            <option key={key} value={key}>
              {label}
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
          onChange={(e) => setFormat(e.target.value as MerakiExportFormat)}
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
          Also list the checks that pass
        </label>
      </div>
    </Modal>
  );
}
