import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { Job, JobQueueData } from '@/api/jobs';
import type { JobSocketHandlers } from '@/lib/useJobSocket';
import { statusLabel } from '@/lib/severity';

import {
  classifyJobFrame,
  jobStreamLabel,
  jobWaitingMessage,
  jobWindowStatus,
} from './helpers';
import { JobOutputModal } from './JobOutputModal';

type Frame = 'open' | 'close' | Record<string, unknown>;

const state = vi.hoisted(() => ({
  job: undefined as unknown,
  queue: undefined as unknown,
  /** Frames the fake socket delivers, in order, the first time it is opened. */
  frames: [] as unknown[],
  close: (() => {}) as () => void,
  auth: undefined as unknown,
  savedJobs: [] as unknown[],
}));

const query = (data: unknown) => ({
  isError: false,
  isPending: false,
  isFetching: false,
  data,
  error: null,
  refetch: () => {},
});
const mutation = { isPending: false, mutate: () => {} };

vi.mock('@/api/jobs', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/jobs')>()),
  useJob: () => query(state.job),
  useJobEvents: () => query([]),
  useJobQueue: () => query(state.queue),
  useCancelJob: () => mutation,
  useRetryJob: () => mutation,
  useRerunJobLive: () => mutation,
}));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: state.auth }) }));
vi.mock('@/api/savedJobs', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/savedJobs')>()),
  useSavedJobs: () => query(state.savedJobs),
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ confirm: async () => true, alert: async () => {} }),
}));
// The real Modal portals into document.body, which the node test environment
// has none of; render its title, body and footer in place instead.
vi.mock('@/components/Modal', () => ({
  Modal: ({ isOpen, title, children, footer }: { isOpen: boolean; title?: string; children: ReactNode; footer?: ReactNode }) =>
    isOpen ? (
      <div role="dialog">
        <h3>{title}</h3>
        {children}
        <div className="modal-footer">{footer}</div>
      </div>
    ) : null,
}));
// A fake socket: it delivers the queued frames during the render that opens
// it, so their state updates are applied before the markup is produced.
vi.mock('@/lib/useJobSocket', () => ({
  useJobSocket: (path: string | null, handlers: JobSocketHandlers) => {
    if (!path) return;
    for (const f of state.frames.splice(0) as Frame[]) {
      if (f === 'open') handlers.onOpen?.();
      else if (f === 'close') handlers.onClose?.();
      else handlers.onMessage(f, state.close);
    }
  },
}));

const QUEUED: Job = {
  id: 52,
  playbook_name: 'vlan-push',
  group_name: 'branch-switches',
  status: 'queued',
  dry_run: true,
  queued_at: '2026-11-14 08:00:00',
};

const LOG = { level: 'info', message: 'Connected to edge-1', host: '192.0.2.10', timestamp: '2026-11-14 08:01:00' };

function render(qc = new QueryClient()): string {
  return renderToStaticMarkup(
    <QueryClientProvider client={qc}>
      <JobOutputModal jobId={52} onClose={() => {}} />
    </QueryClientProvider>,
  );
}

const outputLines = (html: string) => html.match(/class="job-output-line [^"]*"/g) ?? [];

describe('JobOutputModal stream', () => {
  beforeEach(() => {
    state.job = QUEUED;
    state.queue = { running: 1, queued: 1, max_concurrent: 4, jobs: [] } satisfies JobQueueData;
    state.frames = [];
    state.close = vi.fn();
  });

  it('says a queued job is waiting to start, not streaming', () => {
    state.frames = ['open', { type: 'job_status', job_id: 52, status: 'queued' }];
    const html = render();
    expect(html).toContain(`>${statusLabel('queued')}<`);
    expect(html).toContain('Waiting to start');
    expect(html).not.toContain('Streaming');
  });

  it('flips to running and streaming on a job_status frame', () => {
    state.frames = ['open', { type: 'job_status', job_id: 52, status: 'running' }];
    const html = render();
    expect(html).toContain(`>${statusLabel('running')}<`);
    expect(html).not.toContain(`>${statusLabel('queued')}<`);
    expect(html).toContain('Streaming');
    expect(html).not.toContain('Waiting to start');
    expect(html).toContain('Running. No output from the devices yet.');
  });

  it('refreshes the job list, the queue and this job on a status frame', () => {
    const qc = new QueryClient();
    const invalidate = vi.spyOn(qc, 'invalidateQueries');
    state.frames = ['open', { type: 'job_status', job_id: 52, status: 'running' }];
    render(qc);
    expect(invalidate.mock.calls.map(([f]) => f?.queryKey)).toEqual([['jobs'], ['job-queue'], ['job', 52]]);
  });

  it('prints a log frame and nothing for ping or unknown typed frames', () => {
    state.frames = ['open', LOG, { type: 'ping' }, { type: 'progress', percent: 40 }, 'close'];
    const html = render();
    expect(outputLines(html)).toHaveLength(1);
    expect(html).toContain('192.0.2.10: Connected to edge-1');
    expect(html).not.toContain('[] ');
  });

  it('still shows the [Job Complete] line and closes the socket', () => {
    const qc = new QueryClient();
    const invalidate = vi.spyOn(qc, 'invalidateQueries');
    state.frames = ['open', LOG, { type: 'job_complete', job_id: 52, status: 'success' }];
    const html = render(qc);
    expect(html).toContain('Connected to edge-1');
    expect(html).toContain('[Job Complete] Status: success');
    expect(html).toContain(`>${statusLabel('success')}<`);
    expect(state.close).toHaveBeenCalledOnce();
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['job', 52] });
  });
});

describe('JobOutputModal saved jobs', () => {
  const RUNNING: Job = { ...QUEUED, status: 'running', launched_by: 'operator-a' };
  const writer = (username: string) => ({ role: 'user', username, feature_access: ['jobs', 'jobs.write'] });

  beforeEach(() => {
    state.job = RUNNING;
    state.queue = undefined;
    state.frames = [];
    state.auth = writer('operator-a');
    state.savedJobs = [];
  });

  it('offers Save Job on a running and on a finished job to the user who launched it', () => {
    expect(render()).toContain('>Save Job<');
    state.job = { ...RUNNING, status: 'success' };
    expect(render()).toContain('>Save Job<');
  });

  it('offers a fresh site review with only unreleased devices selected', () => {
    const states = ['success', 'not_started', 'unknown', 'failed'];
    state.job = {
      ...RUNNING, status: 'failed', playbook_id: 1, credential_id: 2, template_id: 3,
      attempts: states.map((outcome, id) => ({ host_id: id, state: outcome })),
      remote_plan: JSON.stringify({
        task: 'Template Configurator', template: 'Branch', credential: 'Branch login',
        targets: states.map((_, id) => ({ id, site: 'North', hostname: `edge-${id}`, ip_address: `192.0.2.${id + 1}`, port: 22 })),
      }),
    };
    const html = render();
    expect(html).toContain('>Retry<');
    expect(html).toContain('>Run Live<');
    expect(html).toContain('Outcome unknown');
    expect(html.match(/<input[^>]*checked[^>]*>/g)).toHaveLength(1);
    expect(html).toMatch(/<input[^>]*checked[^>]*>[^<]*edge-1/);
  });

  it('offers it to an admin, and not to another user or a read-only user', () => {
    state.auth = { role: 'admin', username: 'root-admin' };
    expect(render()).toContain('>Save Job<');
    state.auth = writer('operator-b');
    expect(render()).not.toContain('>Save Job<');
    state.auth = { role: 'user', username: 'operator-a', feature_access: ['jobs'] };
    expect(render()).not.toContain('>Save Job<');
  });

  it('names the saved job a job came from only when this user may see it', () => {
    state.job = { ...RUNNING, saved_job_id: 7 };
    expect(render()).not.toContain('From saved job');
    state.savedJobs = [{ id: 7, name: 'Branch VLAN push' }];
    expect(render()).toContain('From saved job: Branch VLAN push');
  });
});

describe('JobOutputModal empty state', () => {
  beforeEach(() => {
    state.job = QUEUED;
    state.frames = [];
  });

  it('names the full job slots when every slot is in use', () => {
    state.queue = { running: 4, queued: 3, max_concurrent: 4, jobs: [] } satisfies JobQueueData;
    expect(render()).toContain('Queued. All 4 job slots are in use; this job starts when one finishes.');
  });

  it('says output appears when the job starts while a slot is free', () => {
    state.queue = { running: 2, queued: 1, max_concurrent: 4, jobs: [] } satisfies JobQueueData;
    const html = render();
    expect(html).toContain('Queued. Output appears here when the job starts.');
    expect(html).not.toContain('job slots');
  });

  it('mentions the jobs it depends on', () => {
    state.queue = { running: 0, queued: 1, max_concurrent: 4, jobs: [] } satisfies JobQueueData;
    state.job = { ...QUEUED, depends_on: '[50, 51]' };
    expect(render()).toContain('Queued. Output appears here when the job starts. It runs after jobs #50 and #51 finish.');
  });
});

describe('job stream helpers', () => {
  it('classifies frames: only untyped frames are lines', () => {
    expect(classifyJobFrame(LOG)).toEqual({ kind: 'line', line: LOG });
    expect(classifyJobFrame({ message: 'x' })).toEqual({
      kind: 'line',
      line: { level: 'info', message: 'x', host: undefined, timestamp: undefined },
    });
    expect(classifyJobFrame({ type: 'ping' })).toEqual({ kind: 'ignore' });
    expect(classifyJobFrame({ type: 'something_new', message: 'x' })).toEqual({ kind: 'ignore' });
    expect(classifyJobFrame({ type: 'job_status' })).toEqual({ kind: 'ignore' });
    expect(classifyJobFrame({ type: 'job_status', status: 'running' })).toEqual({ kind: 'status', status: 'running' });
    expect(classifyJobFrame({ type: 'job_complete', status: 'failed' })).toEqual({ kind: 'complete', status: 'failed' });
    expect(classifyJobFrame({ type: 'job_complete' })).toEqual({ kind: 'complete', status: 'completed' });
  });

  it('never moves the window status backwards', () => {
    expect(jobWindowStatus(null, null, 'queued')).toBe('queued');
    expect(jobWindowStatus(null, 'running', 'queued')).toBe('running');
    expect(jobWindowStatus(null, 'queued', 'running')).toBe('running');
    expect(jobWindowStatus(null, 'running', 'success')).toBe('success');
    expect(jobWindowStatus('failed', 'running', 'running')).toBe('failed');
    expect(jobWindowStatus(null, 'running', undefined)).toBe('running');
    expect(jobWindowStatus(null, null, undefined)).toBe('');
  });

  it('labels the open stream by status', () => {
    expect(jobStreamLabel('running')).toEqual({ text: 'Streaming', muted: false });
    expect(jobStreamLabel('queued')).toEqual({ text: 'Waiting to start', muted: true });
    expect(jobStreamLabel('pending_approval')).toEqual({ text: 'Waiting for approval', muted: true });
  });

  it('words the empty output by status', () => {
    expect(jobWaitingMessage('pending_approval')).toBe('Waiting for approval.');
    expect(jobWaitingMessage('success')).toBe('No output yet…');
    expect(jobWaitingMessage('queued', { running: 1, max_concurrent: 1 })).toBe(
      'Queued. The one job slot is in use; this job starts when it finishes.',
    );
    expect(jobWaitingMessage('queued', undefined, [7])).toBe(
      'Queued. Output appears here when the job starts. It runs after job #7 finishes.',
    );
    expect(jobWaitingMessage('queued', undefined, [7, 8, 9])).toContain('jobs #7, #8 and #9 finish.');
  });
});
