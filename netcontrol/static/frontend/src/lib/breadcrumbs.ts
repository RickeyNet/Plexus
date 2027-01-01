// Breadcrumb trail for the shell's top bar. Labels are "Page" or
// "Page · Tab"; a tab crumb links back to its page.

export interface Crumb {
  label: string;
  /** Link target; absent for the current location. */
  to?: string;
}

const LABELS: Record<string, string> = {
  '/dashboards': 'Dashboards',
  '/lab': 'Lab / Digital Twin',
  '/federation': 'Federation',
  '/floor-plan': 'Floor Plans',
  '/floor-plan/map': 'Floor Plans · Site map',
  '/inventory': 'Inventory',
  '/hardware': 'Hardware · Components',
  '/hardware/changes': 'Hardware · Changes',
  '/ipam': 'IPAM',
  '/organization': 'Organization · Regions',
  '/organization/sites': 'Organization · Sites',
  '/organization/tenant-groups': 'Organization · Tenant groups',
  '/organization/tenants': 'Organization · Tenants',
  '/virtualization': 'Virtualization · Virtual machines',
  '/virtualization/hosts': 'Virtualization · Hosts',
  '/virtualization/clusters': 'Virtualization · Clusters',
  '/virtualization/datastores': 'Virtualization · Datastores',
  '/virtualization/types': 'Virtualization · Cluster types',
  '/virtualization/groups': 'Virtualization · Cluster groups',
  '/circuits': 'Circuits',
  '/dcim': 'DCIM · Racks',
  '/dcim/cables': 'DCIM · Cables',
  '/dcim/patch-panels': 'DCIM · Patch panels',
  '/dcim/power': 'DCIM · Power',
  '/dcim/modules': 'DCIM · Modules',
  '/sync': 'Sync · Jobs',
  '/sync/runs': 'Sync · Run history',
  '/sync/connections': 'Sync · Connections',
  '/software': 'Software · Versions',
  '/software/upgrades': 'Software · Upgrades',
  '/software/lifecycle': 'Software · Lifecycle',
  '/compliance': 'Compliance',
  '/compliance/audit': 'Compliance · CIS Audit',
  '/configuration': 'Configuration',
  '/change-management': 'Changes · Risk Analysis',
  '/change-management/deployments': 'Changes · Deployments',
  '/change-management/state': 'Changes · State Captures',
  '/change-management/maintenance': 'Changes · Maintenance',
  '/change-management/changelog': 'Changes · Change Log',
  '/reports': 'Reports',
  '/assignments': 'Delegator · Assignments',
  '/saved-jobs': 'Delegator · Saved Jobs',
  '/job-schedules': 'Delegator · Schedules',
  '/job-workflows': 'Delegator · Workflows',
  // The page of one run (/job-workflows/runs/<id>) falls back to this.
  '/job-workflows/runs': 'Delegator · Workflows',
  '/show-commands': 'Delegator · Show Commands',
  '/diagnosis': 'Delegator · Diagnosis',
  '/fixes': 'Delegator · Fixes',
  '/tasks': 'Delegator · Tasks',
  '/instructions': 'Delegator · Instructions',
  // Legacy paths that still open the Delegator tabs (LEGACY_PATHS in Jobs.tsx).
  '/jobs': 'Delegator · Assignments',
  '/playbooks': 'Delegator · Tasks',
  '/templates': 'Delegator · Instructions',
  '/metric-compare': 'Observe · Compare metrics',
  '/top-lists': 'Observe · Top lists',
  '/monitoring': 'Monitoring',
  // A tab's sub-tabs (/monitoring/devices/wireless) fall back to the tab's label.
  '/monitoring/devices': 'Monitoring · Devices',
  '/monitoring/alerts': 'Monitoring · Alerts',
  '/monitoring/events': 'Monitoring · Events',
  '/monitoring/availability': 'Monitoring · Availability & SLA',
  '/monitoring/services': 'Monitoring · Services',
  '/monitoring/capacity': 'Monitoring · Capacity',
  '/monitoring/configure': 'Monitoring · Configure',
  '/cloud-visibility': 'Cloud Visibility',
  '/cloud-visibility/topology': 'Cloud Visibility · Topology',
  '/cloud-visibility/flow': 'Cloud Visibility · Flow Logs',
  '/cloud-visibility/traffic': 'Cloud Visibility · Traffic Metrics',
  '/cloud-visibility/policy': 'Cloud Visibility · Policy',
  '/topology': 'Topology',
  '/settings': 'Settings',
  '/help': 'Help',
  '/network-tools': 'Network Tools · MAC Tracking',
  '/network-tools/traffic': 'Network Tools · Traffic Analysis',
  '/network-tools/reachability': 'Network Tools · Reachability',
  '/network-tools/summarize': 'Network Tools · Summarize',
  '/network-tools/ap-planner': 'Network Tools · AP Planner',
};

// Pages whose tabs are sibling top-level paths rather than /page/<tab>.
const PAGE_HOME: Record<string, string> = {
  Delegator: '/assignments',
};

/**
 * Crumbs after the home link. Empty on the overview dashboard (the home link
 * is the whole trail there) and on unknown paths.
 */
export function breadcrumbTrail(pathname: string): Crumb[] {
  let label = LABELS[pathname];
  if (!label && pathname.startsWith('/devices/')) {
    return [{ label: 'Inventory', to: '/inventory' }, { label: 'Device Detail' }];
  }
  // An alert id is a number; /monitoring/alerts/vendor (the old Vendor alerts sub-tab) redirects to Alerts.
  if (!label && /^\/monitoring\/alerts\/\d+$/.test(pathname)) {
    return [
      { label: 'Monitoring', to: '/monitoring' },
      { label: 'Alerts', to: '/monitoring/alerts' },
      { label: 'Alert Detail' },
    ];
  }
  if (!label && pathname.startsWith('/help/')) {
    return [{ label: 'Help', to: '/help' }, { label: decodeURIComponent(pathname.slice('/help/'.length)).replace(/-/g, ' ') }];
  }
  if (!label && pathname.startsWith('/plugins/')) {
    return [{ label: 'Plugins' }];
  }
  if (!label && pathname.startsWith('/dashboards/')) {
    return [{ label: 'Dashboards', to: '/dashboards' }, { label: 'Dashboard' }];
  }
  // Path-addressed tabs without their own entry (/compliance/results,
  // /settings/users) fall back to their parent's label.
  if (!label) label = LABELS[pathname.slice(0, pathname.lastIndexOf('/'))];
  if (!label) return [];

  const [page, tab] = label.split(' · ');
  if (!tab) return [{ label: page }];
  const home = PAGE_HOME[page] ?? `/${pathname.split('/')[1]}`;
  return [{ label: page, to: home === pathname ? undefined : home }, { label: tab }];
}
