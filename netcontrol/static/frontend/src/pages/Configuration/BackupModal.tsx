import { useState } from 'react';

import { useConfigBackupDetail, useConfigBackupDiff } from '@/api/configuration';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { SecretsMaskedNote } from '@/components/SecretsMaskedNote';
import { SegmentedControl } from '@/components/SegmentedControl';
import { formatBackendDateTime } from '@/lib/datetime';

import { ConfigViewer } from './ConfigViewer';
import { type ConfigSearch, matchingLines, searchPattern } from './configMatch';
import { UnifiedDiff } from './UnifiedDiff';
import { BIGIP_BACKUP_NOTE, type BackupView, backupDiffAvailable, isBigIpConfig } from './helpers';

interface Props {
  backupId: number | null;
  view: BackupView;
  onViewChange: (view: BackupView) => void;
  onClose: () => void;
  /** A config search to highlight in the config, scrolled to its first match. */
  search?: ConfigSearch;
}

export function BackupModal({ backupId, view, onViewChange, onClose, search }: Props) {
  const detail = useConfigBackupDetail(backupId);
  const canDiff = backupDiffAvailable(detail.data?.status);
  const activeView: BackupView = canDiff ? view : 'config';
  const host = detail.data?.hostname || detail.data?.ip_address || '';

  return (
    <Modal
      isOpen={backupId != null}
      onClose={onClose}
      title={host ? `Backup - ${host}` : 'Backup'}
      size="large"
      footer={
        <button type="button" className="btn btn-secondary" onClick={onClose}>
          Close
        </button>
      }
    >
      <SegmentedControl
        aria-label="Backup view"
        value={activeView}
        onChange={onViewChange}
        options={[
          { key: 'config', label: 'Config' },
          {
            key: 'diff',
            label: 'Diff vs previous',
            disabled: !canDiff,
            title: canDiff ? undefined : 'Only successful backups can be diffed',
          },
        ]}
      />
      <div style={{ marginTop: '0.75rem' }}>
        {activeView === 'diff' ? (
          <DiffView backupId={backupId} />
        ) : (
          <ConfigView key={backupId ?? 0} query={detail} search={search} />
        )}
      </div>
    </Modal>
  );
}

type ConfigText = 'running' | 'full';

function ConfigView({
  query,
  search,
}: {
  query: ReturnType<typeof useConfigBackupDetail>;
  search?: ConfigSearch;
}) {
  const [chosen, setChosen] = useState<ConfigText | null>(null);
  if (query.isError && !query.data) {
    return (
      <QueryError what="the backup" query={query} />
    );
  }
  if (query.isPending) return <LoadingState />;
  const data = query.data;
  const running = data.config_text || '';
  const full = data.config_text_full || '';
  const hasFull = full !== '' && full !== running;
  const shown: ConfigText = !hasFull ? 'running' : (chosen ?? defaultConfigText(running, full, search));
  return (
    <>
      <div style={{ fontSize: '0.85em', marginBottom: '0.75rem', color: 'var(--text-muted)' }}>
        Captured: {formatBackendDateTime(data.captured_at, '')} • Method: {data.capture_method || '-'} • Status:{' '}
        {data.status}
        {isBigIpConfig(data) && ` • ${BIGIP_BACKUP_NOTE}`}
      </div>
      {data.secrets_masked && <SecretsMaskedNote />}
      {hasFull && (
        <SegmentedControl
          aria-label="Configuration shown"
          size="xs"
          value={shown}
          onChange={setChosen}
          className="config-viewer-find"
          options={[
            { key: 'running', label: 'Running config' },
            { key: 'full', label: 'With defaults', title: 'The configuration with settings left at their defaults' },
          ]}
        />
      )}
      <ConfigViewer text={shown === 'full' ? full : running} initialSearch={search} />
    </>
  );
}

/** The running config, unless only the config with defaults has a line the search matches. */
function defaultConfigText(running: string, full: string, search?: ConfigSearch): ConfigText {
  const pattern = search ? searchPattern(search) : null;
  if (!pattern || matchingLines(running.split(/\r?\n/), pattern).length) return 'running';
  return matchingLines(full.split(/\r?\n/), pattern).length ? 'full' : 'running';
}

function DiffView({ backupId }: { backupId: number | null }) {
  const query = useConfigBackupDiff(backupId);
  if (query.isError && !query.data) {
    return (
      <QueryError what="the backup diff" query={query} />
    );
  }
  if (query.isPending) return <LoadingState />;
  const data = query.data;
  return (
    <>
      <div
        className="drift-event-meta"
        style={{ marginBottom: '0.75rem', display: 'flex', gap: '0.5rem', flexWrap: 'wrap', fontSize: '0.85rem' }}
      >
        <span>{data.ip_address || ''}</span>
        <span style={{ opacity: 0.4 }}>|</span>
        <span>Current: {formatBackendDateTime(data.captured_at, '')}</span>
        <span style={{ opacity: 0.4 }}>|</span>
        <span>Previous: {formatBackendDateTime(data.previous_captured_at, '') || 'none'}</span>
        <span style={{ opacity: 0.4 }}>|</span>
        <span className="drift-diff-added">+{data.diff_lines_added || 0}</span>
        <span className="drift-diff-removed">-{data.diff_lines_removed || 0}</span>
      </div>
      {data.secrets_masked && <SecretsMaskedNote />}
      <UnifiedDiff diffText={data.diff_text} />
    </>
  );
}
