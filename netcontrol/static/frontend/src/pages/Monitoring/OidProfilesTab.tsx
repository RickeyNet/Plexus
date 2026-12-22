import { useId, useMemo, useState } from 'react';

import { DeleteButton } from '@/components/DeleteButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { useAuthStatus } from '@/api/auth';
import { useDeleteOidProfile, useOidProfiles, type OidProfile } from '@/api/monitoring';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { usePendingKeys } from '@/lib/usePendingKeys';

import { MibsPanel } from './MibsPanel';
import { OidProfileModal } from './OidProfileModal';
import { OidWalkPanel } from './OidWalkPanel';
import { RestPollersPanel } from './RestPollersPanel';
import { assignmentText, parseOidEntries } from './oidProfiles';

const VENDOR_DEFAULTS: { vendor: string; metric: string; oid: string }[] = [
  { vendor: 'Cisco IOS', metric: 'CPU 5min', oid: '1.3.6.1.4.1.9.9.109.1.1.1.1.8' },
  { vendor: 'Cisco IOS', metric: 'Memory Used', oid: '1.3.6.1.4.1.9.9.48.1.1.1.5' },
  { vendor: 'Juniper', metric: 'CPU', oid: '1.3.6.1.4.1.2636.3.1.13.1.8' },
  { vendor: 'Juniper', metric: 'Memory', oid: '1.3.6.1.4.1.2636.3.1.13.1.11' },
  { vendor: 'Arista', metric: 'CPU', oid: '1.3.6.1.2.1.25.3.3.1.2' },
  { vendor: 'Generic', metric: 'sysUpTime', oid: '1.3.6.1.2.1.1.3.0' },
  { vendor: 'Generic', metric: 'ifHCInOctets', oid: '1.3.6.1.2.1.31.1.1.1.6' },
  { vendor: 'Generic', metric: 'ifHCOutOctets', oid: '1.3.6.1.2.1.31.1.1.1.10' },
];

export function OidProfilesTab() {
  const { confirm, alert } = useDialogs();
  const fid = useId();
  const [vendor, setVendor] = useState('');
  // One unfiltered fetch, filtered here: the vendor list must keep every
  // vendor while one of them is selected.
  const query = useOidProfiles(null);
  const del = useDeleteOidProfile();
  const deleting = usePendingKeys<number>();
  // The poller sends a profile's OIDs to devices with the stored SNMP
  // credentials, so creating, changing and deleting one is admin-only.
  const isAdmin = useAuthStatus().data?.role === 'admin';

  const [modalId, setModalId] = useState<number | null | 'new'>(null);

  const data = query.data;
  const allProfiles: OidProfile[] = useMemo(
    () => (Array.isArray(data) ? data : (data?.profiles ?? [])),
    [data],
  );

  const allVendors = useMemo(() => {
    const set = new Set<string>();
    for (const p of allProfiles) if (p.vendor) set.add(p.vendor);
    return [...set].sort((a, b) => a.localeCompare(b));
  }, [allProfiles]);
  // A vendor whose last profile was deleted or renamed falls back to all vendors.
  const activeVendor = allVendors.includes(vendor) ? vendor : '';
  const profiles = useMemo(
    () => (activeVendor ? allProfiles.filter((p) => p.vendor === activeVendor) : allProfiles),
    [allProfiles, activeVendor],
  );

  async function handleDelete(p: OidProfile) {
    if (!(await confirm({ title: 'Delete OID profile', message: `Delete OID profile "${p.name}"?`, confirmLabel: 'Delete' }))) return;
    await deleting.run(p.id, async () => {
      try {
        await del.mutateAsync(p.id);
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });
  }

  return (
    <div className="stack">
      <div className="toolbar" style={{ justifyContent: 'space-between', alignItems: 'flex-end' }}>
        <div className="form-group" style={{ marginBottom: 0 }}>
          <label className="form-label" htmlFor={`${fid}-vendor`}>Vendor</label>
          <select id={`${fid}-vendor`} className="form-select" value={activeVendor} onChange={(e) => setVendor(e.target.value)}>
            <option value="">All vendors</option>
            {allVendors.map((v) => <option key={v} value={v}>{v}</option>)}
          </select>
        </div>
        {isAdmin && <button className="btn btn-primary" onClick={() => setModalId('new')}>+ New Profile</button>}
      </div>
      <p className="text-muted" style={{ margin: 0 }}>
        Each poll also reads the OIDs of the profiles that apply to a device (single values and table columns, row
        by row) and stores them as the metrics custom_&lt;metric_name&gt;, for charts, baselines and alert rules;
        text values show on the device page. A profile assigned to groups or devices applies to those; else one
        with a device type applies to the devices whose device type contains it; else one with a vendor to the
        devices of that vendor (the vendor of their built-in OIDs below); a profile with none of them applies to
        every device polled over SNMP. Remote pollers read them for their devices too.
      </p>

      {query.error && !query.data ? (
        <QueryError what="OID profiles" query={query} />
      ) : (
        query.isPending && <LoadingState />
      )}
      {query.data && (profiles.length === 0 ? (
        <div className="empty-state">
          {activeVendor
            ? `No custom OID profiles for ${activeVendor}.`
            : isAdmin ? 'No custom OID profiles. Click "+ New Profile" to create one.' : 'No custom OID profiles.'}
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
          {profiles.map((p) => {
            const oidCount = parseOidEntries(p.oids_json).length;
            return (
              <div key={p.id} className="card">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <div>
                    <strong>{p.name}</strong>
                    {p.vendor && <span className="badge badge-info" style={{ marginLeft: '0.5rem' }}>{p.vendor}</span>}
                    {p.device_type && <span className="text-muted" style={{ marginLeft: '0.5rem' }}>{p.device_type}</span>}
                    {(p.group_ids?.length ?? 0) + (p.host_ids?.length ?? 0) > 0 && (
                      <span className="text-muted" style={{ marginLeft: '0.5rem' }}>
                        assigned to {assignmentText(p.group_ids?.length ?? 0, p.host_ids?.length ?? 0)}
                      </span>
                    )}
                  </div>
                  {isAdmin && (
                    <div style={{ display: 'flex', gap: '0.5rem' }}>
                      <button className="btn btn-sm btn-secondary" onClick={() => setModalId(p.id)}>Edit</button>
                      <DeleteButton busy={deleting.isPending(p.id)} onClick={() => void handleDelete(p)} />
                    </div>
                  )}
                </div>
                <div className="text-muted" style={{ fontSize: '0.85em', marginTop: '0.25rem' }}>
                  {p.description || ''} · {oidCount} OID mapping{oidCount !== 1 ? 's' : ''}
                </div>
              </div>
            );
          })}
        </div>
      ))}

      <MibsPanel isAdmin={isAdmin} />
      {isAdmin && <OidWalkPanel />}
      <RestPollersPanel isAdmin={isAdmin} />

      <div className="card">
        <h4 style={{ marginTop: 0 }}>Built-in Vendor OIDs</h4>
        <p className="text-muted" style={{ marginBottom: '0.75rem' }}>These OIDs are polled automatically based on device type detection.</p>
        <table className="data-table">
          <thead><tr><th>Vendor</th><th>Metric</th><th>OID</th></tr></thead>
          <tbody>
            {VENDOR_DEFAULTS.map((d, i) => (
              <tr key={i}>
                <td>{d.vendor}</td>
                <td>{d.metric}</td>
                <td><code>{d.oid}</code></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <OidProfileModal
        mode={modalId === 'new' ? 'create' : modalId != null ? 'edit' : null}
        profileId={typeof modalId === 'number' ? modalId : null}
        onClose={() => setModalId(null)}
      />
    </div>
  );
}
