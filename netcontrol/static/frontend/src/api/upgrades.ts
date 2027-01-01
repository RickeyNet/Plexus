import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { ApiError, apiRequest, getCsrfToken } from './client';
import { invalidateHostFacts } from './inventory';
import type { DesignCheckChange, DesignCheckRule, StateCapture, StateHostDiff } from './stateCaptures';

/**
 * Refetches what a campaign websocket event says the server changed.
 * `campaign_complete`: the campaign and the campaign list (final device
 * statuses, running flags cleared). `inventory_updated`: a verified
 * device's version reached its inventory host, so the Inventory page, the
 * map and the software tracker and its alerts follow. Returns whether the
 * event was one of these.
 */
export function applyCampaignCacheEvent(
  qc: ReturnType<typeof useQueryClient>,
  campaignId: number,
  eventType: string | undefined,
): boolean {
  if (eventType === 'campaign_complete') {
    qc.invalidateQueries({ queryKey: ['upgrade-campaign', campaignId] });
    qc.invalidateQueries({ queryKey: ['upgrade-campaigns'] });
    return true;
  }
  if (eventType === 'inventory_updated') {
    invalidateHostFacts(qc);
    return true;
  }
  return false;
}

export interface ConfigBackup {
  filename: string;
  size: number;
  modified: string | null;
}

export function useUpgradeBackups() {
  return useQuery({
    queryKey: ['upgrade-backups'],
    queryFn: ({ signal }) => apiRequest<ConfigBackup[]>('/upgrades/backups', { signal }),
  });
}

export function useDeleteUpgradeBackup() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (filename: string) =>
      apiRequest<{ ok: boolean }>(
        `/upgrades/backups/${encodeURIComponent(filename)}`,
        { method: 'DELETE' },
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['upgrade-backups'] });
    },
  });
}

// Backup downloads stream a file response, so consumers should navigate
// directly to this URL rather than fetching it through apiRequest. The
// browser will follow the session cookie and let the user save the file.
export function upgradeBackupDownloadUrl(filename: string): string {
  return `/api/upgrades/backups/${encodeURIComponent(filename)}`;
}

export interface UpgradeImage {
  id: number;
  filename: string;
  original_name?: string | null;
  file_size: number;
  md5_hash: string;
  model_pattern: string;
  version: string;
  platform: string;
  notes: string;
  uploaded_by?: string | null;
  created_at?: string | null;
}

export interface UpgradeImageUpdate {
  model_pattern?: string;
  version?: string;
  platform?: string;
  notes?: string;
}

export interface UploadImageResult {
  id: number;
  filename: string;
  file_size: number;
  md5_hash: string;
  version: string;
  model_pattern: string;
  // 'apc_ups' for APC Smart-UPS firmware (model_pattern is then the UPS ID).
  platform?: string;
}

export interface UpgradeDeviceSupport {
  steps: string[];
  image_platform: string;
  // Why the type cannot be upgraded; empty when it can.
  refusal: string;
}

export interface UpgradeDeviceTypes {
  default_device_type: string;
  device_types: Record<string, UpgradeDeviceSupport>;
}

export function useUpgradeDeviceTypes() {
  return useQuery({
    queryKey: ['upgrade-device-types'],
    queryFn: ({ signal }) => apiRequest<UpgradeDeviceTypes>('/upgrades/device-types', { signal }),
    staleTime: Infinity,
  });
}

export function useUpgradeImages() {
  return useQuery({
    queryKey: ['upgrade-images'],
    queryFn: ({ signal }) => apiRequest<UpgradeImage[]>('/upgrades/images', { signal }),
  });
}

export function uploadUpgradeImage(
  file: File,
  onProgress?: (percent: number) => void,
): Promise<UploadImageResult> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/upgrades/images');
    xhr.withCredentials = true;
    xhr.setRequestHeader('Accept', 'application/json');
    const token = getCsrfToken();
    if (token) {
      xhr.setRequestHeader('X-CSRF-Token', token);
    }

    if (onProgress) {
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) {
          onProgress(Math.round((event.loaded / event.total) * 100));
        }
      };
    }

    xhr.onload = () => {
      const text = xhr.responseText;
      let parsed: unknown = text;
      if (text) {
        try {
          parsed = JSON.parse(text);
        } catch {
          parsed = text;
        }
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(parsed as UploadImageResult);
        return;
      }
      const detail =
        parsed && typeof parsed === 'object' && 'detail' in parsed
          ? String((parsed as { detail: unknown }).detail)
          : xhr.statusText;
      reject(new ApiError(xhr.status, parsed, `${xhr.status} ${detail}`));
    };

    xhr.onerror = () => reject(new Error('Network error during upload'));
    xhr.onabort = () => reject(new Error('Upload cancelled'));

    const fd = new FormData();
    fd.append('file', file);
    xhr.send(fd);
  });
}

export function useUploadUpgradeImage() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      file,
      onProgress,
    }: {
      file: File;
      onProgress?: (percent: number) => void;
    }) => uploadUpgradeImage(file, onProgress),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['upgrade-images'] });
    },
  });
}

export function useUpdateUpgradeImage() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: number; body: UpgradeImageUpdate }) =>
      apiRequest<{ ok: boolean }>(`/upgrades/images/${id}`, {
        method: 'PATCH',
        body,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['upgrade-images'] });
    },
  });
}

export function useDeleteUpgradeImage() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest<{ ok: boolean }>(`/upgrades/images/${id}`, {
        method: 'DELETE',
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['upgrade-images'] });
    },
  });
}

// ── Campaigns ──────────────────────────────────────────────────────────────

export type UpgradePhase =
  | 'prestage'
  | 'transfer'
  | 'activate'
  | 'verify'
  | 'verify_prestage'
  | 'cpld'
  | 'epld';

export interface UpgradeCampaignSummary {
  id: number;
  name: string;
  description: string;
  status: string;
  device_count: number;
  devices_completed: number;
  devices_failed: number;
  is_actively_running: boolean;
  created_at?: string | null;
  created_by?: string | null;
  /** False when the caller may only watch: changing and running a campaign is for its creator and admins. */
  can_manage?: boolean;
  scheduled_at?: string | null;
}

export interface UpgradeDevice {
  id: number;
  campaign_id: number;
  host_id: number | null;
  ip_address: string;
  hostname?: string | null;
  model?: string | null;
  current_version?: string | null;
  target_image?: string | null;
  phase?: string | null;
  // 'install' | 'bundle' as read from the switch; '' when not read yet.
  boot_mode?: string | null;
  // Members that reload together, as last read from a classic Cisco IOS
  // device (1 for a single one); 0 when not read or on another platform.
  stack_members?: number | null;
  prestage_status?: string | null;
  transfer_status?: string | null;
  activate_status?: string | null;
  verify_status?: string | null;
  // Firmware (CPLD) phase: 'skipped' when it does not apply to the device,
  // 'manual' when the switchover is left to the operator.
  cpld_status?: string | null;
  // False when the CPLD step does not apply to the device; absent from
  // older servers.
  cpld_applies?: boolean | null;
  // Upgrade EPLD step (NX-OS): 'held' while it waits for the vPC pair.
  epld_status?: string | null;
  // The campaign steps this device's type supports.
  upgrade_steps?: string[];
  error_message?: string | null;
  // APC Smart-UPS devices: the UPS ID read from the NMC, and who confirmed
  // the manual Logic Reset a Smart-UPS Ultra (UPS ID 1226/1227) needs.
  ups_id?: string | null;
  logic_reset_confirmed_by?: string | null;
  logic_reset_confirmed_at?: string | null;
  // Hold before commit: the timer text kept when no deadline is known.
  phase_detail?: string | null;
  // 'passed', or anything else when the before/after comparison did not pass.
  state_verdict?: string | null;
  // Why it did not pass: a list, or JSON text of one.
  state_reasons?: string[] | string | null;
  // When the held switch rolls back on its own, and when the device was held.
  commit_deadline?: string | null;
  held_at?: string | null;
  // 'waiting': a vPC pair's second switch, not upgraded until someone confirms.
  pair_state?: string | null;
  commit_override_by?: string | null;
  commit_override_reason?: string | null;
  // A failed comparison that Verify with a reason may accept (no Commit).
  state_override?: boolean;
}

export interface UpgradeOperation {
  id: number;
  campaign_id: number;
  phase: UpgradePhase | string;
  status: string;
  requested_by?: string | null;
  device_count: number;
  succeeded: number;
  failed: number;
  cancelled: number;
  scheduled_at?: string | null;
  started_at?: string | null;
  completed_at?: string | null;
  error_message?: string | null;
  created_at?: string | null;
}

export interface UpgradeCampaign extends UpgradeCampaignSummary {
  image_map: Record<string, string> | string;
  options: Record<string, unknown> | string;
  devices: UpgradeDevice[];
  operations?: UpgradeOperation[];
}

export interface UpgradeCampaignOptions {
  skip_backup?: boolean;
  skip_md5?: boolean;
  // AOS-CX: upload the image without checking the switch's certificate.
  skip_tls_verify?: boolean;
  // AOS-CX: let the reload update parts that cannot recover from a cut-off update.
  allow_unsafe_updates?: boolean;
  skip_health_check?: boolean;
  // Wait for an operator's Commit after the reload and every check pass.
  hold_before_commit?: boolean;
  // Run the design checks covering each device before and after its reload.
  design_checks?: DesignCheckRule;
  // In-service upgrade: IOS-XE dual-sup chassis / SVL (install activate issu),
  // NX-OS where the switch's own impact check allows it (non-disruptive).
  issu?: boolean;
  // NX-OS: leave the EPLD images as they are (install all ... skip-epld).
  skip_epld?: boolean;
  // NX-OS up to 10.5(2): model pattern -> the EPLD image Upgrade EPLD installs.
  epld_image_map?: Record<string, string>;
  // Run install commit first when the running version was activated but
  // never committed (IOS-XE install mode); otherwise activate is refused.
  commit_pending_install?: boolean;
  // Explicit override: a standby that is not STANDBY HOT (Transfer, plain
  // Activate) and a module that is not ok before Activate become warnings.
  // skip_health_check does not do this.
  allow_degraded_chassis?: boolean;
  // Netgear M4300: the tftp:// server and folder the switch copies the image from.
  image_server_url?: string;
  // Netgear M4300: the operator checked that sign-in passwords survive the upgrade.
  accept_password_reset?: boolean;
  parallel?: number;
  retries?: number;
}

export interface UpgradeCampaignInput {
  name: string;
  description: string;
  image_map: Record<string, string>;
  // null = run with the configured service credential.
  credential_id: number | null;
  host_ids: number[];
  ad_hoc_ips: string[];
  options: UpgradeCampaignOptions;
}

export interface ExecutePhasePayload {
  phase: UpgradePhase;
  device_ids?: number[];
  scheduled_at?: string | null;
  // Verify of listed devices: accepts their failed state comparison.
  override_reason?: string;
}

export interface CancelUpgradeDevicesPayload {
  phase?: UpgradePhase;
  device_ids: number[];
}

export function useUpgradeCampaigns() {
  return useQuery({
    queryKey: ['upgrade-campaigns'],
    queryFn: ({ signal }) => apiRequest<UpgradeCampaignSummary[]>('/upgrades/campaigns', { signal }),
  });
}

export function useUpgradeCampaign(id: number | null) {
  return useQuery({
    queryKey: ['upgrade-campaign', id],
    queryFn: ({ signal }) => apiRequest<UpgradeCampaign>(`/upgrades/campaigns/${id}`, { signal }),
    enabled: id !== null,
  });
}

export function useCreateUpgradeCampaign() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: UpgradeCampaignInput) =>
      apiRequest<{ id: number; devices_added: number }>('/upgrades/campaigns', {
        method: 'POST',
        body,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['upgrade-campaigns'] });
    },
  });
}

export function useUpdateUpgradeCampaign() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: number; body: UpgradeCampaignInput }) =>
      apiRequest<{ ok: boolean; total_devices: number; devices_added: number }>(
        `/upgrades/campaigns/${id}`,
        { method: 'PATCH', body },
      ),
    onSuccess: (_data, vars) => {
      qc.invalidateQueries({ queryKey: ['upgrade-campaigns'] });
      qc.invalidateQueries({ queryKey: ['upgrade-campaign', vars.id] });
    },
  });
}

export function useDeleteUpgradeCampaign() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest<{ ok: boolean }>(`/upgrades/campaigns/${id}`, {
        method: 'DELETE',
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['upgrade-campaigns'] });
    },
  });
}

export function useExecuteUpgradePhase() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      campaignId,
      payload,
    }: {
      campaignId: number;
      payload: ExecutePhasePayload;
    }) =>
      apiRequest<{
        ok: boolean;
        phase: string;
        device_count: number;
        scheduled: boolean;
        scheduled_at: string | null;
      }>(`/upgrades/campaigns/${campaignId}/execute`, {
        method: 'POST',
        body: payload,
      }),
    onSuccess: (_data, vars) => {
      qc.invalidateQueries({ queryKey: ['upgrade-campaigns'] });
      qc.invalidateQueries({
        queryKey: ['upgrade-campaign', vars.campaignId],
      });
    },
  });
}

export function useCancelUpgradeCampaign() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (campaignId: number) =>
      apiRequest<{ ok: boolean }>(
        `/upgrades/campaigns/${campaignId}/cancel`,
        { method: 'POST' },
      ),
    onSuccess: (_data, campaignId) => {
      qc.invalidateQueries({ queryKey: ['upgrade-campaigns'] });
      qc.invalidateQueries({ queryKey: ['upgrade-campaign', campaignId] });
    },
  });
}

export function useCancelUpgradeDevices() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      campaignId,
      payload,
    }: {
      campaignId: number;
      payload: CancelUpgradeDevicesPayload;
    }) =>
      apiRequest<{
        ok: boolean;
        phase: string;
        cancelled: number;
        skipped_completed: number;
      }>(`/upgrades/campaigns/${campaignId}/devices/cancel`, {
        method: 'POST',
        body: payload,
      }),
    onSuccess: (_data, vars) => {
      qc.invalidateQueries({ queryKey: ['upgrade-campaigns'] });
      qc.invalidateQueries({
        queryKey: ['upgrade-campaign', vars.campaignId],
      });
    },
  });
}

// Commit the devices Activate held. No ids: every device that waits. A device
// whose comparison did not pass needs a typed override reason.
export function useCommitUpgradeDevices() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      campaignId,
      deviceIds,
      overrideReason,
    }: {
      campaignId: number;
      deviceIds: number[];
      overrideReason?: string;
    }) =>
      apiRequest<{ ok: boolean; phase: string; device_count: number; skipped: number[] }>(
        `/upgrades/campaigns/${campaignId}/commit`,
        {
          method: 'POST',
          body: { device_ids: deviceIds, override_reason: overrideReason?.trim() || null },
        },
      ),
    onSuccess: (_data, vars) => {
      qc.invalidateQueries({ queryKey: ['upgrade-campaigns'] });
      qc.invalidateQueries({ queryKey: ['upgrade-campaign', vars.campaignId] });
      qc.invalidateQueries({ queryKey: ['upgrade-device-state', vars.campaignId] });
    },
  });
}

// Read the held switch's auto-abort timer again; nothing changes on the switch.
export function useReadUpgradeInstallState() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ campaignId, deviceId }: { campaignId: number; deviceId: number }) =>
      apiRequest<{ commit_deadline: string | null; phase_detail?: string | null }>(
        `/upgrades/campaigns/${campaignId}/devices/${deviceId}/install-state`,
        { method: 'POST' },
      ),
    onSuccess: (_data, vars) => {
      qc.invalidateQueries({ queryKey: ['upgrade-campaign', vars.campaignId] });
      qc.invalidateQueries({ queryKey: ['upgrade-device-state', vars.campaignId, vars.deviceId] });
    },
  });
}

/** A device's state before and after the reload, compared. */
export interface UpgradeDeviceState {
  before: StateCapture | null;
  after: StateCapture | null;
  hosts: StateHostDiff[];
  verdict: string;
  reasons: string[];
  commit_deadline: string | null;
  override: { by: string; reason: string } | null;
  /** What the design checks covering the device said before and after (null: not compared). */
  design_checks?: DesignCheckChange | null;
  /** Config Backups records taken with the two captures (null: none). */
  before_backup_id: number | null;
  after_backup_id: number | null;
}

export function useUpgradeDeviceState(campaignId: number, deviceId: number, enabled: boolean) {
  return useQuery<UpgradeDeviceState>({
    queryKey: ['upgrade-device-state', campaignId, deviceId],
    queryFn: ({ signal }) =>
      apiRequest(`/upgrades/campaigns/${campaignId}/devices/${deviceId}/state`, { signal }),
    enabled,
  });
}

// Record that the manual Logic Reset was done on a Smart-UPS Ultra device,
// so Transfer and Activate may run on it.
export function useConfirmUpgradeLogicReset() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ campaignId, deviceId }: { campaignId: number; deviceId: number }) =>
      apiRequest<{ ok: boolean; confirmed_by: string; confirmed_at: string }>(
        `/upgrades/campaigns/${campaignId}/devices/${deviceId}/logic-reset-confirm`,
        { method: 'POST' },
      ),
    onSuccess: (_data, vars) => {
      qc.invalidateQueries({ queryKey: ['upgrade-campaign', vars.campaignId] });
    },
  });
}

export interface UpgradeEvent {
  id: number;
  campaign_id: number;
  device_id: number | null;
  level: string;
  message: string;
  host?: string;
  timestamp: string;
}

export function useUpgradeDeviceEvents(
  campaignId: number | null,
  deviceId: number | null,
) {
  return useQuery({
    queryKey: ['upgrade-events', campaignId, deviceId],
    queryFn: ({ signal }) =>
      apiRequest<UpgradeEvent[]>(
        `/upgrades/campaigns/${campaignId}/events?device_id=${deviceId}`,
        { signal },
      ),
    enabled: campaignId !== null && deviceId !== null,
  });
}
