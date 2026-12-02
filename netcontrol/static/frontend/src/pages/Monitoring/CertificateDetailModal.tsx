import type { ReactNode } from 'react';

import { useCertificateDetail, type Certificate } from '@/api/certificates';
import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { DefinitionList } from '@/components/DefinitionList';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { formatBackendDate, formatBackendDateTime } from '@/lib/datetime';

import {
  certificateWhere,
  daysLeftText,
  keyText,
  nameMatchText,
  SOURCE_LABEL,
  TIER_TONE,
  trustText,
} from './certificates';

// One certificate: its fields, the chain the device sent, and the earlier
// certificates it replaced. An OPNsense certificate (read only, no id) shows
// what the list row has.
export function CertificateDetailModal({ cert, onClose }: { cert: Certificate; onClose: () => void }) {
  const detail = useCertificateDetail(cert.id);
  const data = detail.data ?? null;
  const c = data ?? cert;

  const rows: [string, ReactNode][] = [
    ['Source', SOURCE_LABEL[c.source] ?? c.source],
    ['Expires', <span key="exp">{formatBackendDateTime(c.not_after)} <Badge tone={TIER_TONE[c.tier]} size="sm">{daysLeftText(c.days_left)}</Badge></span>],
  ];
  if (c.not_before) rows.push(['Valid from', formatBackendDateTime(c.not_before)]);
  if (c.subject) rows.push(['Subject', <code key="s">{c.subject}</code>]);
  else if (c.common_name) rows.push(['Common name', c.common_name]);
  if (c.issuer) rows.push(['Issuer', <code key="i">{c.issuer}</code>]);
  if (c.sans.length) rows.push(['Names', c.sans.join(', ')]);
  if (c.source === 'scan') {
    rows.push(['Trust', [trustText(c), nameMatchText(c.name_matches)].filter(Boolean).join(', ')]);
    rows.push(['Key', keyText(c.key_type, c.key_bits)]);
    rows.push(['Signature', c.signature_algorithm || '-']);
    rows.push(['Serial', <code key="sn">{c.serial || '-'}</code>]);
    rows.push(['SHA-256 fingerprint', <code key="fp" style={{ wordBreak: 'break-all' }}>{c.fingerprint_sha256}</code>]);
    rows.push(['First seen', formatBackendDateTime(c.first_seen_at)]);
    rows.push(['Last seen', formatBackendDateTime(c.last_seen_at)]);
    if (c.status === 'missing') rows.push(['Now', `No longer served (${c.detail || 'no certificate'})`]);
  }
  if (c.weak.length) rows.push(['Weak', c.weak.join(', ')]);
  if (c.covered_by) rows.push(['Expiry alerts', `Raised by ${c.covered_by}, not here`]);
  if (c.location) rows.push(['Where it lives', c.location]);
  if (c.notes) rows.push(['Notes', <span key="n" style={{ whiteSpace: 'pre-wrap' }}>{c.notes}</span>]);
  if (data?.schedule) {
    rows.push(['Last check', `${formatBackendDateTime(data.schedule.last_scan_at)} (${data.schedule.last_result || '-'})`]);
    rows.push(['Next check', formatBackendDateTime(data.schedule.next_scan_at)]);
  }

  return (
    <Modal isOpen onClose={onClose} title={`Certificate ${certificateWhere(cert)}`} size="medium"
      footer={<button type="button" className="btn btn-secondary" onClick={onClose}>Close</button>}>
      <div className="stack">
        <DefinitionList rows={rows} label="Certificate" />
        {cert.id != null && detail.isError && !data && <QueryError what="certificate" query={detail} />}
        {cert.id != null && detail.isPending && <LoadingState />}
        {data && data.chain.length > 0 && (
          <section>
            <h3>Chain sent by the device</h3>
            <DataTable aria-label="Certificate chain">
              <thead>
                <tr><th>#</th><th>Subject</th><th>Issuer</th><th>Expires</th><th>Key</th><th>Signature</th></tr>
              </thead>
              <tbody>
                {data.chain.map((entry, i) => (
                  <tr key={entry.fingerprint_sha256 || i}>
                    <td>{i === 0 ? 'Leaf' : entry.is_ca ? 'CA' : i}</td>
                    <td><code>{entry.subject}</code>{entry.self_signed && <> <Badge size="sm">self-signed</Badge></>}</td>
                    <td><code>{entry.issuer}</code></td>
                    <td>{formatBackendDate(entry.not_after)}</td>
                    <td>{keyText(entry.key_type, entry.key_bits)}</td>
                    <td>{entry.signature_algorithm}</td>
                  </tr>
                ))}
              </tbody>
            </DataTable>
          </section>
        )}
        {data && data.changes.length > 0 && (
          <section>
            <h3>Replaced certificates</h3>
            <DataTable aria-label="Certificate changes">
              <thead>
                <tr><th>When</th><th>Old fingerprint</th><th>Old expiry</th><th>New expiry</th></tr>
              </thead>
              <tbody>
                {data.changes.map((ch, i) => (
                  <tr key={`${ch.changed_at}-${i}`}>
                    <td>{formatBackendDateTime(ch.changed_at)}</td>
                    <td><code>{ch.old_fingerprint.slice(0, 16)}…</code></td>
                    <td>{formatBackendDate(ch.old_not_after)}</td>
                    <td>{formatBackendDate(ch.new_not_after)}</td>
                  </tr>
                ))}
              </tbody>
            </DataTable>
          </section>
        )}
      </div>
    </Modal>
  );
}
