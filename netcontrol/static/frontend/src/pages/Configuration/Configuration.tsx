import { Suspense, useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import { PageHeader } from '@/components/PageHeader';
import { PageHelp } from '@/components/PageHelp';
import { PageLoader } from '@/components/PageLoader';
import { TabBar } from '@/components/TabBar';
import { lazyNamed } from '@/lib/lazyNamed';
import { visibleTabs } from '@/lib/tabGating';
import { usePathTab } from '@/lib/usePathTab';

import { DriftTab } from './DriftTab';
import { ConfigJobStreamModal } from './ConfigJobStreamModal';

// Config Drift, the first tab, ships with the page; the others are their own
// chunks, fetched when first opened.
const IntendedTab = lazyNamed(() => import('./IntendedTab'), 'IntendedTab');
const BackupsTab = lazyNamed(() => import('./BackupsTab'), 'BackupsTab');

type Tab = 'drift' | 'intended' | 'backups';

// Each tab is gated on the feature its API needs: drift and intended
// configuration on `config-drift`, backups and config search (served by the
// config-backups router) on `config-backups`. The sidebar entry shows for
// either feature.
const TABS: { key: Tab; label: string; feature: string }[] = [
  { key: 'drift', label: 'Config Drift', feature: 'config-drift' },
  { key: 'intended', label: 'Intended', feature: 'config-drift' },
  { key: 'backups', label: 'Backups', feature: 'config-backups' },
];
const TAB_KEYS = TABS.map((t) => t.key);
// Backups resolves /configuration/backups/<sub> with its own usePathTab.
const NESTED: readonly Tab[] = ['backups'];

const TAB_HELP: Record<Tab, { title: string; text: string }> = {
  drift: {
    title: 'Detect & Revert Configuration Drift',
    text: 'Capture a known-good baseline per device, then watch for unexpected changes against it. Diff drift events, revert to baseline, or accept the new config as the new baseline.',
  },
  intended: {
    title: 'Intended Configuration',
    text: 'Jinja2 templates and config contexts render what each device’s configuration should be. Each intended configuration is compared with the device’s newest backup: lines the device lacks make it non-compliant. Nothing here changes a device.',
  },
  backups: {
    title: 'Config Backups',
    text: 'Devices lists each device’s newest config: search them all (which switches use a deprecated SNMP community, which still allow Telnet), then open a config with the matching lines highlighted. History holds every captured config, to diff or restore. Policies set which devices are backed up, how often, and for how long.',
  },
};

export function Configuration() {
  const { data: auth } = useAuthStatus();
  const shownTabs = visibleTabs(TABS, auth);
  const [shownTab, selectTab] = usePathTab(
    '/configuration',
    TAB_KEYS,
    'drift',
    auth ? shownTabs.map((t) => t.key) : undefined,
    NESTED,
  );
  const [captureJob, setCaptureJob] = useState<string | null>(null);
  const [revertJob, setRevertJob] = useState<string | null>(null);

  const tabHelp = TAB_HELP[shownTab];

  return (
    <div>
      <PageHeader title="Configuration" />

      <PageHelp
        guide="Config-Backups-and-Drift"
        pageKey="configuration"
        title="Configuration Management"
        text="Manage device configurations in one place. Detect drift against baselines, schedule automatic backups, browse backup history, and restore previous configurations."
      />

      {shownTabs.length > 1 && (
        <TabBar tabs={shownTabs} active={shownTab} onChange={selectTab} aria-label="Configuration sections" />
      )}

      <PageHelp pageKey={`configuration.${shownTab}`} title={tabHelp.title} text={tabHelp.text} />

      <div className="stack">
        <Suspense fallback={<PageLoader />}>
          {shownTab === 'drift' && (
            <DriftTab
              onCaptureStarted={(jobId) => setCaptureJob(jobId)}
              onRevertStarted={(jobId) => setRevertJob(jobId)}
            />
          )}
          {shownTab === 'intended' && <IntendedTab />}
          {shownTab === 'backups' && <BackupsTab />}
        </Suspense>
      </div>

      <ConfigJobStreamModal
        isOpen={captureJob != null}
        onClose={() => setCaptureJob(null)}
        jobId={captureJob}
        wsPath="config-capture"
        title="Capture Running Config"
      />
      <ConfigJobStreamModal
        isOpen={revertJob != null}
        onClose={() => setRevertJob(null)}
        jobId={revertJob}
        wsPath="config-revert"
        title="Revert Device to Baseline"
      />
    </div>
  );
}
