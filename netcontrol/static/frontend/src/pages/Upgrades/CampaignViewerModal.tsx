import { type CSSProperties, type ReactNode, useEffect, useMemo, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';

import {
  type UpgradeDevice,
  type UpgradeOperation,
  type UpgradePhase,
  applyCampaignCacheEvent,
  useCancelUpgradeCampaign,
  useCancelUpgradeDevices,
  useCommitUpgradeDevices,
  useExecuteUpgradePhase,
  useConfirmUpgradeLogicReset,
  useReadUpgradeInstallState,
  useUpgradeCampaign,
} from '@/api/upgrades';
import { Badge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { ProgressBar } from '@/components/ProgressBar';
import { AlertDialog } from '@/components/AlertDialog';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { clickableProps } from '@/lib/clickable';
import { formatBackendDateTime, formatBackendTimestamp } from '@/lib/datetime';
import { LOG_BUFFER_CAP, useBufferedLog } from '@/lib/logBuffer';

import { DeviceUpgradeLogModal } from './DeviceUpgradeLogModal';
import { PhaseConfirmModal } from './PhaseConfirmModal';
import { UpgradeStateSection } from './UpgradeStateSection';
import {
  bootModeDisplay,
  campaignStatusBadgeClass,
  campaignStatusLabel,
  formatBytes,
  formatEta,
  formatScheduledTime,
  campaignShowsCpld,
  campaignShowsEpld,
  campaignSupportsStep,
  commitWaitText,
  devicePhaseText,
  isAwaitingCommit,
  OVERRIDE_REASON_MAX,
  overrideReasonError,
  planCommit,
  waitsForPeer,
  stateReasons,
  isUpsCampaign,
  type LiveStreamState,
  liveStreamStatus,
  phaseColumnLabel,
  phaseLabel,
  phaseStatusDone,
  phaseStatusLabel,
  upgradeStepCopy,
} from './helpers';

interface Props {
  campaignId: number;
  onClose: () => void;
}

interface PhaseRequest {
  phase: UpgradePhase;
  schedule: boolean;
  explicitDeviceIds?: number[];
}

interface DeviceStatusUpdate {
  device_id: number;
  boot_mode?: string;
  prestage_status?: string;
  transfer_status?: string;
  activate_status?: string;
  verify_status?: string;
  cpld_status?: string;
  epld_status?: string;
  error_message?: string | null;
}

interface UpgradeEventMsg {
  type?: string;
  campaign_id?: number;
  device_id?: number | null;
  level?: string;
  message?: string;
  host?: string;
  timestamp?: string;
  event_id?: number;
  status?: string;
  phase?: string;
  events?: UpgradeEventMsg[];
  boot_mode?: string;
  prestage_status?: string;
  transfer_status?: string;
  activate_status?: string;
  verify_status?: string;
  cpld_status?: string;
  epld_status?: string;
  error_message?: string | null;
  sent?: number;
  total?: number;
  percent?: number;
  rate_bps?: number;
  eta_seconds?: number | null;
}

// Live SCP progress for one device, from `transfer_progress` WS events.
interface TransferProgress {
  sent: number;
  total: number;
  percent: number;
  rateBps: number;
  etaSeconds: number | null;
}

// scp-style progress readout: a bar, the percentage, bytes sent of total,
// throughput and ETA ("ETA" swaps for "done" once the last chunk lands).
function TransferProgressBar({ p }: { p: TransferProgress }) {
  const pct = Math.max(0, Math.min(100, p.percent));
  const done = p.total > 0 && p.sent >= p.total;
  return (
    <div
      style={{ minWidth: 200, fontFamily: 'var(--font-mono)', fontSize: '0.82em' }}
      title={`${p.sent.toLocaleString()} of ${p.total.toLocaleString()} bytes`}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: '0.4rem' }}>
        <ProgressBar
          value={pct}
          tone={done ? 'success' : 'info'}
          label="Image transfer"
          style={{ flex: 1 }}
        />
        <span style={{ minWidth: '3.2em', textAlign: 'right' }}>{Math.floor(pct)}%</span>
      </div>
      <div style={{ opacity: 0.7, whiteSpace: 'nowrap' }}>
        {formatBytes(p.sent)} / {formatBytes(p.total)} · {formatBytes(p.rateBps)}/s ·{' '}
        {done ? 'done' : `${formatEta(p.etaSeconds)} ETA`}
      </div>
    </div>
  );
}

// Error text in a table cell: shown in full and wrapped. A truncated
// message hid the part that says what to do next, and a hover tooltip is
// not a reliable way to read the rest.
const WRAPPED_ERROR_STYLE: CSSProperties = {
  color: 'var(--danger)',
  minWidth: 220,
  maxWidth: 380,
  whiteSpace: 'pre-wrap',
  overflowWrap: 'anywhere',
};

// Live output shows its newest lines and grows with them; the modal body is
// the only scroll container. The full log is one click away.
const LIVE_TAIL_LINES = 12;

type ColumnPhase = 'prestage' | 'transfer' | 'activate' | 'verify' | 'cpld' | 'epld';
const PHASE_COLUMNS: ColumnPhase[] = ['prestage', 'transfer', 'activate', 'verify', 'cpld', 'epld'];

function parseObject(value: unknown): Record<string, unknown> {
  if (typeof value === 'string') {
    try {
      return JSON.parse(value) as Record<string, unknown>;
    } catch {
      return {};
    }
  }
  if (value && typeof value === 'object') return value as Record<string, unknown>;
  return {};
}

// Per-phase status glyphs. Each carries a `title` so the meaning is
// discoverable on hover; PHASE_ICON_LEGEND below documents them inline.
function statusIcon(s: string | null | undefined) {
  switch (s) {
    case 'completed':
      return (
        <span title="Completed" style={{ color: 'var(--success)' }}>
          ✓
        </span>
      );
    case 'running':
      return (
        <span title="Running" style={{ color: 'var(--info)' }}>
          ⚙
        </span>
      );
    case 'failed':
      return (
        <span title="Failed" style={{ color: 'var(--danger)' }}>
          ✗
        </span>
      );
    case 'cancelled':
      return (
        <span title="Cancelled" style={{ opacity: 0.5 }}>
          ∅
        </span>
      );
    case 'skipped':
      return (
        <span title="Not applicable: the step does not apply to this device" style={{ opacity: 0.5 }}>
          –
        </span>
      );
    case 'manual':
      return (
        <span title="Manual: a person has to do this update (see the status)" style={{ color: 'var(--warning)' }}>
          ✋
        </span>
      );
    case 'held':
      return (
        <span title="Waiting (see the status)" style={{ color: 'var(--warning)' }}>
          ⏸
        </span>
      );
    case 'waiting':
      return (
        <span title="Waiting for a confirmation (see the status)" style={{ color: 'var(--warning)' }}>
          ⏸
        </span>
      );
    default:
      return (
        <span title="Pending" style={{ opacity: 0.3 }}>
          •
        </span>
      );
  }
}

// Inline legend for the per-phase status glyphs rendered by statusIcon().
// Waiting only occurs on APC Smart-UPS devices; Manual on a UPS, or a
// supervisor CPLD that needs the operator's switchover; Not applicable on
// a device the CPLD or EPLD step skipped; Held in a campaign with NX-OS
// switches, whose vPC peers wait for each other.
function PhaseIconLegend({ ups, showCpld, showEpld }: { ups: boolean; showCpld: boolean; showEpld: boolean }) {
  const items: Array<[string, string]> = [
    ['completed', 'Completed'],
    ['running', 'Running'],
    ['failed', 'Failed'],
    ['cancelled', 'Cancelled'],
    ['pending', 'Pending'],
    ['manual', 'Manual'],
    ...(ups
      ? ([['waiting', 'Waiting for Logic Reset']] as Array<[string, string]>)
      : showCpld || showEpld
        ? ([['skipped', 'Not applicable']] as Array<[string, string]>)
        : []),
    ...(showEpld ? ([['held', 'Waiting']] as Array<[string, string]>) : []),
  ];
  return (
    <div
      style={{
        display: 'flex',
        flexWrap: 'wrap',
        gap: '0.75rem',
        fontSize: '0.8em',
        opacity: 0.75,
        marginBottom: '0.4rem',
      }}
    >
      {items.map(([status, label]) => (
        <span
          key={status}
          style={{ display: 'inline-flex', alignItems: 'center', gap: '0.25rem' }}
        >
          {statusIcon(status)} {label}
        </span>
      ))}
    </div>
  );
}

function operationBadgeClass(status: string | null | undefined): string {
  if (!status) return 'badge-secondary';
  if (status.includes('failed')) return 'badge-danger';
  if (status.includes('missed') || status === 'scheduled') return 'badge-warning';
  if (status === 'running' || status.startsWith('running_')) return 'badge-info';
  if (status === 'cancelled') return 'badge-secondary';
  if (status.includes('complete')) return 'badge-success';
  return 'badge-secondary';
}

function operationStatusLabel(status: string | null | undefined): string {
  if (!status) return 'Pending';
  if (status === 'running') return 'Running';
  if (status === 'scheduled') return 'Scheduled';
  return campaignStatusLabel(status);
}

function shortImageName(image: string | null | undefined): string {
  if (!image) return '-';
  return image.split('/').pop() || image;
}

function OperationHistory({ operations }: { operations: UpgradeOperation[] }) {
  if (operations.length === 0) {
    return (
      <div className="text-muted" style={{ fontSize: '0.85em' }}>
        No operations have run for this campaign yet.
      </div>
    );
  }

  return (
    <DataTable compact>
      <thead>
        <tr>
          <th>Operation</th>
          <th>Status</th>
          <th>Scheduled</th>
          <th>Started</th>
          <th>Completed</th>
          <th>Result</th>
          <th>Requested By</th>
        </tr>
      </thead>
      <tbody>
        {operations.map((op) => (
          <tr key={op.id}>
            <td>{phaseLabel(op.phase)}</td>
            <td>
              <span className={`badge ${operationBadgeClass(op.status)}`}>
                {operationStatusLabel(op.status)}
              </span>
            </td>
            <td>{formatBackendDateTime(op.scheduled_at)}</td>
            <td>{formatBackendDateTime(op.started_at)}</td>
            <td>{formatBackendDateTime(op.completed_at)}</td>
            <td>
              <span style={{ display: 'inline-flex', gap: '0.35rem', flexWrap: 'wrap' }}>
                <span>{op.succeeded}/{op.device_count} ok</span>
                {op.failed > 0 && (
                  <span style={{ color: 'var(--danger)' }}>{op.failed} failed</span>
                )}
                {op.cancelled > 0 && (
                  <span className="text-muted">{op.cancelled} cancelled</span>
                )}
              </span>
              {op.error_message && (
                <div style={{ ...WRAPPED_ERROR_STYLE, marginTop: '0.2rem' }}>
                  {op.error_message}
                </div>
              )}
            </td>
            <td>{op.requested_by || '-'}</td>
          </tr>
        ))}
      </tbody>
    </DataTable>
  );
}

interface PhaseCount {
  done: number;
  failed: number;
  running: number;
  total: number;
}

// Compact per-step progress pill shown in each step's header so operators can
// see where the campaign stands without reading the device table.
function StepStatus({ c }: { c: PhaseCount }) {
  if (c.total === 0) return null;
  if (c.running > 0) return <span className="badge badge-info">Running…</span>;
  if (c.done === c.total) {
    return <span className="badge badge-success">All {c.total} done</span>;
  }
  return (
    <span style={{ display: 'inline-flex', gap: '0.35rem', alignItems: 'center' }}>
      {c.failed > 0 && (
        <span className="badge badge-danger">{c.failed} failed</span>
      )}
      <span className="text-muted" style={{ fontSize: '0.78em' }}>
        {c.done}/{c.total} done
      </span>
    </span>
  );
}

// One numbered step in the upgrade sequence: number badge, title, plain-English
// description, live status, and its action button(s) as children.
function PhaseStep({
  n,
  title,
  desc,
  status,
  children,
}: {
  n: number;
  title: string;
  desc: string;
  status: ReactNode;
  children: ReactNode;
}) {
  return (
    <div
      style={{
        flex: '1 1 210px',
        minWidth: 190,
        border: '1px solid var(--border)',
        borderRadius: 8,
        padding: '0.7rem',
        background: 'var(--bg-secondary)',
        display: 'flex',
        flexDirection: 'column',
        gap: '0.5rem',
      }}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
        <span
          aria-hidden
          style={{
            width: 22,
            height: 22,
            borderRadius: '50%',
            background: 'var(--info)',
            color: 'var(--on-primary)',
            display: 'inline-flex',
            alignItems: 'center',
            justifyContent: 'center',
            fontSize: '0.78em',
            fontWeight: 600,
            flexShrink: 0,
          }}
        >
          {n}
        </span>
        <strong style={{ flex: 1 }}>{title}</strong>
        {status}
      </div>
      <div style={{ fontSize: '0.8em', opacity: 0.7, flex: 1 }}>{desc}</div>
      <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap' }}>
        {children}
      </div>
    </div>
  );
}

/** A held device: its wait text, Read timer and Commit, or what the second switch of a vPC pair waits for. */
function HeldDevice({
  device,
  now,
  canAct,
  busy,
  onCommit,
  onReadTimer,
}: {
  device: UpgradeDevice;
  now: number;
  canAct: boolean;
  busy: boolean;
  onCommit: () => void;
  onReadTimer: () => void;
}) {
  const wait = commitWaitText(device.commit_deadline, device.held_at, device.phase_detail, now);
  const reasons = stateReasons(device.state_reasons);
  const failed = device.state_verdict !== 'passed';
  if (waitsForPeer(device)) {
    return (
      <div onClick={(e) => e.stopPropagation()} style={{ marginTop: '0.35rem' }}>
        <Badge tone="warning" size="sm">
          Waiting for confirmation
        </Badge>
        <div style={{ marginTop: '0.25rem' }}>
          <button type="button" className="btn btn-sm btn-primary" onClick={onCommit} disabled={!canAct || busy}>
            Upgrade second peer
          </button>
        </div>
      </div>
    );
  }
  return (
    <div onClick={(e) => e.stopPropagation()} style={{ marginTop: '0.35rem' }}>
      <Badge tone={failed ? 'warning' : 'info'} size="sm">
        Waiting for Commit
      </Badge>
      <div
        style={{
          fontSize: '0.85em',
          color:
            wait.tone === 'danger'
              ? 'var(--danger)'
              : wait.tone === 'warning'
                ? 'var(--warning)'
                : 'var(--text-muted)',
        }}
      >
        {wait.text}
      </div>
      {failed && (
        <div style={{ fontSize: '0.85em', color: 'var(--warning)' }}>
          State comparison did not pass{reasons.length ? `: ${reasons.join('; ')}` : ''}
        </div>
      )}
      <div style={{ display: 'flex', gap: '0.35rem', marginTop: '0.25rem' }}>
        <button type="button" className="btn btn-sm btn-primary" onClick={onCommit} disabled={!canAct || busy}>
          Commit
        </button>
        <button type="button" className="btn btn-sm btn-secondary" onClick={onReadTimer} disabled={!canAct || busy}>
          Read timer
        </button>
      </div>
    </div>
  );
}

export function CampaignViewerModal({ campaignId, onClose }: Props) {
  const qc = useQueryClient();
  const query = useUpgradeCampaign(campaignId);
  const cancel = useCancelUpgradeCampaign();
  const cancelDevices = useCancelUpgradeDevices();
  const confirmLogicReset = useConfirmUpgradeLogicReset();
  const [logicResetTarget, setLogicResetTarget] = useState<UpgradeDevice | null>(null);
  const commit = useCommitUpgradeDevices();
  const readTimer = useReadUpgradeInstallState();
  // Devices a Commit click covers (null: no dialog), and the typed override reason.
  const [commitIds, setCommitIds] = useState<number[] | null>(null);
  const [overrideText, setOverrideText] = useState('');
  const [overrideTouched, setOverrideTouched] = useState(false);
  // The device whose failed comparison is being accepted, and the typed reason.
  const acceptState = useExecuteUpgradePhase();
  const [acceptDevice, setAcceptDevice] = useState<UpgradeDevice | null>(null);
  const [acceptText, setAcceptText] = useState('');
  const [acceptTouched, setAcceptTouched] = useState(false);
  const [stateDevice, setStateDevice] = useState<UpgradeDevice | null>(null);
  // Ticks so a held device's countdown follows the clock.
  const [now, setNow] = useState(() => Date.now());

  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set());
  const [phaseReq, setPhaseReq] = useState<PhaseRequest | null>(null);
  const [deviceLog, setDeviceLog] = useState<{
    deviceId: number;
    ip: string;
  } | null>(null);
  // Capped: a long campaign streams more events than anyone scrolls back through.
  const { lines: liveLines, dropped: liveDropped, buffer: liveLog } = useBufferedLog<string>();
  const [liveStatuses, setLiveStatuses] = useState<
    Record<number, DeviceStatusUpdate>
  >({});
  const [transferProgress, setTransferProgress] = useState<
    Record<number, TransferProgress>
  >({});
  const [wsState, setWsState] = useState<LiveStreamState>('connecting');
  const [showAllOutput, setShowAllOutput] = useState(false);
  const [confirmCancelOpen, setConfirmCancelOpen] = useState(false);
  const [confirmDeviceCancelOpen, setConfirmDeviceCancelOpen] = useState(false);
  const [alert, setAlert] = useState<{ title: string; message: string } | null>(
    null,
  );

  const campaign = query.data;
  const devices = useMemo<UpgradeDevice[]>(
    () => campaign?.devices || [],
    [campaign],
  );
  const operations = useMemo<UpgradeOperation[]>(
    () => campaign?.operations || [],
    [campaign],
  );
  const imageMap = useMemo(
    () => parseObject(campaign?.image_map) as Record<string, string>,
    [campaign],
  );
  const upsCampaign = isUpsCampaign(imageMap, devices);
  const steps = upgradeStepCopy(upsCampaign);
  // No CPLD column or step unless a device in the campaign has one to upgrade.
  const showCpld = campaignShowsCpld(devices, upsCampaign);
  const showEpld = campaignShowsEpld(devices);
  const tableColumns = PHASE_COLUMNS.filter((p) => (p !== 'cpld' || showCpld) && (p !== 'epld' || showEpld));

  const status = campaign?.status || 'created';
  const hasActiveTask = Boolean(campaign?.is_actively_running);
  const hasRunningStatus = status.startsWith('running_');
  const isRunning = hasActiveTask || hasRunningStatus;
  const isActivateRunning = status === 'running_activate';
  const friendlyStatus = campaignStatusLabel(status);
  const statusText =
    !campaign?.is_actively_running && campaign?.status?.includes('running')
      ? `${friendlyStatus} (stale)`
      : friendlyStatus;
  // A scheduled (but not yet fired) reload keeps an armed task, so isRunning is
  // true even though nothing is executing. Detect it so we can show the reload
  // time and offer reschedule/cancel instead of the generic running controls.
  const isScheduled = status.startsWith('scheduled');
  const sched = campaign?.scheduled_at
    ? formatScheduledTime(campaign.scheduled_at)
    : null;

  const transferFailedIds = useMemo(
    () =>
      devices
        .filter((d) => d.transfer_status === 'failed')
        .map((d) => d.id),
    [devices],
  );

  // Roll up each phase column across devices (preferring live websocket status)
  // so every step can show its own progress.
  const phaseCounts = useMemo(() => {
    const make = (): PhaseCount => ({
      done: 0,
      failed: 0,
      running: 0,
      total: devices.length,
    });
    const counts: Record<ColumnPhase, PhaseCount> = {
      prestage: make(),
      transfer: make(),
      activate: make(),
      verify: make(),
      cpld: make(),
      epld: make(),
    };
    for (const d of devices) {
      for (const p of PHASE_COLUMNS) {
        const key = `${p}_status` as const;
        const st = (liveStatuses[d.id]?.[key] as string | undefined) ?? d[key];
        if (phaseStatusDone(st)) counts[p].done += 1;
        else if (st === 'failed') counts[p].failed += 1;
        else if (st === 'running') counts[p].running += 1;
      }
    }
    return counts;
  }, [devices, liveStatuses]);

  const activateCancelTargetCount = useMemo(
    () =>
      devices.filter((d) => {
        const status =
          (liveStatuses[d.id]?.activate_status as string | undefined) ??
          d.activate_status;
        return status === 'running' || status === 'failed';
      }).length,
    [devices, liveStatuses],
  );
  const canCancelActivateDevices =
    isActivateRunning || activateCancelTargetCount > 0;

  // Reset the live websocket-backed state whenever we switch campaigns, before
  // the effect below opens the new socket. Doing this in render (not the
  // effect) keeps the seeding setStates out of the effect body.
  const [prevCampaignId, setPrevCampaignId] = useState(campaignId);
  if (campaignId !== prevCampaignId) {
    setPrevCampaignId(campaignId);
    setWsState('connecting');
    liveLog.reset();
    setLiveStatuses({});
    setTransferProgress({});
    setShowAllOutput(false);
  }

  // WebSocket for live events
  useEffect(() => {
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(
      `${protocol}//${window.location.host}/ws/upgrades/${campaignId}`,
    );

    ws.onopen = () => setWsState('open');
    ws.onerror = () => setWsState('error');
    ws.onclose = () =>
      setWsState((prev) => (prev === 'open' ? 'closed' : prev));

    ws.onmessage = (e) => {
      let msg: UpgradeEventMsg;
      try {
        msg = JSON.parse(e.data);
      } catch {
        return;
      }
      if (!msg || typeof msg !== 'object' || msg.type === 'ping') return;

      if (msg.type === 'replay_batch' && Array.isArray(msg.events)) {
        // A replay replaces whatever was shown.
        liveLog.reset();
        for (const ev of msg.events) {
          if (ev.type !== 'upgrade_event') continue;
          if (typeof ev.message !== 'string' || !ev.message) continue;
          const ts = formatBackendTimestamp(ev.timestamp, '');
          const host = ev.host ? `${ev.host}: ` : '';
          liveLog.push(`[${ts}] ${host}${ev.message}`);
        }
        liveLog.flush();
        return;
      }

      if (msg.type === 'transfer_progress' && typeof msg.device_id === 'number') {
        const id = msg.device_id;
        const progress: TransferProgress = {
          sent: msg.sent ?? 0,
          total: msg.total ?? 0,
          percent: msg.percent ?? 0,
          rateBps: msg.rate_bps ?? 0,
          etaSeconds: msg.eta_seconds ?? null,
        };
        setTransferProgress((prev) => ({ ...prev, [id]: progress }));
        return;
      }

      if (msg.type === 'device_status' && typeof msg.device_id === 'number') {
        const id = msg.device_id;
        // A transfer that is no longer running (completed/failed/cancelled)
        // drops its live progress bar.
        if (msg.transfer_status !== undefined && msg.transfer_status !== 'running') {
          setTransferProgress((prev) => {
            if (!(id in prev)) return prev;
            const next = { ...prev };
            delete next[id];
            return next;
          });
        }
        setLiveStatuses((prev) => ({
          ...prev,
          [id]: {
            ...prev[id],
            ...msg,
            device_id: id,
          },
        }));
        return;
      }

      if (applyCampaignCacheEvent(qc, campaignId, msg.type)) return;

      if (msg.type === 'upgrade_event' && typeof msg.message === 'string') {
        const ts = formatBackendTimestamp(msg.timestamp, '');
        const host = msg.host ? `${msg.host}: ` : '';
        liveLog.push(`[${ts}] ${host}${msg.message}`);
      }
    };

    return () => {
      // Detach before close so buffered messages / synthetic onclose don't
      // call setState on an unmounted/replaced effect run.
      ws.onopen = null;
      ws.onmessage = null;
      ws.onerror = null;
      ws.onclose = null;
      try {
        ws.close();
      } catch {
        /* ignore */
      }
    };
  }, [campaignId, qc, liveLog]);

  const toggleSelect = (id: number, checked: boolean) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (checked) next.add(id);
      else next.delete(id);
      return next;
    });
  };

  const selectAll = (checked: boolean) => {
    if (!checked) {
      setSelectedIds(new Set());
      return;
    }
    setSelectedIds(new Set(devices.map((d) => d.id)));
  };

  const selectByPhaseStatus = (phase: ColumnPhase, wantedStatus: string) => {
    const key = `${phase}_status` as const;
    setSelectedIds(
      new Set(
        devices
          .filter((d) => {
            const live = liveStatuses[d.id];
            const status = (live?.[key] as string | undefined) ?? d[key];
            return status === wantedStatus;
          })
          .map((d) => d.id),
      ),
    );
  };

  // Phase·status combinations that actually exist among the current devices,
  // each with a live count. Drives the "Select by status" dropdown so it only
  // ever offers selections that match something (e.g. cancelled devices show
  // up here automatically) instead of a fixed row of buttons, some of which
  // would select nothing. 'pending' (the not-yet-started state) is omitted as
  // there's nothing actionable to select there.
  const selectableGroups = useMemo(() => {
    const groups: { phase: ColumnPhase; status: string; count: number }[] = [];
    for (const phase of PHASE_COLUMNS) {
      const key = `${phase}_status` as const;
      const counts = new Map<string, number>();
      for (const d of devices) {
        const live = liveStatuses[d.id];
        const status = (live?.[key] as string | undefined) ?? d[key];
        if (!status || status === 'pending') continue;
        counts.set(status, (counts.get(status) ?? 0) + 1);
      }
      for (const [status, count] of counts) {
        groups.push({ phase, status, count });
      }
    }
    return groups;
  }, [devices, liveStatuses]);

  const requestPhase = (
    phase: UpgradePhase,
    schedule = false,
    explicitDeviceIds?: number[],
  ) => {
    setPhaseReq({ phase, schedule, explicitDeviceIds });
  };

  const handleCancelConfirm = () => {
    cancel.mutate(campaignId, {
      onSuccess: () => setConfirmCancelOpen(false),
      onError: (e) => {
        setConfirmCancelOpen(false);
        setAlert({
          title: 'Cancel failed',
          message: (e as Error).message,
        });
      },
    });
  };

  const commitPlan = planCommit(devices, commitIds ?? undefined);
  const commitTitle = commitPlan.secondPeer
    ? 'Upgrade second peer'
    : commitPlan.needsOverride
      ? 'Commit anyway'
      : 'Commit';
  const commitAll = planCommit(devices).ids;
  const waitingCount = commitAll.length;
  const closeCommit = () => {
    setCommitIds(null);
    setOverrideText('');
    setOverrideTouched(false);
  };
  const overrideError = commitPlan.needsOverride ? overrideReasonError(overrideText) : undefined;
  const handleCommitConfirm = () => {
    if (commitPlan.ids.length === 0) {
      closeCommit();
      return;
    }
    if (overrideError) {
      setOverrideTouched(true);
      return;
    }
    commit.mutate(
      {
        campaignId,
        deviceIds: commitPlan.ids,
        overrideReason: commitPlan.needsOverride ? overrideText : undefined,
      },
      {
        onSuccess: closeCommit,
        onError: (e) => {
          closeCommit();
          setAlert({ title: 'Commit failed', message: (e as Error).message });
        },
      },
    );
  };
  const closeAccept = () => {
    setAcceptDevice(null);
    setAcceptText('');
    setAcceptTouched(false);
  };
  const acceptError = overrideReasonError(acceptText);
  const handleAcceptConfirm = () => {
    if (!acceptDevice) return;
    if (acceptError) {
      setAcceptTouched(true);
      return;
    }
    acceptState.mutate(
      { campaignId, payload: { phase: 'verify', device_ids: [acceptDevice.id], override_reason: acceptText.trim() } },
      {
        onSuccess: closeAccept,
        onError: (e) => {
          closeAccept();
          setAlert({ title: 'Could not accept the state', message: (e as Error).message });
        },
      },
    );
  };
  useEffect(() => {
    if (waitingCount === 0) return undefined;
    const timer = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(timer);
  }, [waitingCount]);
  const handleReadTimer = (deviceId: number) => {
    readTimer.mutate(
      { campaignId, deviceId },
      { onError: (e) => setAlert({ title: 'Could not read the timer', message: (e as Error).message }) },
    );
  };

  const handleDeviceCancelConfirm = () => {
    const ids = Array.from(selectedIds);
    if (ids.length === 0) return;
    cancelDevices.mutate(
      {
        campaignId,
        payload: {
          phase: 'activate',
          device_ids: ids,
        },
      },
      {
        onSuccess: () => {
          setConfirmDeviceCancelOpen(false);
          setSelectedIds(new Set());
        },
        onError: (e) => {
          setConfirmDeviceCancelOpen(false);
          setAlert({
            title: 'Device cancel failed',
            message: (e as Error).message,
          });
        },
      },
    );
  };

  const handleLogicResetConfirm = () => {
    if (!logicResetTarget) return;
    confirmLogicReset.mutate(
      { campaignId, deviceId: logicResetTarget.id },
      {
        onSuccess: () => {
          setLiveStatuses((prev) => {
            if (!(logicResetTarget.id in prev)) return prev;
            const next = { ...prev };
            delete next[logicResetTarget.id];
            return next;
          });
          setLogicResetTarget(null);
        },
        onError: (e) => {
          setLogicResetTarget(null);
          setAlert({ title: 'Logic Reset confirmation failed', message: (e as Error).message });
        },
      },
    );
  };

  // Rescheduling means clearing the armed task (cancel) and immediately
  // reopening the schedule dialog so the operator can pick a new time. The
  // backend rejects /execute while a task is armed, so the cancel must land
  // first; we only open the dialog on success.
  const handleReschedule = () => {
    cancel.mutate(campaignId, {
      onSuccess: () => setPhaseReq({ phase: 'activate', schedule: true }),
      onError: (e) =>
        setAlert({
          title: 'Reschedule failed',
          message: (e as Error).message,
        }),
    });
  };

  const title = campaign ? `Campaign: ${campaign.name}` : 'Campaign';
  // Another user's campaign: its progress and logs are shown, its controls are off.
  const readOnly = campaign?.can_manage === false;
  const selectedCount = selectedIds.size;
  const anyWaiting = waitingCount > 0;
  const allSelected = devices.length > 0 && selectedCount === devices.length;
  const targetText =
    selectedCount > 0
      ? `${selectedCount} selected device${selectedCount === 1 ? '' : 's'}`
      : `all ${devices.length} devices`;
  const stream = liveStreamStatus(wsState);
  const shownLines = showAllOutput ? liveLines : liveLines.slice(-LIVE_TAIL_LINES);

  return (
    <>
      <Modal isOpen onClose={onClose} title={title} size="large">
        {query.isPending ? (
          <LoadingState />
        ) : query.error ? (
          <Callout tone="danger">
            Failed to load: {(query.error as Error).message}
          </Callout>
        ) : campaign ? (
          <div>
            <div style={{ marginBottom: '1rem' }}>
              <span className={`badge ${campaignStatusBadgeClass(status, isRunning)}`}>
                {statusText}
              </span>
              <span
                style={{
                  opacity: 0.7,
                  marginLeft: '0.5rem',
                  fontSize: '0.85em',
                }}
              >
                {devices.length} devices
              </span>
              {Object.entries(imageMap).map(([p, img]) => (
                <span
                  key={p}
                  className="badge badge-secondary"
                  style={{ marginLeft: '0.25rem' }}
                >
                  {p} → {shortImageName(img)}
                </span>
              ))}
            </div>

            {readOnly && (
              <Callout tone="info">
                You can follow this campaign but not change it. Only{' '}
                {campaign.created_by || 'its creator'} or an admin can edit, run or
                cancel it.
              </Callout>
            )}

            <fieldset disabled={readOnly} className="fieldset-plain">
            {isScheduled && (
              <div
                style={{
                  marginBottom: '1rem',
                  padding: '0.75rem 1rem',
                  borderRadius: 8,
                  background: 'rgba(from var(--warning) r g b / 0.12)',
                  border: '1px solid rgba(from var(--warning) r g b / 0.35)',
                  display: 'flex',
                  alignItems: 'center',
                  gap: '0.75rem',
                  flexWrap: 'wrap',
                }}
              >
                <span aria-hidden style={{ fontSize: '1.3em' }}>
                  ⏰
                </span>
                <div style={{ flex: 1, minWidth: 200 }}>
                  <strong style={{ color: 'var(--warning)' }}>
                    Reload scheduled
                  </strong>
                  <div style={{ fontSize: '0.9em', opacity: 0.85 }}>
                    {sched
                      ? `Devices will reload at ${sched.absolute} (${sched.relative}). Nothing runs until then.`
                      : 'Devices will reload at the scheduled time. Nothing runs until then.'}
                  </div>
                </div>
                <div style={{ display: 'flex', gap: '0.5rem' }}>
                  <button
                    className="btn btn-sm btn-secondary"
                    onClick={handleReschedule}
                    disabled={cancel.isPending}
                  >
                    Reschedule
                  </button>
                  <button
                    className="btn btn-sm btn-danger"
                    onClick={() => setConfirmCancelOpen(true)}
                    disabled={cancel.isPending}
                  >
                    Cancel reload
                  </button>
                </div>
              </div>
            )}

            <div className="toolbar" style={{ fontSize: '0.85em' }}>
              <span className="text-muted">Steps and cancel apply to:</span>
              <strong>{targetText}</strong>
              <span
                style={{
                  display: 'inline-flex',
                  gap: '0.4rem',
                  flexWrap: 'wrap',
                  marginLeft: '0.5rem',
                }}
              >
                <button
                  className="btn btn-sm btn-secondary"
                  onClick={() => selectAll(!allSelected)}
                  disabled={devices.length === 0}
                >
                  {allSelected ? 'Deselect all' : 'Select all'}
                </button>
                <select
                  className="form-select form-select-sm"
                  aria-label="Select devices by status"
                  value=""
                  disabled={selectableGroups.length === 0}
                  onChange={(e) => {
                    const val = e.target.value;
                    if (!val) return;
                    const [phase, status] = val.split(':') as [
                      ColumnPhase,
                      string,
                    ];
                    selectByPhaseStatus(phase, status);
                  }}
                >
                  <option value="">Select by status…</option>
                  {selectableGroups.map((g) => (
                    <option
                      key={`${g.phase}:${g.status}`}
                      value={`${g.phase}:${g.status}`}
                    >
                      {phaseLabel(g.phase)} · {phaseStatusLabel(g.status)} ({g.count})
                    </option>
                  ))}
                </select>
              </span>
            </div>

            <div style={{ marginBottom: '1rem' }}>
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: '0.5rem',
                  marginBottom: '0.5rem',
                  flexWrap: 'wrap',
                }}
              >
                <h4 style={{ margin: 0 }}>Upgrade steps</h4>
                <span className="text-muted" style={{ fontSize: '0.82em' }}>
                  Run in order.
                </span>
                <button
                  className="btn btn-sm btn-secondary"
                  onClick={() => requestPhase('verify_prestage')}
                  disabled={isRunning || !campaignSupportsStep(devices, 'verify')}
                  title="Read-only: re-check each switch (target version running, or image on flash with matching MD5 and expanded) and update its checkmarks. Nothing is copied or reloaded."
                >
                  Check status
                </button>
                {anyWaiting && !readOnly && (
                  <button
                    className="btn btn-sm btn-primary"
                    onClick={() => setCommitIds(commitAll)}
                    disabled={isRunning || commit.isPending}
                    title="Commit every device waiting for it. Each is checked again first."
                  >
                    Commit all waiting ({waitingCount})
                  </button>
                )}
                {canCancelActivateDevices && (
                  <button
                    className="btn btn-sm btn-danger"
                    style={{ marginLeft: 'auto' }}
                    onClick={() => setConfirmDeviceCancelOpen(true)}
                    disabled={selectedCount === 0 || cancelDevices.isPending}
                  >
                    Cancel selected activate
                  </button>
                )}
                {hasActiveTask && !isScheduled && (
                  <button
                    className="btn btn-sm btn-secondary"
                    style={{ marginLeft: canCancelActivateDevices ? 0 : 'auto' }}
                    onClick={() => setConfirmCancelOpen(true)}
                    disabled={cancel.isPending}
                  >
                    Cancel running step
                  </button>
                )}
              </div>

              <div style={{ display: 'flex', gap: '0.6rem', flexWrap: 'wrap' }}>
                <PhaseStep
                  n={1}
                  title="Prestage"
                  desc={steps.prestage}
                  status={<StepStatus c={phaseCounts.prestage} />}
                >
                  <button
                    className="btn btn-sm btn-primary"
                    onClick={() => requestPhase('prestage')}
                    disabled={isRunning || !campaignSupportsStep(devices, 'prestage')}
                  >
                    Run prestage
                  </button>
                </PhaseStep>

                <PhaseStep
                  n={2}
                  title="Transfer"
                  desc={steps.transfer}
                  status={<StepStatus c={phaseCounts.transfer} />}
                >
                  <button
                    className="btn btn-sm btn-primary"
                    onClick={() => requestPhase('transfer')}
                    disabled={isRunning || !campaignSupportsStep(devices, 'transfer')}
                  >
                    Run transfer
                  </button>
                  {transferFailedIds.length > 0 && (
                    <button
                      className="btn btn-sm btn-secondary"
                      onClick={() =>
                        requestPhase('transfer', false, transferFailedIds)
                      }
                      disabled={isRunning}
                    >
                      Retry failed ({transferFailedIds.length})
                    </button>
                  )}
                </PhaseStep>

                <PhaseStep
                  n={3}
                  title="Activate"
                  desc={steps.activate}
                  status={<StepStatus c={phaseCounts.activate} />}
                >
                  <button
                    className="btn btn-sm btn-danger"
                    onClick={() => requestPhase('activate')}
                    disabled={isRunning || !campaignSupportsStep(devices, 'activate')}
                  >
                    {steps.activateNow}
                  </button>
                  <button
                    className="btn btn-sm btn-secondary"
                    onClick={() => requestPhase('activate', true)}
                    disabled={isRunning || !campaignSupportsStep(devices, 'activate')}
                  >
                    Schedule…
                  </button>
                </PhaseStep>

                <PhaseStep
                  n={4}
                  title="Verify"
                  desc={steps.verify}
                  status={<StepStatus c={phaseCounts.verify} />}
                >
                  <button
                    className="btn btn-sm btn-primary"
                    onClick={() => requestPhase('verify')}
                    disabled={isRunning || !campaignSupportsStep(devices, 'verify')}
                  >
                    Verify upgrade
                  </button>
                </PhaseStep>

                {showCpld && (
                  <PhaseStep
                    n={5}
                    title="Firmware (CPLD)"
                    desc={steps.cpld}
                    status={<StepStatus c={phaseCounts.cpld} />}
                  >
                    <button
                      className="btn btn-sm btn-danger"
                      onClick={() => requestPhase('cpld')}
                      disabled={isRunning}
                      title="Run after Verify. Reads the supervisor CPLD first and sends nothing where it is current."
                    >
                      Upgrade CPLD
                    </button>
                  </PhaseStep>
                )}

                {showEpld && (
                  <PhaseStep
                    n={showCpld ? 6 : 5}
                    title="Upgrade EPLD"
                    desc={steps.epld}
                    status={<StepStatus c={phaseCounts.epld} />}
                  >
                    <button
                      className="btn btn-sm btn-danger"
                      onClick={() => requestPhase('epld')}
                      disabled={isRunning}
                      title="Run after Verify. Asks the switch first and sends nothing where no EPLD needs it."
                    >
                      Upgrade EPLD
                    </button>
                  </PhaseStep>
                )}
              </div>
            </div>
            </fieldset>

            <PhaseIconLegend ups={upsCampaign} showCpld={showCpld} showEpld={showEpld} />

            <div className="table-scroll">
              <table
                className="data-table"
                style={{ fontSize: '0.85em' }}
              >
                <thead>
                  <tr>
                    <th style={{ textAlign: 'center', width: 48 }}>Sel</th>
                    <th>Device</th>
                    <th>Model</th>
                    <th>Current</th>
                    <th title="Boot mode read from the switch (show version)">Mode</th>
                    <th>Target Image</th>
                    {tableColumns.map((p) => (
                      <th key={p} style={{ textAlign: 'center' }}>
                        {phaseColumnLabel(p)}
                      </th>
                    ))}
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {devices.map((d) => {
                    const live = liveStatuses[d.id];
                    const errMsg =
                      live?.error_message !== undefined
                        ? live.error_message
                        : d.error_message;
                    const progress = transferProgress[d.id];
                    // A Smart-UPS Ultra waits for its Logic Reset in whichever
                    // step found it (Prestage, or Transfer/Activate run first).
                    const awaitingLogicReset = (['prestage', 'transfer', 'activate'] as const).some(
                      (p) => ((live?.[`${p}_status`] as string | undefined) ?? d[`${p}_status`]) === 'waiting',
                    );
                    return (
                      <tr
                        key={d.id}
                        style={{ cursor: 'pointer' }}
                        {...clickableProps(
                          () => setDeviceLog({ deviceId: d.id, ip: d.ip_address }),
                          { role: null },
                        )}
                      >
                        <td
                          style={{ textAlign: 'center' }}
                          onClick={(e) => e.stopPropagation()}
                        >
                          <input
                            type="checkbox"
                            checked={selectedIds.has(d.id)}
                            onChange={(e) => toggleSelect(d.id, e.target.checked)}
                            aria-label={`Select ${d.hostname || d.ip_address}`}
                          />
                        </td>
                        <td>
                          <strong>{d.hostname || d.ip_address}</strong>
                          {d.hostname && (
                            <>
                              <br />
                              <span style={{ opacity: 0.5, fontSize: '0.9em' }}>
                                {d.ip_address}
                              </span>
                            </>
                          )}
                        </td>
                        <td>
                          <code>{d.model || '-'}</code>
                        </td>
                        <td>{d.current_version || '-'}</td>
                        <td>
                          {(() => {
                            const bm = bootModeDisplay(live?.boot_mode ?? d.boot_mode);
                            return bm.badgeClass ? (
                              <span className={`badge ${bm.badgeClass}`} title={bm.title}>
                                {bm.label}
                              </span>
                            ) : (
                              <span style={{ opacity: 0.5 }} title={bm.title}>
                                {bm.label}
                              </span>
                            );
                          })()}
                        </td>
                        <td style={{ fontSize: '0.85em' }}>
                          {shortImageName(d.target_image)}
                        </td>
                        {tableColumns.map((p) => {
                          const key = `${p}_status` as const;
                          const status = (live?.[key] as string | undefined) ?? d[key];
                          return (
                            <td key={p} style={{ textAlign: 'center' }}>
                              {statusIcon(p === 'cpld' && d.cpld_applies === false ? 'skipped' : status)}
                            </td>
                          );
                        })}
                        <td>
                          {progress ? (
                            <TransferProgressBar p={progress} />
                          ) : errMsg ? (
                            <div style={{ ...WRAPPED_ERROR_STYLE, fontSize: '0.85em' }}>
                              {errMsg}
                            </div>
                          ) : (
                            <span style={{ opacity: 0.5 }}>
                              {devicePhaseText(d)}
                            </span>
                          )}
                          {isAwaitingCommit(d) && (
                            <HeldDevice
                              device={d}
                              now={now}
                              canAct={!readOnly && !isRunning}
                              busy={commit.isPending || readTimer.isPending}
                              onCommit={() => setCommitIds([d.id])}
                              onReadTimer={() => handleReadTimer(d.id)}
                            />
                          )}
                          {d.state_verdict && (
                            <button
                              type="button"
                              className="btn btn-sm btn-secondary"
                              style={{ marginTop: '0.35rem', marginLeft: isAwaitingCommit(d) ? '0.35rem' : 0 }}
                              onClick={(e) => {
                                e.stopPropagation();
                                setStateDevice(d);
                              }}
                            >
                              Before / after
                            </button>
                          )}
                          {d.state_override && (
                            <button
                              type="button"
                              className="btn btn-sm btn-secondary"
                              style={{ marginTop: '0.35rem', marginLeft: '0.35rem' }}
                              onClick={(e) => {
                                e.stopPropagation();
                                setAcceptDevice(d);
                              }}
                              disabled={readOnly || isRunning || acceptState.isPending}
                            >
                              Accept state
                            </button>
                          )}
                          {awaitingLogicReset && (
                            <button
                              type="button"
                              className="btn btn-sm btn-secondary"
                              style={{ marginTop: '0.35rem' }}
                              onClick={(e) => {
                                e.stopPropagation();
                                setLogicResetTarget(d);
                              }}
                              disabled={readOnly || isRunning || confirmLogicReset.isPending}
                            >
                              Confirm Logic Reset
                            </button>
                          )}
                          {d.logic_reset_confirmed_by && !awaitingLogicReset && (
                            <div style={{ opacity: 0.6, fontSize: '0.85em' }}>
                              Logic Reset confirmed by {d.logic_reset_confirmed_by}
                            </div>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            <div style={{ marginTop: '1rem' }}>
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: '0.5rem',
                  flexWrap: 'wrap',
                  marginBottom: '0.5rem',
                }}
              >
                <h4 style={{ margin: 0 }}>Live output</h4>
                <Badge tone={stream.tone} size="sm" live={stream.live} title={stream.title}>
                  {stream.label}
                </Badge>
                {liveLines.length > LIVE_TAIL_LINES && (
                  <button
                    type="button"
                    className="btn btn-sm btn-secondary"
                    style={{ marginLeft: 'auto' }}
                    onClick={() => setShowAllOutput((v) => !v)}
                  >
                    {showAllOutput
                      ? `Show latest ${LIVE_TAIL_LINES} only`
                      : `Show all ${liveLines.length} lines`}
                  </button>
                )}
              </div>
              {showAllOutput && liveDropped > 0 && (
                <div style={{ fontSize: '0.85em', color: 'var(--text-muted)', marginBottom: '0.5rem' }}>
                  Showing the last {LOG_BUFFER_CAP.toLocaleString()} lines; {liveDropped.toLocaleString()} earlier lines are not shown.
                </div>
              )}
              <pre
                style={{
                  background: 'var(--bg-secondary)',
                  padding: '1rem',
                  borderRadius: 8,
                  fontFamily: 'var(--font-mono)',
                  fontSize: '0.82rem',
                  whiteSpace: 'pre-wrap',
                  overflowWrap: 'anywhere',
                  lineHeight: 1.5,
                  margin: 0,
                }}
              >
                {liveLines.length === 0
                  ? wsState === 'connecting'
                    ? 'Connecting…'
                    : 'No events yet.'
                  : shownLines.join('\n')}
              </pre>
            </div>

            <div style={{ marginTop: '1rem' }}>
              <h4 style={{ margin: '0 0 0.5rem' }}>Operation history</h4>
              <OperationHistory operations={operations} />
            </div>
          </div>
        ) : null}
      </Modal>

      {phaseReq && (
        <PhaseConfirmModal
          campaignId={campaignId}
          phase={phaseReq.phase}
          schedule={phaseReq.schedule}
          selectedDeviceIds={Array.from(selectedIds)}
          explicitDeviceIds={phaseReq.explicitDeviceIds}
          devices={upsCampaign ? [] : devices}
          onClose={() => setPhaseReq(null)}
        />
      )}
      {deviceLog && (
        <DeviceUpgradeLogModal
          campaignId={campaignId}
          deviceId={deviceLog.deviceId}
          ip={deviceLog.ip}
          onClose={() => setDeviceLog(null)}
        />
      )}
      <ConfirmDialog
        isOpen={confirmCancelOpen}
        title={isScheduled ? 'Cancel scheduled reload' : 'Cancel running phase'}
        message={
          isScheduled
            ? sched
              ? `Cancel the reload scheduled for ${sched.absolute}? Devices will not reload until you schedule it again.`
              : 'Cancel the scheduled reload? Devices will not reload until you schedule it again.'
            : 'Cancel the running phase? Devices may be left in a partial state.'
        }
        confirmLabel={isScheduled ? 'Cancel reload' : 'Cancel phase'}
        cancelLabel={isScheduled ? 'Keep reload' : 'Keep running'}
        loading={cancel.isPending}
        onCancel={() => {
          if (!cancel.isPending) setConfirmCancelOpen(false);
        }}
        onConfirm={handleCancelConfirm}
      />
      <ConfirmDialog
        isOpen={confirmDeviceCancelOpen}
        title="Cancel activate on selected devices"
        message={`Mark ${selectedCount} selected device${
          selectedCount === 1 ? '' : 's'
        } cancelled for activate. Queued devices will be skipped; a reload command already sent to a device cannot be withdrawn.`}
        confirmLabel="Cancel selected"
        cancelLabel="Keep selected"
        loading={cancelDevices.isPending}
        onCancel={() => {
          if (!cancelDevices.isPending) setConfirmDeviceCancelOpen(false);
        }}
        onConfirm={handleDeviceCancelConfirm}
      />
      <ConfirmDialog
        isOpen={logicResetTarget !== null}
        title="Confirm Logic Reset"
        message={`Confirm that the manual Logic Reset was done on ${
          logicResetTarget?.hostname || logicResetTarget?.ip_address || 'this UPS'
        }, as the Smart-UPS Ultra firmware procedure requires. Transfer and Activate can then run on it. Your name is recorded in the campaign log.`}
        confirmLabel="Confirm Logic Reset"
        cancelLabel="Not yet"
        loading={confirmLogicReset.isPending}
        onCancel={() => {
          if (!confirmLogicReset.isPending) setLogicResetTarget(null);
        }}
        onConfirm={handleLogicResetConfirm}
      />
      <Modal
        isOpen={commitIds !== null}
        onClose={() => {
          if (!commit.isPending) closeCommit();
        }}
        title={commitTitle}
        size="small"
        footer={
          <>
            <button type="button" className="btn btn-secondary" onClick={closeCommit} disabled={commit.isPending}>
              Not yet
            </button>
            <button
              type="button"
              className={`btn ${commitPlan.needsOverride ? 'btn-danger' : 'btn-primary'}`}
              onClick={handleCommitConfirm}
              disabled={commit.isPending || commitPlan.ids.length === 0}
            >
              {commit.isPending ? (commitPlan.secondPeer ? 'Starting…' : 'Committing…') : commitTitle}
            </button>
          </>
        }
      >
        <div className="stack stack-sm">
          <div>
            {commitPlan.secondPeer ? 'Upgrade' : 'Commit'} {commitPlan.ids.length} device{commitPlan.ids.length === 1 ? '' : 's'}:{' '}
            {commitPlan.ids
              .map((id) => devices.find((d) => d.id === id))
              .map((d) => d?.hostname || d?.ip_address)
              .join(', ') || 'none are waiting any more'}
            .{' '}
            {commitPlan.secondPeer
              ? 'This installs the new version and reloads the switch. Hosts may lose connectivity if the first switch of the pair is not forwarding for them.'
              : 'Each is checked again first, then the new version is made permanent.'}
          </div>
          {commitPlan.failed.length > 0 && (
            <>
              <Callout tone="warning">
                {commitPlan.secondPeer ? 'The vPC pair is not healthy:' : 'The state comparison did not pass for:'}
                <ul style={{ margin: '0.25rem 0 0', paddingLeft: '1.25rem' }}>
                  {commitPlan.failed.map((f) => {
                    const d = devices.find((x) => x.id === f.id);
                    return (
                      <li key={f.id}>
                        {d?.hostname || d?.ip_address}: {f.reasons.join('; ') || 'the state was not compared'}
                      </li>
                    );
                  })}
                </ul>
              </Callout>
              <div className="form-group">
                <label htmlFor="commit-override-reason">
                  {commitPlan.secondPeer ? 'Reason for upgrading it anyway' : 'Reason for committing anyway'}
                </label>
                <textarea
                  id="commit-override-reason"
                  className="form-input"
                  rows={3}
                  maxLength={OVERRIDE_REASON_MAX}
                  value={overrideText}
                  onChange={(e) => setOverrideText(e.target.value)}
                  onBlur={() => setOverrideTouched(true)}
                  aria-invalid={overrideTouched && !!overrideError}
                />
                {overrideTouched && overrideError && (
                  <div style={{ color: 'var(--danger)', fontSize: '0.85em' }}>{overrideError}</div>
                )}
                <div style={{ color: 'var(--text-muted)', fontSize: '0.85em' }}>
                  Recorded in the campaign log and the audit log with your name.
                </div>
              </div>
            </>
          )}
        </div>
      </Modal>
      <Modal
        isOpen={acceptDevice !== null}
        onClose={() => {
          if (!acceptState.isPending) closeAccept();
        }}
        title="Accept state"
        size="small"
        footer={
          <>
            <button type="button" className="btn btn-secondary" onClick={closeAccept} disabled={acceptState.isPending}>
              Not yet
            </button>
            <button type="button" className="btn btn-danger" onClick={handleAcceptConfirm} disabled={acceptState.isPending}>
              {acceptState.isPending ? 'Starting…' : 'Accept state'}
            </button>
          </>
        }
      >
        <div className="stack stack-sm">
          <Callout tone="warning">
            The state comparison did not pass for {acceptDevice?.hostname || acceptDevice?.ip_address}:{' '}
            {stateReasons(acceptDevice?.state_reasons).join('; ') || 'the state was not compared'}
          </Callout>
          <div>
            Verify runs again. The device is marked verified if every other check passes, whatever the state comparison
            finds then.
          </div>
          <div className="form-group">
            <label htmlFor="accept-state-reason">Reason for accepting</label>
            <textarea
              id="accept-state-reason"
              rows={3}
              maxLength={OVERRIDE_REASON_MAX}
              value={acceptText}
              onChange={(e) => setAcceptText(e.target.value)}
              onBlur={() => setAcceptTouched(true)}
              aria-invalid={acceptTouched && !!acceptError}
            />
            {acceptTouched && acceptError && (
              <div style={{ color: 'var(--danger)', fontSize: '0.85em' }}>{acceptError}</div>
            )}
            <div style={{ color: 'var(--text-muted)', fontSize: '0.85em' }}>
              Recorded in the campaign log and the audit log with your name.
            </div>
          </div>
        </div>
      </Modal>
      <Modal
        isOpen={stateDevice !== null}
        onClose={() => setStateDevice(null)}
        title={`State before and after: ${stateDevice?.hostname || stateDevice?.ip_address || ''}`}
        size="large"
      >
        {stateDevice && <UpgradeStateSection campaignId={campaignId} deviceId={stateDevice.id} />}
      </Modal>
      <AlertDialog
        isOpen={alert !== null}
        title={alert?.title ?? ''}
        message={alert?.message ?? ''}
        variant="error"
        onClose={() => setAlert(null)}
      />
    </>
  );
}
