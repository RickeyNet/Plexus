import { useEffect, useRef, useState } from 'react';

import { discoverTopologyStream, type DiscoveryStreamEvent } from '@/api/topology';
import { Modal } from '@/components/Modal';

interface Props {
  isOpen: boolean;
  groupId: number | string | null;
  onClose: () => void;
  onComplete: () => void;
}

interface FeedEntry {
  text: string;
  color?: string;
}

export function DiscoveryProgressModal({ isOpen, groupId, onClose, onComplete }: Props) {
  const [title, setTitle] = useState('Initializing discovery...');
  const [subtitle, setSubtitle] = useState('Preparing to scan hosts via SNMP');
  const [step, setStep] = useState('Waiting for stream...');
  const [scanned, setScanned] = useState(0);
  const [total, setTotal] = useState<number | null>(null);
  const [links, setLinks] = useState(0);
  const [elapsed, setElapsed] = useState(0);
  const [feed, setFeed] = useState<FeedEntry[]>([]);
  const [running, setRunning] = useState(false);
  const [failed, setFailed] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const startedRef = useRef(false);
  // The latest callback, read when the stream ends: a caller passing a new
  // function each render must not restart (and so abort) the running stream.
  const onCompleteRef = useRef(onComplete);
  useEffect(() => {
    onCompleteRef.current = onComplete;
  }, [onComplete]);

  function append(entry: FeedEntry) {
    setFeed((f) => [...f, entry]);
  }

  useEffect(() => {
    if (!isOpen) {
      startedRef.current = false;
      return;
    }
    if (startedRef.current) return;
    startedRef.current = true;

    setTitle('Initializing discovery...');
    setSubtitle('Preparing to scan hosts via SNMP');
    setStep('Waiting for stream...');
    setScanned(0); setTotal(null); setLinks(0); setElapsed(0); setFeed([]);
    setRunning(true);
    setFailed(false);

    const controller = new AbortController();
    abortRef.current = controller;
    const startTime = Date.now();
    const elapsedTimer = setInterval(() => {
      setElapsed(Math.floor((Date.now() - startTime) / 1000));
    }, 1000);

    let runningLinks = 0;
    let finalResult: DiscoveryStreamEvent | null = null;
    let streamError = false;

    discoverTopologyStream(groupId, (event) => {
      if (event.type === 'start') {
        setTotal(event.total_hosts ?? null);
        setTitle(`Discovering neighbors across ${event.total_groups ?? 0} group(s)...`);
        setSubtitle(`${event.total_hosts ?? 0} host(s) to scan`);
        append({ text: `Starting discovery: ${event.total_hosts} hosts in ${event.total_groups} group(s)`, color: 'var(--text-muted)' });
      } else if (event.type === 'group_start') {
        setStep(`Scanning group: ${event.group}`);
        append({ text: `▶ Group "${event.group}" - ${event.host_count} host(s)`, color: 'var(--primary-light)' });
      } else if (event.type === 'host_walked') {
        setScanned(event.scanned ?? 0);
        runningLinks += event.neighbors ?? 0;
        setLinks(runningLinks);
        setStep(`Walked ${event.hostname}`);
        if (event.ok) {
          const color = (event.neighbors ?? 0) > 0 ? 'var(--success)' : 'var(--text-muted)';
          const icon = (event.neighbors ?? 0) > 0 ? '✓' : '–';
          append({ text: `  ${icon} ${event.hostname} (${event.ip}) - ${event.neighbors} neighbor(s)`, color });
        } else {
          append({ text: `  ✗ ${event.hostname} (${event.ip}) - failed`, color: 'var(--danger)' });
        }
      } else if (event.type === 'db_write_start') {
        setStep(`Saving results for ${event.group}...`);
        append({ text: `  Saving topology data for "${event.group}"...`, color: 'var(--text-muted)' });
      } else if (event.type === 'group_done') {
        append({ text: `✔ Group "${event.group}" complete - ${event.links} link(s)`, color: 'var(--success)' });
      } else if (event.type === 'resolving') {
        setStep('Resolving neighbor identities...');
        append({ text: 'Resolving neighbor host IDs against inventory...', color: 'var(--text-muted)' });
      } else if (event.type === 'done') {
        finalResult = event;
      } else if (event.type === 'error') {
        streamError = true;
        append({ text: `Error: ${event.message}`, color: 'var(--danger)' });
      }
    }, controller.signal)
      .then(() => {
        if (finalResult) {
          setTitle('Discovery Complete');
          setStep(`${finalResult.links_discovered} links from ${finalResult.hosts_scanned} hosts`);
          append({ text: `── Done: ${finalResult.links_discovered} links, ${finalResult.hosts_scanned} hosts scanned, ${finalResult.errors} error(s)`, color: 'var(--primary-light)' });
        } else if (streamError) {
          setFailed(true);
          setTitle('Discovery failed');
          setSubtitle('The scan stopped on an error; see the log below');
          setStep('Stopped on an error');
        } else {
          setTitle('Discovery Finished');
          setStep('No results received');
        }
        onCompleteRef.current();
      })
      .catch((err: Error) => {
        if (err.name === 'AbortError') return;
        setFailed(true);
        setTitle('Discovery failed');
        setSubtitle('The scan stopped on an error; see the log below');
        setStep('Stopped on an error');
        append({ text: `Error: ${err.message}`, color: 'var(--danger)' });
      })
      .finally(() => {
        clearInterval(elapsedTimer);
        setRunning(false);
      });

    return () => {
      clearInterval(elapsedTimer);
      controller.abort();
    };
  }, [isOpen, groupId]);

  function handleClose() {
    abortRef.current?.abort();
    onClose();
  }

  // Closing the stream cancels the scan on the server: the discovery runs
  // inside the response, so nothing is walked after the request is dropped.
  // Groups already saved stay saved, so the map is reloaded.
  function handleStop() {
    abortRef.current?.abort();
    setTitle('Discovery stopped');
    setSubtitle('Groups saved before the stop are kept');
    setStep(`Stopped after ${scanned} host(s)`);
    append({ text: '── Stopped by user', color: 'var(--warning)' });
    onComplete();
  }

  const elapsedStr = elapsed < 60 ? `${elapsed}s` : `${Math.floor(elapsed / 60)}m ${elapsed % 60}s`;
  const pct = total ? Math.round((scanned / total) * 100) : 0;

  return (
    <Modal
      isOpen={isOpen}
      onClose={handleClose}
      title="Neighbor Discovery"
      size="medium"
      footer={
        running ? (
          <button type="button" className="btn btn-danger" onClick={handleStop}>Stop</button>
        ) : (
          <button type="button" className="btn btn-secondary" onClick={handleClose}>Close</button>
        )
      }
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: '1rem', marginBottom: '1rem' }}>
        {running && <div className="discovery-spinner" />}
        <div>
          <div style={{ fontSize: '1rem', fontWeight: 600, color: failed ? 'var(--danger)' : undefined }}>{title}</div>
          <div style={{ color: 'var(--text-muted)', fontSize: '0.85rem' }}>{subtitle}</div>
        </div>
      </div>
      <div style={{ marginBottom: '0.75rem' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '0.8rem', color: 'var(--text-muted)', marginBottom: '0.35rem' }}>
          <span>{scanned} / {total ?? '?'} hosts scanned</span>
          <span style={{ color: 'var(--primary-light)', fontWeight: 600 }}>{links} links found</span>
        </div>
        <div style={{ height: 6, background: 'var(--bg-secondary)', borderRadius: 3, overflow: 'hidden' }}>
          <div style={{ height: '100%', width: `${pct}%`, background: 'var(--primary)', borderRadius: 3, transition: 'width 0.15s ease' }} />
        </div>
      </div>
      <div style={{ color: 'var(--text-muted)', fontSize: '0.8rem', marginBottom: '0.5rem' }}>
        Elapsed: {elapsedStr} · {step}
      </div>
      <div style={{ maxHeight: 220, overflowY: 'auto', border: '1px solid var(--border)', borderRadius: '0.5rem', padding: '0.4rem 0.6rem', fontSize: '0.8rem', fontFamily: 'monospace', background: 'var(--bg-secondary)' }}>
        {feed.map((entry, i) => (
          <div key={i} style={{ padding: '0.15rem 0', borderBottom: '1px solid var(--border)', color: entry.color || 'var(--text)' }}>
            {entry.text}
          </div>
        ))}
      </div>
    </Modal>
  );
}
