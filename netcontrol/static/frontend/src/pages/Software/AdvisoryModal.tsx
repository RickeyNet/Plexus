import { FormEvent, useId, useState } from 'react';

import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { Modal } from '@/components/Modal';
import {
  type AdvisoryKind,
  type SoftwareAdvisory,
  type SoftwarePlatformInfo,
  useSaveSoftwareAdvisory,
} from '@/api/software';

import { bugIdsError, parseBugIds, parseVersionList, severitySourceLabel } from './helpers';

interface Props {
  advisory: SoftwareAdvisory | null;
  /** The kind a new entry starts as; an edited entry keeps its own. */
  defaultKind?: AdvisoryKind;
  platforms: SoftwarePlatformInfo[];
  severities: string[];
  onClose: () => void;
}

export function AdvisoryModal({ advisory, defaultKind = 'advisory', platforms, severities, onClose }: Props) {
  const save = useSaveSoftwareAdvisory();
  const isEdit = advisory != null;

  const [kind, setKind] = useState<AdvisoryKind>(advisory?.kind ?? defaultKind);
  const fieldNotice = kind === 'field-notice';
  const noun = fieldNotice ? 'Field Notice' : 'Advisory';
  const [advisoryId, setAdvisoryId] = useState(advisory?.advisory_id ?? '');
  const [title, setTitle] = useState(advisory?.title ?? '');
  const [severity, setSeverity] = useState(advisory?.severity ?? 'high');
  // A severity chosen here is the administrator's: CVE enrichment keeps it.
  const [severityTouched, setSeverityTouched] = useState(false);
  const [automaticSeverity, setAutomaticSeverity] = useState(false);
  const adminSeverity = advisory?.severity_source === 'admin';
  const [cvss, setCvss] = useState(advisory?.cvss == null ? '' : String(advisory.cvss));
  const [platform, setPlatform] = useState(advisory?.platform ?? '');
  const [productMatch, setProductMatch] = useState(advisory?.product_match ?? '');
  const [affected, setAffected] = useState((advisory?.affected_versions ?? []).join('\n'));
  const [fixed, setFixed] = useState((advisory?.fixed_versions ?? []).join('\n'));
  const [cves, setCves] = useState((advisory?.cves ?? []).join('\n'));
  const [bugIds, setBugIds] = useState((advisory?.bug_ids ?? []).join(', '));
  const [url, setUrl] = useState(advisory?.url ?? '');
  const [published, setPublished] = useState(advisory?.published ?? '');
  const [summary, setSummary] = useState(advisory?.summary ?? '');
  const [enabled, setEnabled] = useState(advisory?.enabled ?? true);
  const [errors, setErrors] = useState<{ advisoryId?: string; affected?: string; cvss?: string; bugIds?: string }>({});
  const [saveError, setSaveError] = useState<string | null>(null);
  const formId = useId();

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setErrors({});
    setSaveError(null);
    const affected_versions = parseVersionList(affected);
    if (!advisoryId.trim()) {
      setErrors({ advisoryId: fieldNotice ? 'A field notice number is required.' : 'An advisory ID is required.' });
      return;
    }
    if (affected_versions.length === 0) {
      setErrors({ affected: 'List at least one affected version.' });
      return;
    }
    const cvssNumber = cvss.trim() === '' ? null : Number(cvss);
    if (!fieldNotice && cvssNumber != null && (!Number.isFinite(cvssNumber) || cvssNumber < 0 || cvssNumber > 10)) {
      setErrors({ cvss: 'CVSS must be a number between 0 and 10.' });
      return;
    }
    const bugs = parseBugIds(bugIds);
    if (bugs.invalid.length > 0) {
      setErrors({ bugIds: bugIdsError(bugs.invalid) });
      return;
    }
    try {
      await save.mutateAsync({
        existing: isEdit,
        payload: {
          advisory_id: advisoryId.trim(),
          kind,
          title: title.trim(),
          severity,
          // A field notice has no CVSS score or CVEs of its own: a new one sends none, an edited one keeps what it has.
          cvss: fieldNotice ? (advisory?.cvss ?? null) : cvssNumber,
          platform,
          product_match: productMatch.trim(),
          affected_versions,
          fixed_versions: parseVersionList(fixed),
          cves: fieldNotice ? (advisory?.cves ?? []) : parseVersionList(cves.replace(/,/g, '\n')),
          bug_ids: bugs.ids,
          url: url.trim(),
          published: published.trim(),
          summary: summary.trim(),
          enabled,
          ...(automaticSeverity
            ? { severity_source: 'default' as const }
            : severityTouched
              ? { severity_source: 'admin' as const }
              : isEdit
                ? {}
                : { severity_source: 'default' as const }),
        },
      });
      onClose();
    } catch (err) {
      setSaveError((err as Error).message);
    }
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={isEdit ? `Edit ${advisory.advisory_id}` : `Add ${noun}`}
      size="medium"
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={save.isPending}>
            {save.isPending ? 'Saving…' : isEdit ? `Save ${noun}` : `Add ${noun}`}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={submit}>
        {saveError && <Callout tone="danger">{saveError}</Callout>}
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: '0 1rem' }}>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-kind`}>Kind</label>
            <select
              id={`${formId}-kind`}
              className="form-select"
              value={kind}
              onChange={(e) => {
                setKind(e.target.value as AdvisoryKind);
                setErrors((prev) => ({ ...prev, advisoryId: undefined, cvss: undefined }));
              }}
            >
              <option value="advisory">Security advisory</option>
              <option value="field-notice">Field notice</option>
            </select>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-advisory-id`}>
              {fieldNotice ? 'Field notice number' : 'Advisory ID'}
            </label>
            <input
              id={`${formId}-advisory-id`}
              className="form-input"
              value={advisoryId}
              onChange={(e) => {
                setAdvisoryId(e.target.value);
                setErrors((prev) => ({ ...prev, advisoryId: undefined }));
              }}
              disabled={isEdit}
              required
              maxLength={120}
              placeholder={fieldNotice ? 'FN74035' : 'cisco-sa-… or CVE-…'}
              aria-invalid={!!errors.advisoryId}
            />
            <FieldError>{errors.advisoryId}</FieldError>
            {fieldNotice && !isEdit && (
              <div className="text-muted" style={{ fontSize: '0.82em', marginTop: '0.25rem' }}>
                FN74035 or 74035; it is stored as FN74035.
              </div>
            )}
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-severity`}>{fieldNotice ? 'Impact rating' : 'Severity'}</label>
            <select
              id={`${formId}-severity`}
              className="form-select"
              value={severity}
              onChange={(e) => {
                setSeverity(e.target.value);
                setSeverityTouched(true);
                setAutomaticSeverity(false);
              }}
            >
              {severities.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
            <div className="text-muted" style={{ fontSize: '0.82em', marginTop: '0.25rem' }}>
              {fieldNotice
                ? "Cisco's rating of the notice's impact."
                : severityTouched
                  ? 'Set by you: CVE enrichment keeps it.'
                  : isEdit
                    ? severitySourceLabel(advisory.severity_source, advisory.cvss_source)
                    : 'Left as is, CVE enrichment may set it from the CVSS score.'}
            </div>
            {!fieldNotice && isEdit && (adminSeverity || severityTouched) && (
              <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.85em', marginTop: '0.3rem' }}>
                <input
                  type="checkbox"
                  checked={automaticSeverity}
                  onChange={(e) => {
                    setAutomaticSeverity(e.target.checked);
                    if (e.target.checked) setSeverityTouched(false);
                  }}
                />
                Let CVE enrichment set the severity
              </label>
            )}
          </div>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-title`}>Title</label>
          <input
            id={`${formId}-title`}
            className="form-input"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            maxLength={300}
            placeholder={fieldNotice ? 'What the field notice is about' : 'What the advisory is about'}
          />
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: fieldNotice ? '1fr 1fr' : '1fr 1fr 1fr', gap: '0 1rem' }}>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-platform`}>
              Platform <span className="text-muted">(blank = any)</span>
            </label>
            <select id={`${formId}-platform`} className="form-select" value={platform} onChange={(e) => setPlatform(e.target.value)}>
              <option value="">Any platform</option>
              {platforms.map((p) => (
                <option key={p.key} value={p.key}>
                  {p.label}
                </option>
              ))}
            </select>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-model-contains`}>
              Model contains <span className="text-muted">(optional)</span>
            </label>
            <input
              id={`${formId}-model-contains`}
              className="form-input"
              value={productMatch}
              onChange={(e) => setProductMatch(e.target.value)}
              maxLength={120}
              placeholder="e.g. C9300"
            />
          </div>
          {!fieldNotice && (
            <div className="form-group">
              <label className="form-label" htmlFor={`${formId}-cvss`}>
                CVSS <span className="text-muted">(optional)</span>
              </label>
              <input
                id={`${formId}-cvss`}
                className="form-input"
                value={cvss}
                onChange={(e) => {
                  setCvss(e.target.value);
                  setErrors((prev) => ({ ...prev, cvss: undefined }));
                }}
                inputMode="decimal"
                placeholder="9.8"
                aria-invalid={!!errors.cvss}
              />
              <FieldError>{errors.cvss}</FieldError>
            </div>
          )}
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0 1rem' }}>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-affected-versions`}>Affected versions, one per line</label>
            <textarea
              id={`${formId}-affected-versions`}
              className="form-textarea"
              rows={5}
              value={affected}
              onChange={(e) => {
                setAffected(e.target.value);
                setErrors((prev) => ({ ...prev, affected: undefined }));
              }}
              placeholder={'17.9.4a\n<17.6.5\n17.3.*\n16.12..16.12.9, !=16.12.5'}
              required
              aria-invalid={!!errors.affected}
            />
            <FieldError>{errors.affected}</FieldError>
            <div className="text-muted" style={{ fontSize: '0.82em', marginTop: '0.25rem' }}>
              Exact version, prefix with <code>*</code>, comparison (<code>&lt;</code>, <code>&lt;=</code>,{' '}
              <code>&gt;</code>, <code>&gt;=</code>, <code>!=</code>) or range <code>a..b</code>. Comma joins
              constraints that must all hold; each line is checked on its own. <code>*</code> alone is every
              version: with Model contains, for a hardware field notice.
            </div>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-fixed-versions`}>
              Fixed versions <span className="text-muted">(optional, one per line)</span>
            </label>
            <textarea
              id={`${formId}-fixed-versions`}
              className="form-textarea"
              rows={5}
              value={fixed}
              onChange={(e) => setFixed(e.target.value)}
              placeholder={'17.6.5\n17.9.5'}
            />
          </div>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0 1rem' }}>
          {!fieldNotice && (
            <div className="form-group">
              <label className="form-label" htmlFor={`${formId}-cves`}>
                CVEs <span className="text-muted">(optional)</span>
              </label>
              <input
                id={`${formId}-cves`}
                className="form-input"
                value={cves}
                onChange={(e) => setCves(e.target.value)}
                placeholder="CVE-2026-0001, CVE-2026-0002"
              />
            </div>
          )}
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-bug-ids`}>
              Bug IDs <span className="text-muted">(optional)</span>
            </label>
            <input
              id={`${formId}-bug-ids`}
              className="form-input"
              value={bugIds}
              onChange={(e) => {
                setBugIds(e.target.value);
                setErrors((prev) => ({ ...prev, bugIds: undefined }));
              }}
              placeholder="CSCwf67316, CSCwh12345"
              aria-invalid={!!errors.bugIds}
            />
            <FieldError>{errors.bugIds}</FieldError>
            <div className="text-muted" style={{ fontSize: '0.82em', marginTop: '0.25rem' }}>
              Cisco bug IDs, separated by commas or spaces. Searching the page for one finds this entry.
            </div>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-published`}>
              Published <span className="text-muted">(optional)</span>
            </label>
            <input
              id={`${formId}-published`}
              className="form-input"
              value={published}
              onChange={(e) => setPublished(e.target.value)}
              maxLength={40}
              placeholder="2026-09-30"
            />
          </div>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-url`}>
            URL <span className="text-muted">(optional)</span>
          </label>
          <input
            id={`${formId}-url`}
            className="form-input"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            maxLength={500}
            placeholder={
              fieldNotice
                ? 'https://www.cisco.com/c/en/us/support/docs/field-notices/…'
                : 'https://sec.cloudapps.cisco.com/security/center/content/CiscoSecurityAdvisory/…'
            }
          />
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-summary`}>
            Summary <span className="text-muted">(optional)</span>
          </label>
          <textarea
            id={`${formId}-summary`}
            className="form-textarea"
            rows={3}
            value={summary}
            onChange={(e) => setSummary(e.target.value)}
            maxLength={4000}
          />
        </div>
        <label style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
          <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} /> Enabled
          (devices are checked against this {fieldNotice ? 'field notice' : 'advisory'})
        </label>
      </form>
    </Modal>
  );
}
