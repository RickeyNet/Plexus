import { useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import { useCertificates, useCheckHostCertificates } from '@/api/certificates';
import { BusyButton } from '@/components/BusyButton';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { canWriteFeature } from '@/lib/tabGating';

import { CertificateTable } from './CertificateTable';
import { checkResultText } from './certificates';

// The certificates of the device page (under Hardware): the host's certificates and Check now.
export function DeviceCertificates({ hostId }: { hostId: number }) {
  const canWrite = canWriteFeature('monitoring', useAuthStatus().data);
  const query = useCertificates(hostId);
  const check = useCheckHostCertificates();
  const [result, setResult] = useState('');

  function handleCheck() {
    setResult('');
    check.mutate(hostId, {
      onSuccess: (r) => setResult(checkResultText(r)),
      onError: (e) => setResult(`Check failed: ${(e as Error).message}`),
    });
  }

  const certs = query.data?.certificates ?? [];
  return (
    <div className="stack stack-sm">
      {canWrite && (
        <div className="toolbar" style={{ flexWrap: 'wrap' }}>
          <BusyButton className="btn btn-sm btn-secondary" busy={check.isPending} busyLabel="Checking…" onClick={handleCheck}>
            Check now
          </BusyButton>
          {result && <span role="status" className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>{result}</span>}
        </div>
      )}
      {query.isError && !query.data ? (
        <QueryError what="certificates" query={query} />
      ) : query.isPending ? (
        <LoadingState />
      ) : certs.length === 0 ? (
        <EmptyState
          message="No certificate read from this device"
          description="Its management ports are checked on a schedule; a port that is closed or does not speak TLS has none."
        />
      ) : (
        <CertificateTable certificates={certs} canWrite={canWrite} hideHost />
      )}
    </div>
  );
}
