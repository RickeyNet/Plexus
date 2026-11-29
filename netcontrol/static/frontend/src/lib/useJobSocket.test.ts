import { describe, expect, it } from 'vitest';

import { jobSocketUrl, parseSocketMessage } from './useJobSocket';

describe('jobSocketUrl', () => {
  it('follows the page scheme and host', () => {
    expect(jobSocketUrl('jobs/7', { protocol: 'https:', host: 'plexus.example.com' })).toBe(
      'wss://plexus.example.com/ws/jobs/7',
    );
    expect(jobSocketUrl('deployment/abc', { protocol: 'http:', host: '192.0.2.10:8080' })).toBe(
      'ws://192.0.2.10:8080/ws/deployment/abc',
    );
  });
});

describe('parseSocketMessage', () => {
  it('returns a JSON object', () => {
    expect(parseSocketMessage('{"type":"line","text":"ok"}')).toEqual({ type: 'line', text: 'ok' });
  });

  it('drops frames that are not a JSON object', () => {
    expect(parseSocketMessage('not json')).toBeUndefined();
    expect(parseSocketMessage('null')).toBeUndefined();
    expect(parseSocketMessage('42')).toBeUndefined();
    expect(parseSocketMessage('[1]')).toBeUndefined();
    expect(parseSocketMessage(new ArrayBuffer(2))).toBeUndefined();
  });
});

// The job log views open their socket through useJobSocket, not their own.
describe('job sockets in the source', () => {
  const sources = Object.entries(
    import.meta.glob<string>(['../pages/Jobs/JobOutputModal.tsx', '../components/JobStreamModal.tsx'], {
      query: '?raw',
      import: 'default',
      eager: true,
    }),
  );

  it('use useJobSocket', () => {
    expect(sources).toHaveLength(2);
    for (const [file, text] of sources) {
      expect(text, file).toContain('useJobSocket(');
      expect(text, file).not.toContain('new WebSocket(');
    }
  });
});
