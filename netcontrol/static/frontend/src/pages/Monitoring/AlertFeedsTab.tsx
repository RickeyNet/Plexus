import type { UseMutationResult } from '@tanstack/react-query';

import { useAuthStatus } from '@/api/auth';
import { useRunCatoEgressCheck, useRunCatoSharedHostCheck, type CatoCheckRunResult } from '@/api/monitoring';
import { BusyButton } from '@/components/BusyButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { OutageSourcesSettings } from '@/pages/Monitoring/OutageSourcesSettings';
import { MerakiAlertsSettings } from '@/pages/Topology/MerakiAlertsSettings';
import { VendorAlertsSettings } from '@/pages/Topology/VendorAlertsSettings';

/**
 * Monitoring > Configure > Rules, Kind Vendor alert feeds
 * (/monitoring/configure?kind=feed; the old /monitoring/configure/alert-feeds redirects):
 * what feeds the vendor rows of the Alerts list. Each feed's settings with
 * its Poll Now (administrators: Meraki, the Cato events feed, AWS, Azure;
 * also under Topology > Sources and Cloud Visibility), and Run Check for the
 * two Cato checks. The alerts and findings themselves are rows of the one
 * Alerts list, under its Source filter.
 */
export function AlertFeedsTab() {
  const { data: auth } = useAuthStatus();
  const isAdmin = auth?.role === 'admin';
  return (
    <div className="stack stack-sm">
      <p className="text-muted" style={{ margin: 0, fontSize: 'var(--text-sm)' }}>
        The vendor alert feeds and Cato checks whose alerts and findings are rows of Monitoring &gt; Alerts (Source
        filter). Each feed reads its vendor on a schedule; Poll Now reads it at once.
      </p>
      {isAdmin ? (
        <>
          <MerakiAlertsSettings />
          <VendorAlertsSettings provider="cato" />
          <VendorAlertsSettings provider="aws" />
          <VendorAlertsSettings provider="azure" />
          <OutageSourcesSettings />
        </>
      ) : (
        <p className="text-muted" style={{ margin: 0 }}>Only administrators change the feed settings or poll a feed.</p>
      )}
      <section className="card card-sm" aria-label="Cato checks">
        <h3 style={{ margin: '0 0 var(--space-2)' }}>Cato checks</h3>
        <p className="text-muted" style={{ margin: '0 0 var(--space-2)', fontSize: 'var(--text-sm)' }}>
          Both run on the server after every Cato collection and cloud discovery; Run Check runs one now.
        </p>
        <div className="toolbar" style={{ margin: 0 }}>
          <CheckRun label="Cato egress vs cloud allow-lists" useRun={useRunCatoEgressCheck} />
          <CheckRun label="Cato shared hosts vs Azure" useRun={useRunCatoSharedHostCheck} />
        </div>
      </section>
    </div>
  );
}

function CheckRun({ label, useRun }: { label: string; useRun: () => UseMutationResult<CatoCheckRunResult, Error, void> }) {
  const run = useRun();
  const { alert } = useDialogs();

  function handleRun() {
    run.mutate(undefined, {
      onSuccess: (r) => {
        const text = r.ok
          ? `${label}: ${r.findings} finding(s), ${r.warnings} warning(s), ${r.alerted} new alert(s).`
          : `${label} failed: ${r.error ?? 'unknown error'}.`;
        void alert(text);
      },
      onError: (e) => {
        void alert({ message: e.message, variant: 'error' });
      },
    });
  }

  return (
    <BusyButton className="btn btn-sm btn-secondary" busy={run.isPending} busyLabel="Checking…" onClick={handleRun}>
      Run Check: {label}
    </BusyButton>
  );
}
