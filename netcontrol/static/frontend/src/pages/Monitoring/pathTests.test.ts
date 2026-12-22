import { describe, expect, it } from 'vitest';

import type { PathHop, PathTest, PathTestRun } from '@/api/serviceMonitoring';

import {
  baselineRun,
  changedHopTtls,
  emptyPathTestForm,
  hopAddressText,
  hopText,
  lastAnsweringHop,
  pathTestReasonLine,
  pathTestFormBody,
  pathTestFormFrom,
  validatePathTestForm,
  type PathTestForm,
} from './pathTests';

const hop = (ttl: number, address: string | null): PathHop =>
  ({ ttl, address, host_id: null, hostname: null, rtt_ms: address ? ttl * 1.5 : null, loss_pct: address ? 0 : 100 });

const run = (id: number, hash: string, hops: PathHop[], changed = false): PathTestRun =>
  ({ id, started_at: `2026-11-30T0${id}:00:00Z`, status: 'reached', hop_count: hops.length, rtt_ms: 10, changed, path_hash: hash, hops });

const form = (over: Partial<PathTestForm>): PathTestForm => ({ ...emptyPathTestForm(), name: 'To edge', target: '198.51.100.10', ...over });

describe('path test form', () => {
  it('starts with the contract defaults and sends no port for ICMP', () => {
    expect(pathTestFormBody(form({}))).toEqual({
      name: 'To edge',
      target: '198.51.100.10',
      host_id: null,
      protocol: 'icmp',
      port: null,
      max_hops: 30,
      interval_seconds: 900,
      enabled: true,
      alert_on_change: true,
      latency_warn_ms: null,
      failures_to_alert: 2,
      poller_id: null,
    });
    expect(pathTestFormBody(form({ poller_id: 3 })).poller_id).toBe(3);
  });

  it('sends the UDP port, 33434 by default', () => {
    expect(pathTestFormBody(form({ protocol: 'udp' })).port).toBe(33434);
    expect(pathTestFormBody(form({ protocol: 'udp', port: '33500', latency_warn_ms: '80' }))).toMatchObject({ port: 33500, latency_warn_ms: 80 });
  });

  it('reads a test back into the form', () => {
    const t = { name: 'To edge', target: 'edge.example.com', host_id: 7, protocol: 'icmp', port: null, max_hops: 20, interval_seconds: 600,
      enabled: false, alert_on_change: false, latency_warn_ms: null, failures_to_alert: 3 } as unknown as PathTest;
    const f = pathTestFormFrom(t);
    expect(f).toMatchObject({ port: '33434', max_hops: '20', interval_seconds: '600', enabled: false, latency_warn_ms: '', failures_to_alert: '3' });
    expect(pathTestFormBody(f)).toMatchObject({ host_id: 7, protocol: 'icmp', port: null });
  });

  it('checks the limits of the contract', () => {
    expect(validatePathTestForm(form({}))).toEqual({});
    const e = validatePathTestForm(form({
      name: '', target: 'not valid', protocol: 'udp', port: '0', max_hops: '65', interval_seconds: '299', failures_to_alert: '11', latency_warn_ms: '0',
    }));
    expect(Object.keys(e).sort()).toEqual(['failures_to_alert', 'interval_seconds', 'latency_warn_ms', 'max_hops', 'name', 'port', 'target']);
    expect(validatePathTestForm(form({ port: '0' }))).toEqual({});
  });
});

describe('hops', () => {
  it('shows an unanswered hop as *', () => {
    expect(hopAddressText(hop(3, null))).toBe('*');
    expect(hopAddressText(hop(1, '192.0.2.1'))).toBe('192.0.2.1');
  });

  it('compares a changed run with the nearest older run on another path', () => {
    const oldPath = [hop(1, '192.0.2.1'), hop(2, '192.0.2.2'), hop(3, '198.51.100.10')];
    const newPath = [hop(1, '192.0.2.1'), hop(2, '192.0.2.9'), hop(3, null), hop(4, '198.51.100.10')];
    // Newest first: the confirming run, the first run on the new path, then the old path.
    const runs = [run(4, 'new', newPath, true), run(3, 'new', newPath), run(2, 'old', oldPath), run(1, 'old', oldPath)];
    const base = baselineRun(runs, 0);
    expect(base?.id).toBe(2);
    // TTL 3 did not answer in the new run: a lost answer is not a change.
    expect([...changedHopTtls(runs[0].hops, base!.hops)].sort()).toEqual([2, 4]);
  });

  it('has no baseline when the listed runs hold no other path', () => {
    const p = [hop(1, '192.0.2.1')];
    expect(baselineRun([run(2, 'a', p, true), run(1, 'a', p)], 0)).toBeNull();
    expect(baselineRun([], 0)).toBeNull();
  });

  it('marks nothing when the paths are the same', () => {
    const p = [hop(1, '192.0.2.1'), hop(2, null)];
    expect(changedHopTtls(p, p).size).toBe(0);
  });
});

describe('pathTestReasonLine', () => {
  const now = Date.parse('2026-11-30T12:00:00Z');
  const test = (over: Partial<PathTest>): PathTest => ({
    id: 1, name: 'To edge', target: '198.51.100.10', host_id: null, hostname: null, protocol: 'icmp', port: null,
    max_hops: 30, interval_seconds: 900, enabled: true, alert_on_change: true, latency_warn_ms: null,
    failures_to_alert: 2, status: 'reached', status_since: '2026-11-30T11:00:00Z', last_run_at: null, last_rtt_ms: 12,
    last_hop_count: 3, last_error: '', last_changed_at: null, hops: [], created_by: 'admin',
    created_at: '2026-11-30T07:00:00Z', updated_at: '2026-11-30T07:00:00Z', ...over,
  });

  it('names the farthest hop that answered when the target is not reached', () => {
    const hops = [hop(1, '192.0.2.1'), { ...hop(2, '192.0.2.9'), host_id: 4, hostname: 'core-sw-1' }, hop(3, null)];
    expect(lastAnsweringHop(hops)?.ttl).toBe(2);
    expect(lastAnsweringHop([hop(1, null)])).toBeNull();
    expect(hopText(hops[1])).toBe('hop 2 (192.0.2.9, core-sw-1)');
    expect(pathTestReasonLine(test({ status: 'unreached', hops }), now)).toBe(
      'Not reached since 1h ago: 198.51.100.10 did not answer; the last answer came from hop 2 (192.0.2.9, core-sw-1) of 3 tried',
    );
    expect(pathTestReasonLine(test({ status: 'unreached', status_since: null, hops: [hop(1, null)] }), now)).toBe(
      'Not reached: 198.51.100.10 did not answer; no hop answered',
    );
  });

  it('gives the error of a failed run, a high round trip, and nothing when reached', () => {
    expect(pathTestReasonLine(test({ status: 'error', status_since: null, last_error: 'no traceroute' }), now)).toBe('Error: no traceroute');
    expect(pathTestReasonLine(test({ last_rtt_ms: 250, latency_warn_ms: 100 }), now)).toBe('Round trip 250.0 ms above the 100.0 ms warning');
    expect(pathTestReasonLine(test({}), now)).toBe('');
  });
});
