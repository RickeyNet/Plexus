// The device page's Poll now: shown to who may change the device, hidden for
// a read-only account or a device in a read-only group. Rendered without a
// DOM; the auth status, group list and poll hook are mocked.
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { PollNowButton } from './PollNowButton';

let status: Record<string, unknown>;
let groups: { id: number; hosts: { id: number }[] }[] | undefined;
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: status }) }));
vi.mock('@/api/compliance', () => ({ useInventoryGroups: () => ({ data: groups }) }));
let poll: Record<string, unknown>;
vi.mock('@/api/monitoring', () => ({
  usePollHostNow: () => ({ isPending: false, isError: false, data: undefined, mutate: vi.fn(), ...poll }),
}));

const render = () => renderToStaticMarkup(<PollNowButton hostId={7} />);

beforeEach(() => {
  poll = {};
  status = { role: 'admin', feature_access: [], object_scope: { restricted: false, write_group_ids: [] } };
  groups = [{ id: 3, hosts: [{ id: 7 }] }];
});

describe('PollNowButton', () => {
  it('shows Poll now to an admin', () => {
    expect(render()).toContain('Poll now');
  });

  it('hides it from an account that only reads monitoring', () => {
    status = { role: 'user', feature_access: ['monitoring'], object_scope: { restricted: false, write_group_ids: [] } };
    expect(render()).toBe('');
  });

  it('shows it to an account with monitoring write access', () => {
    status = {
      role: 'user',
      feature_access: ['monitoring', 'monitoring.write'],
      object_scope: { restricted: false, write_group_ids: [] },
    };
    expect(render()).toContain('Poll now');
  });

  it('hides it for a device in a group the account may only read', () => {
    status = {
      role: 'user',
      feature_access: ['monitoring', 'monitoring.write'],
      object_scope: { restricted: true, write_group_ids: [9] },
    };
    expect(render()).toBe('');
  });

  it('shows it for a device in a group the account may change', () => {
    status = {
      role: 'user',
      feature_access: ['monitoring', 'monitoring.write'],
      object_scope: { restricted: true, write_group_ids: [3] },
    };
    expect(render()).toContain('Poll now');
  });

  it('shows the server message when no device was polled', () => {
    poll = { data: { hosts_polled: 0, message: 'Device has no monitoring address' } };
    const html = render();
    expect(html).toContain('role="status"');
    expect(html).toContain('Device has no monitoring address');
  });

  it('confirms a successful poll', () => {
    poll = { data: { hosts_polled: 1, errors: 0, message: 'Polled' } };
    const html = render();
    expect(html).toContain('role="status"');
    expect(html).toContain('Polled just now');
  });

  it('says so when a poll finished with errors', () => {
    poll = { data: { hosts_polled: 1, errors: 2, message: 'Polled' } };
    expect(render()).toContain('Polled, with 2 errors');
  });

  it('shows the request error', () => {
    poll = { isError: true, error: new Error('Server unreachable') };
    const html = render();
    expect(html).toContain('role="alert"');
    expect(html).toContain('Not polled: Server unreachable');
  });

  it('shows no message while the poll is running', () => {
    poll = { isPending: true, data: { hosts_polled: 0, message: 'Old message' } };
    expect(render()).not.toContain('Old message');
  });
});
