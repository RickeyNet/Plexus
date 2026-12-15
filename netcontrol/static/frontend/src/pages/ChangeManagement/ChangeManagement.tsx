import { useAuthStatus } from '@/api/auth';
import { PageHeader } from '@/components/PageHeader';
import { PageHelp } from '@/components/PageHelp';
import { TabBar } from '@/components/TabBar';
import { CHANGE_LOG_FEATURES } from '@/lib/objectChanges';
import { visibleTabs } from '@/lib/tabGating';
import { usePathTab } from '@/lib/usePathTab';
import { Deployments } from '@/pages/Deployments/Deployments';
import { MaintenanceWindows } from '@/pages/MaintenanceWindows/MaintenanceWindows';
import { RiskAnalysis } from '@/pages/RiskAnalysis/RiskAnalysis';
import { StateCapturesTab } from '@/pages/StateCaptures/StateCapturesTab';

import { ChangeLogTab } from './ChangeLogTab';

type Tab = 'risk' | 'deployments' | 'state' | 'maintenance' | 'changelog';

// State captures and maintenance windows ride on the deployments feature key. The change log
// shows the object types of every feature the user holds (the API filters).
const TABS: { key: Tab; label: string; feature: string | string[] }[] = [
  { key: 'risk', label: 'Risk Analysis', feature: 'risk-analysis' },
  { key: 'deployments', label: 'Deployments', feature: 'deployments' },
  { key: 'state', label: 'State Captures', feature: 'deployments' },
  { key: 'maintenance', label: 'Maintenance', feature: 'deployments' },
  { key: 'changelog', label: 'Change Log', feature: CHANGE_LOG_FEATURES },
];
const TAB_KEYS = TABS.map((t) => t.key);

export function ChangeManagement() {
  const { data: auth } = useAuthStatus();
  const shownTabs = visibleTabs(TABS, auth);
  const [tab, selectTab] = usePathTab(
    '/change-management',
    TAB_KEYS,
    'risk',
    auth ? shownTabs.map((t) => t.key) : undefined,
  );

  return (
    <div>
      <PageHeader title="Change Management" />

      {/* One help banner per tab, under the tabs (Maintenance renders its own). */}
      <TabBar tabs={shownTabs} active={tab} onChange={selectTab} aria-label="Change management sections" />

      {tab === 'risk' && (
        <>
          <PageHelp
            guide="Risk-Analysis"
            pageKey="change-management.risk"
            title="Pre-Change Risk Analysis"
            text="Score a proposed change before it ships. Compare candidate configs against the running baseline, flag impactful changes, and review which devices and interfaces would be affected."
          />
          <RiskAnalysis />
        </>
      )}
      {tab === 'deployments' && (
        <>
          <PageHelp
            guide="Deployments"
            pageKey="change-management.deployments"
            title="Staged Change Deployments"
            text="Push changes to devices in phases with built-in pause points. Track per-device outcome, roll back affected hosts on failure, and keep an audit trail of every step."
          />
          <Deployments />
        </>
      )}
      {tab === 'state' && (
        <>
          <PageHelp
            guide="Deployments#state-before-and-after"
            pageKey="change-management.state"
            title="State Before and After a Change"
            text="Record the routes, routing neighbors, interface states and MAC and ARP counts of your devices, then compare two captures to see what a change took away. Deployments take their own."
          />
          <StateCapturesTab />
        </>
      )}
      {tab === 'maintenance' && <MaintenanceWindows />}
      {tab === 'changelog' && (
        <>
          <PageHelp
            guide="Change-Log"
            pageKey="change-management.changelog"
            title="Per-Object Change Log"
            text="Every create, update and delete of hosts, inventory groups, prefixes, IP addresses, VLANs, VRFs, config backups and jobs, with who made it and the field-by-field before and after values."
          />
          <ChangeLogTab />
        </>
      )}
    </div>
  );
}
