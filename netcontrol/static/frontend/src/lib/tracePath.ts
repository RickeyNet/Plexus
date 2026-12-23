// The URLs of a path trace and of a path test run on the Topology map:
//   /topology?trace_src=<address>&trace_dst=<address, network or name>&trace_traffic=tcp/443
//   /topology?path_test=<id>&path_run=<run id>   (the newest run without path_run)
// and of a saved path, opened over the map:
//   /topology?saved_path=<id>
// Either end of a trace may be left out: the map then asks for it. Every link
// to them is built here; the Topology page reads them.

import type { PathHop, PathTest, Probe } from '@/api/serviceMonitoring';

import { PATH_TEST_PARAM, parseDetailId } from './serviceMonitoringPaths';

const TOPOLOGY_PATH = '/topology';

const TRACE_PARAMS = { src: 'trace_src', dst: 'trace_dst', traffic: 'trace_traffic' } as const;
/** `?path_run=<id>`: the run drawn of the path test `?path_test=` names. */
export const PATH_RUN_PARAM = 'path_run';
/** `?saved_path=<id>`: the saved path open over the map. */
export const SAVED_PATH_PARAM = 'saved_path';

// The longest address, name or traffic read from a URL (the trace API's own limit).
const MAX_TEXT = 253;

/** A trace as its URL says it; an empty end is asked for on the map. */
export interface TraceUrl {
  src: string;
  dst: string;
  /** As typed in the Traffic box (`tcp/443`), empty for any. */
  traffic: string;
}

/** The trace the query names, or null when it names neither end. */
export function readTraceUrl(params: URLSearchParams): TraceUrl | null {
  const read = (name: string) => (params.get(name) ?? '').trim().slice(0, MAX_TEXT);
  const url = { src: read(TRACE_PARAMS.src), dst: read(TRACE_PARAMS.dst), traffic: read(TRACE_PARAMS.traffic) };
  return url.src || url.dst ? url : null;
}

/** Write `trace` into `params`; null takes it out. */
export function writeTraceUrl(params: URLSearchParams, trace: TraceUrl | null): void {
  for (const key of ['src', 'dst', 'traffic'] as const) {
    const value = trace?.[key];
    if (value) params.set(TRACE_PARAMS[key], value);
    else params.delete(TRACE_PARAMS[key]);
  }
}

/** The Topology map with the trace open, hop by hop. */
export function tracePath(trace: Partial<TraceUrl>): string {
  const params = new URLSearchParams();
  writeTraceUrl(params, { src: '', dst: '', traffic: '', ...trace });
  const query = params.toString();
  return query ? `${TOPOLOGY_PATH}?${query}` : TOPOLOGY_PATH;
}

/** What a link to a trace says beside its URL, in the history entry: a URL never names the user. */
export interface TraceLinkState {
  /** The user the trace is run as, empty for none. */
  traceUser: string;
}

/** The user of the link that led here (`TraceLinkState`), or null when it does not say. */
export function traceLinkUser(state: unknown): string | null {
  const user = (state as Partial<TraceLinkState> | null | undefined)?.traceUser;
  return typeof user === 'string' ? user : null;
}

/** The detail of one saved path (the map when the id is not a valid one). */
export function savedPathPath(id: number | string | null | undefined): string {
  const parsed = parseDetailId(id == null ? null : String(id));
  return parsed === null ? TOPOLOGY_PATH : `${TOPOLOGY_PATH}?${SAVED_PATH_PARAM}=${parsed}`;
}

/** The Topology map with the hops of a path test run drawn on it (the newest run without `runId`). */
export function runMapPath(testId: number, runId?: number | null): string {
  const params = new URLSearchParams({ [PATH_TEST_PARAM]: String(testId) });
  if (runId != null) params.set(PATH_RUN_PARAM, String(runId));
  return `${TOPOLOGY_PATH}?${params.toString()}`;
}

/** The path test run the query asks to draw, or null. */
export function readRunUrl(params: URLSearchParams): { testId: number; runId: number | null } | null {
  const testId = parseDetailId(params.get(PATH_TEST_PARAM));
  return testId === null ? null : { testId, runId: parseDetailId(params.get(PATH_RUN_PARAM)) };
}

/**
 * The trace of the way a path test takes: from where it runs, else from its
 * first hop that is an inventory device (the gateway next to it), to its
 * target. `from` names that device when it stands in for the source.
 */
export function pathTestTrace(test: PathTest, hops: readonly PathHop[] = test.hops ?? []): { trace: TraceUrl; from: string } {
  const traffic = test.protocol === 'udp' ? `udp/${test.port ?? 33434}` : 'icmp';
  const trace = { src: test.trace_source ?? '', dst: test.target, traffic };
  if (trace.src) return { trace, from: '' };
  const first = hops.find((h) => h.address && h.host_id != null && h.address !== test.target);
  return { trace: { ...trace, src: first?.address ?? '' }, from: first?.hostname ?? first?.address ?? '' };
}

/** Host and port of a URL as a probe's target has it, or null when it is not one. */
function urlEnd(target: string): { host: string; port: string } | null {
  try {
    const url = new URL(target);
    const host = url.hostname.replace(/^\[|\]$/g, '');
    return host ? { host, port: url.port || (url.protocol === 'https:' ? '443' : '80') } : null;
  } catch {
    return null;
  }
}

/**
 * The trace of the way a probe's check takes, or null when the check names no
 * address to trace to (a DNS check that asks the system resolver).
 */
export function probeTrace(probe: Pick<Probe, 'probe_type' | 'target' | 'port' | 'options' | 'trace_source'>): TraceUrl | null {
  const src = probe.trace_source ?? '';
  switch (probe.probe_type) {
    case 'icmp':
      return { src, dst: probe.target, traffic: 'icmp' };
    case 'tcp':
      return { src, dst: probe.target, traffic: probe.port != null ? `tcp/${probe.port}` : 'tcp' };
    case 'dns': {
      const server = probe.options?.server?.trim();
      return server ? { src, dst: server, traffic: 'udp/53' } : null;
    }
    default: {
      const end = urlEnd(probe.target);
      return end && { src, dst: end.host, traffic: `tcp/${end.port}` };
    }
  }
}
