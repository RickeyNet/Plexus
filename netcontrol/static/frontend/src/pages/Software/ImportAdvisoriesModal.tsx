import { FormEvent, useId, useState } from 'react';

import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';
import { Modal } from '@/components/Modal';
import { useDialogs } from '@/components/DialogProvider-context';
import { useImportSoftwareAdvisories } from '@/api/software';

import { parseAdvisoryImport } from './helpers';

interface Props {
  onClose: () => void;
}

const EXAMPLE = `[
  {
    "advisory_id": "cisco-sa-example",
    "kind": "advisory",
    "title": "Example advisory",
    "severity": "high",
    "cvss": 8.6,
    "platform": "ios-xe",
    "affected_versions": ["17.3.*", "<17.6.5"],
    "fixed_versions": ["17.6.5"],
    "cves": ["CVE-2026-0001"],
    "bug_ids": ["CSCwf67316"],
    "url": "https://example.com/advisory"
  },
  {
    "advisory_id": "FN74035",
    "kind": "field-notice",
    "title": "Example hardware field notice",
    "severity": "medium",
    "product_match": "C9300",
    "affected_versions": ["*"],
    "bug_ids": ["CSCwf67316"],
    "url": "https://example.com/field-notice"
  }
]`;

export function ImportAdvisoriesModal({ onClose }: Props) {
  const { alert, confirm } = useDialogs();
  const importAdvisories = useImportSoftwareAdvisories();
  const [text, setText] = useState('');
  const [problem, setProblem] = useState('');
  const [saveError, setSaveError] = useState<string | null>(null);
  const formId = useId();

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const parsed = parseAdvisoryImport(text);
    if (parsed.error) {
      setProblem(parsed.error);
      return;
    }
    setProblem('');
    setSaveError(null);
    const count = parsed.advisories.length;
    if (
      !(await confirm({
        title: 'Import advisories and field notices',
        message: `Import ${count} entr${count === 1 ? 'y' : 'ies'}? Any with the same ID as a stored entry replace it.`,
        confirmLabel: 'Import',
        confirmVariant: 'primary',
      }))
    )
      return;
    try {
      const res = await importAdvisories.mutateAsync(parsed.advisories);
      void alert(`Imported ${res.imported} entr${res.imported === 1 ? 'y' : 'ies'}.`);
      onClose();
    } catch (err) {
      setSaveError((err as Error).message);
    }
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Import Advisories & Field Notices"
      size="medium"
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <button type="button" className="btn btn-secondary" onClick={() => setText(EXAMPLE)}>
            Insert Example
          </button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={importAdvisories.isPending}>
            {importAdvisories.isPending ? 'Importing…' : 'Import'}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={submit}>
        {saveError && <Callout tone="danger">{saveError}</Callout>}
        <p className="text-muted" style={{ marginTop: 0 }}>
          Paste a JSON list of advisories and field notices (or an object with an <code>advisories</code> list).
          An entry with the same ID as a stored one replaces it. Only <code>advisory_id</code> and{' '}
          <code>affected_versions</code> are required.
        </p>
        <p className="text-muted">
          <code>kind</code> is <code>advisory</code> (the default) or <code>field-notice</code>; a field notice
          number is stored as <code>FN74035</code>. <code>bug_ids</code> lists Cisco bug IDs such as{' '}
          <code>CSCwf67316</code>. <code>&quot;*&quot;</code> in <code>affected_versions</code> is every version, for
          a hardware notice matched by <code>product_match</code>.
        </p>
        <div className="form-group">
          <textarea
            aria-label="Advisories and field notices JSON"
            className="form-textarea"
            rows={14}
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              setProblem('');
            }}
            placeholder={EXAMPLE}
            spellCheck={false}
            style={{ fontFamily: 'monospace', fontSize: '0.85em' }}
            required
            aria-invalid={!!problem}
          />
          <FieldError>{problem}</FieldError>
        </div>
      </form>
    </Modal>
  );
}
