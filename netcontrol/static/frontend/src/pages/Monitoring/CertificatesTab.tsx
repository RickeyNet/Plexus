import { useMemo, useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import { useCertificates } from '@/api/certificates';
import { Badge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { canWriteFeature } from '@/lib/tabGating';
import { useParamFilter, useParamText } from '@/lib/useLinkedParam';

import { CertificateDetailFromUrl } from './CertificateDetailModal';
import { CertificateTable } from './CertificateTable';
import {
  CERT_FILTER_PARAM,
  CERT_SEARCH_PARAM,
  CERTIFICATE_FILTERS,
  filterCounts,
  parseCertFilter,
  visibleCertificates,
  type CertificateFilter,
} from './certificates';
import { ManualCertificateModal } from './ManualCertificateModal';

// Monitoring -> Devices -> Certificates: every certificate Plexus knows of, the
// checked ones of inventory hosts, manual entries, the OPNsense
// firewalls' own and those BIG-IP virtual servers present, fewest days left first. The filter and search live in the
// URL, and a certificate's detail is `?cert=<key>`, so Back returns to the
// same list.
export function CertificatesTab() {
  const auth = useAuthStatus().data;
  const canWrite = canWriteFeature('monitoring', auth);
  const query = useCertificates();
  const [filterParam, setFilterParam] = useParamFilter(CERT_FILTER_PARAM, parseCertFilter);
  const filter: CertificateFilter = filterParam ?? 'all';
  const setFilter = (key: CertificateFilter) => setFilterParam(key === 'all' ? null : key);
  const [search, setSearch] = useParamText(CERT_SEARCH_PARAM);
  const [adding, setAdding] = useState(false);

  const all = useMemo(() => query.data?.certificates ?? [], [query.data]);
  const counts = useMemo(() => filterCounts(all), [all]);
  const shown = useMemo(() => visibleCertificates(all, filter, search), [all, filter, search]);

  return (
    <div className="stack stack-sm">
      <div className="toolbar" style={{ justifyContent: 'space-between', flexWrap: 'wrap' }}>
        <p className="text-muted" style={{ margin: 0, fontSize: 'var(--text-sm)', flex: '1 1 20rem' }}>
          The TLS certificate each inventory host presents on its management ports, read on a schedule
          {query.data ? ` (warning ${query.data.warning_days} days, critical ${query.data.critical_days} days before the end)` : ''},
          with manual entries for certificates no check reaches and the certificates OPNsense firewalls and BIG-IP virtual servers report.
        </p>
        {canWrite && <button className="btn btn-primary" onClick={() => setAdding(true)}>+ Add entry</button>}
      </div>
      {query.data && !query.data.enabled && (
        <Callout tone="info" title="Certificate checks are off">
          The scheduled checks are turned off in Settings &gt; Monitoring; Check now on a device still works.
        </Callout>
      )}
      <div className="toolbar" style={{ flexWrap: 'wrap' }}>
        <div role="group" aria-label="Filter certificates" style={{ display: 'flex', gap: 'var(--space-1)', flexWrap: 'wrap' }}>
          {CERTIFICATE_FILTERS.map((f) => (
            <Badge key={f.key} tone={filter === f.key ? 'primary' : 'neutral'} pressed={filter === f.key} onClick={() => setFilter(f.key)}>
              {f.label} ({counts[f.key]})
            </Badge>
          ))}
        </div>
        <input
          className="form-input form-input-sm"
          type="search"
          aria-label="Search certificates"
          placeholder="Host, name, issuer…"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>

      {query.isError && !query.data ? (
        <QueryError what="certificates" query={query} />
      ) : query.isPending ? (
        <LoadingState />
      ) : all.length === 0 ? (
        <EmptyState
          message="No certificates yet"
          description="Hosts are checked at a random time within the first interval after they are added; use Check now on a device page's Hardware tab to read one at once."
        />
      ) : shown.length === 0 ? (
        <EmptyState message="No certificate matches" description="Clear the search or pick another filter." />
      ) : (
        <CertificateTable certificates={shown} canWrite={canWrite} detailOutside />
      )}
      <CertificateDetailFromUrl lookup={all} />
      {adding && <ManualCertificateModal cert={null} onClose={() => setAdding(false)} />}
    </div>
  );
}
