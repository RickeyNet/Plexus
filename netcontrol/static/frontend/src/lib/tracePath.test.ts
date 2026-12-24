import { describe, expect, it } from 'vitest';

import type { PathHop, PathTest, Probe } from '@/api/serviceMonitoring';

import { pathTestTrace, probeTrace, readRunUrl, readTraceUrl, runMapPath, traceLinkUser, tracePath } from './tracePath';

const query = (path: string) => new URLSearchParams(path.split('?')[1]);

describe('trace URL', () => {
  it('reads back what a link was built from', () => {
    const path = tracePath({ src: '192.0.2.5', dst: 'app.example.com', traffic: 'tcp/443' });
    expect(path).toBe('/topology?trace_src=192.0.2.5&trace_dst=app.example.com&trace_traffic=tcp%2F443');
    expect(readTraceUrl(query(path))).toEqual({ src: '192.0.2.5', dst: 'app.example.com', traffic: 'tcp/443' });
  });

  it('may name one end, and is none without an end', () => {
    expect(tracePath({ dst: '192.0.2.5' })).toBe('/topology?trace_dst=192.0.2.5');
    expect(readTraceUrl(new URLSearchParams('trace_dst=192.0.2.5'))).toEqual({ src: '', dst: '192.0.2.5', traffic: '' });
    expect(readTraceUrl(new URLSearchParams('trace_traffic=icmp&trace_src=%20'))).toBeNull();
    expect(tracePath({})).toBe('/topology');
  });

  it('has its user beside it, in the history entry', () => {
    expect(traceLinkUser({ traceUser: 'Dana Reyes' })).toBe('Dana Reyes');
    expect(traceLinkUser({ traceUser: '' })).toBe('');
    for (const state of [null, undefined, {}, { ownTrace: true }, { traceUser: 5 }, 'Dana Reyes']) {
      expect(traceLinkUser(state)).toBeNull();
    }
  });
});

describe('run URL', () => {
  it('names a run, or the newest one', () => {
    expect(readRunUrl(query(runMapPath(4, 88)))).toEqual({ testId: 4, runId: 88 });
    expect(readRunUrl(query(runMapPath(4)))).toEqual({ testId: 4, runId: null });
    expect(readRunUrl(new URLSearchParams('path_test=x&path_run=8'))).toBeNull();
  });
});

describe('trace of a path test', () => {
  const hop = (ttl: number, address: string | null, host: number | null = null): PathHop => ({
    ttl, address, host_id: host, hostname: host ? `sw-${host}` : null, rtt_ms: 1, loss_pct: 0,
  });
  const test = { target: '203.0.113.10', protocol: 'udp', port: 33434, hops: [hop(1, '198.51.100.1'), hop(2, '192.0.2.1', 7)] } as PathTest;

  it('starts where the test runs', () => {
    expect(pathTestTrace({ ...test, trace_source: '192.0.2.50' })).toEqual({
      trace: { src: '192.0.2.50', dst: '203.0.113.10', traffic: 'udp/33434' },
      from: '',
    });
  });

  it('else at the first hop in the inventory, named', () => {
    expect(pathTestTrace({ ...test, protocol: 'icmp', trace_source: '' })).toEqual({
      trace: { src: '192.0.2.1', dst: '203.0.113.10', traffic: 'icmp' },
      from: 'sw-7',
    });
  });

  it('leaves the source open when only the target or no device answered', () => {
    expect(pathTestTrace({ ...test, hops: [hop(1, null), hop(2, '203.0.113.10', 9)] }).trace.src).toBe('');
  });
});

describe('trace of a probe', () => {
  const probe = (over: Partial<Probe>) => probeTrace({ probe_type: 'http', target: '', port: null, options: {}, trace_source: '192.0.2.50', ...over });

  it('goes to what the check connects to, with its port', () => {
    expect(probe({ target: 'https://portal.example.com/health' })).toEqual({ src: '192.0.2.50', dst: 'portal.example.com', traffic: 'tcp/443' });
    expect(probe({ probe_type: 'app', target: 'http://[2001:db8::5]:8123' })).toMatchObject({ dst: '2001:db8::5', traffic: 'tcp/8123' });
    expect(probe({ target: 'http://192.0.2.9' })).toMatchObject({ dst: '192.0.2.9', traffic: 'tcp/80' });
    expect(probe({ probe_type: 'tcp', target: '192.0.2.9', port: 22 })).toMatchObject({ traffic: 'tcp/22' });
    expect(probe({ probe_type: 'icmp', target: '192.0.2.9', trace_source: undefined })).toEqual({ src: '', dst: '192.0.2.9', traffic: 'icmp' });
  });

  it('goes to the DNS server asked, and nowhere when that is the system resolver', () => {
    expect(probe({ probe_type: 'dns', target: 'www.example.com', options: { server: '192.0.2.53' } })).toMatchObject({ dst: '192.0.2.53', traffic: 'udp/53' });
    expect(probe({ probe_type: 'dns', target: 'www.example.com' })).toBeNull();
  });
});
