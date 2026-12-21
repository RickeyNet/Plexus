import { describe, expect, it } from 'vitest';

import { breadcrumbTrail } from './breadcrumbs';

describe('breadcrumbTrail', () => {
  it('is empty on the overview dashboard and on unknown paths', () => {
    expect(breadcrumbTrail('/')).toEqual([]);
    expect(breadcrumbTrail('/nope')).toEqual([]);
  });

  it('gives a single unlinked crumb for an untabbed page', () => {
    expect(breadcrumbTrail('/inventory')).toEqual([{ label: 'Inventory' }]);
  });

  it('names the Hardware page tabs', () => {
    expect(breadcrumbTrail('/hardware')).toEqual([{ label: 'Hardware', to: undefined }, { label: 'Components' }]);
    expect(breadcrumbTrail('/hardware/changes')).toEqual([
      { label: 'Hardware', to: '/hardware' },
      { label: 'Changes' },
    ]);
  });

  it('names every Changes tab, including Change Log', () => {
    expect(breadcrumbTrail('/change-management')[1]).toEqual({ label: 'Risk Analysis' });
    expect(breadcrumbTrail('/change-management/changelog')).toEqual([
      { label: 'Changes', to: '/change-management' },
      { label: 'Change Log' },
    ]);
  });

  it('links a tab back to its page', () => {
    expect(breadcrumbTrail('/monitoring/alerts')).toEqual([
      { label: 'Monitoring', to: '/monitoring' },
      { label: 'Alerts' },
    ]);
  });

  it('does not link the page crumb to the current location', () => {
    expect(breadcrumbTrail('/software')).toEqual([{ label: 'Software', to: undefined }, { label: 'Versions' }]);
  });

  it('links sibling-path tabs to the page home', () => {
    expect(breadcrumbTrail('/tasks')).toEqual([{ label: 'Delegator', to: '/assignments' }, { label: 'Tasks' }]);
    expect(breadcrumbTrail('/assignments')[0]).toEqual({ label: 'Delegator', to: undefined });
  });

  it('labels the legacy Delegator paths like the tabs they open', () => {
    expect(breadcrumbTrail('/jobs')).toEqual([{ label: 'Delegator', to: '/assignments' }, { label: 'Assignments' }]);
    expect(breadcrumbTrail('/playbooks')).toEqual([{ label: 'Delegator', to: '/assignments' }, { label: 'Tasks' }]);
    expect(breadcrumbTrail('/templates')).toEqual([{ label: 'Delegator', to: '/assignments' }, { label: 'Instructions' }]);
  });

  it('falls back to the parent label for tabs without an entry', () => {
    expect(breadcrumbTrail('/settings/users')).toEqual([{ label: 'Settings' }]);
    expect(breadcrumbTrail('/monitoring/configure/suppressions')).toEqual([
      { label: 'Monitoring', to: '/monitoring' },
      { label: 'Configure' },
    ]);
    expect(breadcrumbTrail('/network-tools/traffic/timeline')).toEqual([
      { label: 'Network Tools', to: '/network-tools' },
      { label: 'Traffic Analysis' },
    ]);
  });

  it('names the Monitoring tab of a sub-tab', () => {
    expect(breadcrumbTrail('/monitoring/devices/wireless')).toEqual([
      { label: 'Monitoring', to: '/monitoring' },
      { label: 'Devices' },
    ]);
    expect(breadcrumbTrail('/monitoring/events/security')).toEqual([
      { label: 'Monitoring', to: '/monitoring' },
      { label: 'Events' },
    ]);
    expect(breadcrumbTrail('/monitoring/availability/sla')).toEqual([
      { label: 'Monitoring', to: '/monitoring' },
      { label: 'Availability & SLA' },
    ]);
    expect(breadcrumbTrail('/monitoring/availability/integrations')).toEqual([
      { label: 'Monitoring', to: '/monitoring' },
      { label: 'Availability & SLA' },
    ]);
    // The old Vendor alerts sub-tab (it redirects to Alerts), not an alert's detail page.
    expect(breadcrumbTrail('/monitoring/alerts/vendor')).toEqual([
      { label: 'Monitoring', to: '/monitoring' },
      { label: 'Alerts' },
    ]);
    expect(breadcrumbTrail('/monitoring/services/probes')).toEqual([
      { label: 'Monitoring', to: '/monitoring' },
      { label: 'Services' },
    ]);
  });

  it('parents detail routes under their list page', () => {
    expect(breadcrumbTrail('/devices/42')).toEqual([
      { label: 'Inventory', to: '/inventory' },
      { label: 'Device Detail' },
    ]);
    expect(breadcrumbTrail('/dashboards/7')).toEqual([
      { label: 'Dashboards', to: '/dashboards' },
      { label: 'Dashboard' },
    ]);
    expect(breadcrumbTrail('/plugins/example/spares')).toEqual([{ label: 'Plugins' }]);
    expect(breadcrumbTrail('/monitoring/alerts/42')).toEqual([
      { label: 'Monitoring', to: '/monitoring' },
      { label: 'Alerts', to: '/monitoring/alerts' },
      { label: 'Alert Detail' },
    ]);
  });

  it('names a help guide under Help', () => {
    expect(breadcrumbTrail('/help')).toEqual([{ label: 'Help' }]);
    expect(breadcrumbTrail('/help/Path-Trace')).toEqual([{ label: 'Help', to: '/help' }, { label: 'Path Trace' }]);
  });
});
