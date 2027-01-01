import { Suspense, useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router';

import { useAuthStatus } from '@/api/auth';
import { PageHeader } from '@/components/PageHeader';
import { PageHelp } from '@/components/PageHelp';
import { PageLoader } from '@/components/PageLoader';
import { TabBar } from '@/components/TabBar';
import { lazyNamed } from '@/lib/lazyNamed';
import { canUseFeature, resolveTab, visibleTabs } from '@/lib/tabGating';

import { tabFromRoutePath } from './helpers';
import { JobsTab } from './JobsTab';
import { FixControl, FixReviewList } from './ProposedFix';
import { SCHEDULE_PATH, scheduleIdFromPath } from './schedules';
import { workflowRunIdFromPath } from './workflows';

// Assignments, the tab the sidebar opens, ships with the page; the others
// are their own chunks, fetched when first opened.
const ApprovalsTab = lazyNamed(() => import('./ApprovalsTab'), 'ApprovalsTab');
const CommandsTab = lazyNamed(() => import('./CommandsTab'), 'CommandsTab');
const SavedJobsTab = lazyNamed(() => import('./SavedJobsTab'), 'SavedJobsTab');
const SchedulesTab = lazyNamed(() => import('./SchedulesTab'), 'SchedulesTab');
const WorkflowsTab = lazyNamed(() => import('./WorkflowsTab'), 'WorkflowsTab');
const RunbooksTab = lazyNamed(() => import('./RunbooksTab'), 'RunbooksTab');
const FixesTab = lazyNamed(() => import('./FixesTab'), 'FixesTab');
const PlaybooksTab = lazyNamed(() => import('./PlaybooksTab'), 'PlaybooksTab');
const TemplatesTab = lazyNamed(() => import('./TemplatesTab'), 'TemplatesTab');

// Device credentials and secret variables live in Settings > Authentication.
type Tab = 'assignments' | 'saved' | 'schedules' | 'workflows' | 'approvals' | 'commands' | 'diagnosis' | 'fixes' | 'tasks' | 'instructions';

// Each tab gates on the backend feature its API requires, so a user granted
// only some Delegator features never lands on a tab whose data they can't load.
const TABS: { key: Tab; label: string; path: string; feature: string }[] = [
  { key: 'assignments', label: 'Assignments', path: '/assignments', feature: 'jobs' },
  { key: 'saved', label: 'Saved Jobs', path: '/saved-jobs', feature: 'jobs' },
  { key: 'schedules', label: 'Schedules', path: SCHEDULE_PATH, feature: 'jobs' },
  { key: 'workflows', label: 'Workflows', path: '/job-workflows', feature: 'jobs' },
  // Jobs awaiting approval: only for holders of jobs.approve (and admins).
  { key: 'approvals', label: 'Approvals', path: '/approvals', feature: 'jobs.approve' },
  { key: 'commands', label: 'Show Commands', path: '/show-commands', feature: 'jobs' },
  { key: 'diagnosis', label: 'Diagnosis', path: '/diagnosis', feature: 'jobs' },
  { key: 'fixes', label: 'Fixes', path: '/fixes', feature: 'jobs' },
  { key: 'tasks', label: 'Tasks', path: '/tasks', feature: 'playbooks' },
  { key: 'instructions', label: 'Instructions', path: '/instructions', feature: 'templates' },
];

// Tab-level help. Each tab dismisses independently of the page banner
// via its own pageKey, so hiding the page intro doesn't hide tab help.
const TAB_HELP: Record<Tab, { title: string; text: string; guide?: string }> = {
  assignments: {
    title: 'Run & Track Jobs',
    text: 'Launch tasks against selected devices and watch progress live. Each row is one execution - open it to see streaming logs, per-host status, and the final outcome.',
  },
  saved: {
    title: 'Launch a Job Again in One Step',
    text: 'A saved job keeps a whole launch under a name: the task, the targets, the instructions, the inputs, the priority and the mode. Launch it again in one step, or share it with others. It holds no credential: whoever launches it uses one of their own.',
    guide: 'Running-Jobs#saved-jobs',
  },
  schedules: {
    title: 'Run a Saved Job on a Schedule',
    text: 'A schedule runs a saved job once or on a calendar, as the person who made it and with a credential of theirs. Each row shows the next run and how the last one ended; open a schedule for its past runs, also the ones that could not start.',
    guide: 'Running-Jobs#schedules',
  },
  workflows: {
    title: 'Run Saved Jobs as Steps',
    text: 'A workflow runs saved jobs one after another. A link between two steps says what follows a success, a failure or either, so a failed change can lead to a rollback. An approval step waits for a person. Build one in the drawing or with the keyboard; a problem shows at its step before you save.',
    guide: 'Running-Jobs#workflows',
  },
  approvals: {
    title: 'Approve Held Jobs',
    text: 'Approve or deny a proposed fix for one device. Approval queues the saved job once, as the requester. Plexus checks the device, inputs and maintenance window before it starts and checks recovery after the job.',
    guide: 'Running-Jobs#proposed-fixes',
  },
  commands: {
    title: 'Run Show Commands',
    text: 'Read the same show commands on many devices at once. The output is kept per device, and two runs can be compared, such as before and after a change. Only commands on the allow list of each device type are sent; nothing here can change a device.',
    guide: 'Show-Commands',
  },
  diagnosis: {
    title: 'Diagnosis Runbooks',
    text: 'A runbook is a list of read-only steps that checks a device and ends in one plain finding. Each step reads one thing, and its result says which step comes next or which finding ends the run.',
    guide: 'Diagnosis-Runbooks',
  },
  fixes: {
    title: 'Propose a Fix for One Device',
    text: 'Match a new alert or diagnosis finding to a saved job. A different person must approve the live change. History shows the decision and whether recovery was verified.',
    guide: 'Running-Jobs#proposed-fixes',
  },
  tasks: {
    title: 'Reusable Automation Tasks',
    text: 'Python and Ansible scripts that connect to devices and do work - audits, config pushes, remediations. Some tasks push a set of Instructions, which you pick when you launch them.',
  },
  instructions: {
    title: 'Configuration Command Sets',
    text: 'Blocks of CLI commands pushed into config mode by a task. Reusable across devices - keep one canonical "access port hardening" or "SNMPv3 user" snippet here and tasks pull it in at run time.',
  },
};

// Legacy → new path map. Keeps any deep links / bookmarks pointing at the
// pre-rename routes working: they resolve to the matching new tab.
const LEGACY_PATHS: Record<string, Tab> = {
  '/jobs': 'assignments',
  '/playbooks': 'tasks',
  '/templates': 'instructions',
};

const TAB_BY_PATH: ReadonlyMap<string, Tab> = new Map([
  ...Object.entries(LEGACY_PATHS),
  ...TABS.map((t): [string, Tab] => [t.path, t.key]),
]);

function tabFromPath(pathname: string): Tab {
  // The page of one schedule (/job-schedules/<id>) is part of the Schedules tab.
  if (scheduleIdFromPath(pathname) != null) return 'schedules';
  // So is the page of one workflow run (/job-workflows/runs/<id>) of the Workflows tab.
  if (workflowRunIdFromPath(pathname) != null) return 'workflows';
  return tabFromRoutePath(pathname, TAB_BY_PATH, 'assignments');
}

export function Jobs() {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const { data: auth } = useAuthStatus();
  const [requestedTab, setTab] = useState<Tab>(() => tabFromPath(pathname));

  const [prevPathname, setPrevPathname] = useState(pathname);
  if (pathname !== prevPathname) {
    setPrevPathname(pathname);
    setTab(tabFromPath(pathname));
  }

  const shownTabs = visibleTabs(TABS, auth);
  const tab = resolveTab(requestedTab, shownTabs);
  const tabPath = TABS.find((x) => x.key === tab)!.path;

  // The sidebar always links to /assignments; send users without `jobs` to
  // the first tab they can open so the URL matches what is rendered.
  useEffect(() => {
    if (auth && tab !== requestedTab) navigate(tabPath, { replace: true });
  }, [auth, tab, requestedTab, tabPath, navigate]);

  function selectTab(t: Tab) {
    const target = TABS.find((x) => x.key === t)!;
    setTab(t);
    if (pathname !== target.path) navigate(target.path);
  }

  const tabHelp = TAB_HELP[tab];

  return (
    <div className="page">
      <PageHeader title="Delegator" />

      <PageHelp
        guide="Running-Jobs"
        pageKey="delegator"
        title="Delegate Work to the Fleet"
        text="Assign automated tasks against your devices - audits, config pushes, remediations - and track them through to completion. Build the inventory of reusable tasks and instructions that operators draw from at run time; device credentials and secret variables are under Settings > Authentication."
      />

      <TabBar
        tabs={shownTabs}
        active={tab}
        onChange={selectTab}
        aria-label="Delegator sections"
      />

      <PageHelp pageKey={`delegator.${tab}`} title={tabHelp.title} text={tabHelp.text} guide={tabHelp.guide} />

      <Suspense fallback={<PageLoader />}>
        {tab === 'assignments' && <JobsTab />}
        {tab === 'saved' && <SavedJobsTab />}
        {tab === 'schedules' && <SchedulesTab />}
        {tab === 'workflows' && <WorkflowsTab />}
        {tab === 'approvals' && auth?.role === 'admin' && <FixControl />}
        {tab === 'approvals' && canUseFeature('jobs', auth) && <FixReviewList />}
        {tab === 'approvals' && <ApprovalsTab />}
        {tab === 'commands' && <CommandsTab />}
        {tab === 'diagnosis' && <RunbooksTab />}
        {tab === 'fixes' && <FixesTab />}
        {tab === 'tasks' && <PlaybooksTab />}
        {tab === 'instructions' && <TemplatesTab />}
      </Suspense>
    </div>
  );
}
