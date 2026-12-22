import { useId, useState, type FormEvent } from 'react';

import { useHostOptions } from '@/api/inventory';
import { useOidWalk } from '@/api/monitoring';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { FieldError } from '@/components/FieldError';

/**
 * Monitoring > Configure > OID Profiles, SNMP walk: walks an OID subtree of
 * one device from this server with its SNMP settings, so the OID of a value
 * to poll can be found. Admin only (it sends the stored SNMP credentials).
 */
export function OidWalkPanel() {
  const fid = useId();
  const hosts = useHostOptions();
  const walk = useOidWalk();
  const [hostId, setHostId] = useState('');
  const [oid, setOid] = useState('1.3.6.1.2.1.1');
  const [maxRows, setMaxRows] = useState('200');
  const [fieldError, setFieldError] = useState('');

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    const err = !hostId ? 'Choose a device' : !oid.trim() ? 'Enter an OID or a MIB object name' : '';
    setFieldError(err);
    if (err) return;
    const rows = Math.min(1000, Math.max(1, Number(maxRows) || 200));
    walk.mutate({ host_id: Number(hostId), oid: oid.trim(), max_rows: rows });
  }

  const result = walk.data;
  return (
    <div className="card">
      <h4 style={{ marginTop: 0 }}>SNMP walk</h4>
      <p className="text-muted" style={{ marginBottom: '0.75rem' }}>
        Walk a subtree of one device to find the OID of a value to poll. The walk runs from this server with the
        device&apos;s SNMP settings, not from a remote poller.
      </p>
      <form onSubmit={handleSubmit} style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap', alignItems: 'flex-end' }}>
        <div className="form-group" style={{ flex: '1 1 14rem', marginBottom: 0 }}>
          <label className="form-label" htmlFor={`${fid}-host`}>Device</label>
          <select id={`${fid}-host`} className="form-select" value={hostId} onChange={(e) => { setHostId(e.target.value); setFieldError(''); }}>
            <option value="">Choose a device</option>
            {(hosts.data ?? []).map((h) => <option key={h.id} value={h.id}>{h.hostname} ({h.ip_address})</option>)}
          </select>
        </div>
        <div className="form-group" style={{ flex: '2 1 16rem', marginBottom: 0 }}>
          <label className="form-label" htmlFor={`${fid}-oid`}>OID or MIB object name</label>
          <input id={`${fid}-oid`} className="form-input" value={oid} onChange={(e) => { setOid(e.target.value); setFieldError(''); }} />
        </div>
        <div className="form-group" style={{ flex: '0 1 7rem', marginBottom: 0 }}>
          <label className="form-label" htmlFor={`${fid}-rows`}>Max rows</label>
          <input id={`${fid}-rows`} className="form-input" type="number" min={1} max={1000} value={maxRows} onChange={(e) => setMaxRows(e.target.value)} />
        </div>
        <BusyButton type="submit" className="btn btn-primary" busy={walk.isPending} busyLabel="Walking…">Walk</BusyButton>
      </form>
      <FieldError>{fieldError}</FieldError>
      {walk.error && <Callout tone="danger">{walk.error.message}</Callout>}
      {result && (
        <div style={{ marginTop: '0.75rem' }}>
          {result.error && <Callout tone="warning">{result.error}</Callout>}
          {result.truncated && <Callout tone="info">The walk stopped at {result.rows.length} rows. Walk a deeper OID or raise Max rows.</Callout>}
          {result.rows.length === 0 ? (
            <div className="empty-state">The device returned nothing under {result.oid}.</div>
          ) : (
            <div style={{ maxHeight: '24rem', overflow: 'auto' }}>
              <table className="data-table">
                <thead><tr><th>OID</th><th>Name</th><th>Value</th></tr></thead>
                <tbody>
                  {result.rows.map((r) => (
                    <tr key={r.oid}>
                      <td><code>{r.oid}</code></td>
                      <td>{r.name ? <code>{r.name}</code> : <span className="text-muted">-</span>}</td>
                      <td>{r.value}{r.enum && <span className="text-muted"> ({r.enum})</span>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
