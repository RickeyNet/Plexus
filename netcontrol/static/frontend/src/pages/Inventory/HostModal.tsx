import { FormEvent, useId, useState } from 'react';

import { CustomDataError, toCustomDataError, useSaveObjectData } from '@/api/customData';
import { useHostStatuses } from '@/api/deviceModel';
import { useVlans, useVrfs } from '@/api/networkObjects';
import { Callout } from '@/components/Callout';
import { CustomDataSection } from '@/components/CustomDataSection';
import { DependsOnField } from '@/components/DependsOnField';
import { PolledByField } from '@/components/PolledByField';
import { FieldError } from '@/components/FieldError';
import { Modal } from '@/components/Modal';
import { MonitoringModeField } from '@/components/MonitoringModeField';
import { PollIntervalField } from '@/components/PollIntervalField';
import {
  type InventoryGroupFull,
  type InventoryHost,
  useAddHost,
  useSnmpProfiles,
  useTestHostSnmpProfile,
  useUpdateHost,
  groupLabel,
} from '@/api/inventory';
import {
  changedHostDeviceFields,
  type DeviceIdKey,
  type HostDeviceValues,
  idToSelect,
  initialHostDeviceValues,
  selectToId,
} from '@/lib/deviceModel';
import { DEFAULT_DEVICE_TYPE, DEVICE_TYPES } from '@/lib/deviceTypes';
import { hostNetworkBody } from '@/lib/networkObjects';
import { useObjectScope } from '@/lib/objectScope';
import {
  HARD_MIN_POLL_INTERVAL,
  parsePollInterval,
  pollIntervalText,
  pollIntervalToSend,
} from '@/lib/pollInterval';
import { INHERIT_MODE, monitoringModeToSend, parseMonitoringMode } from '@/lib/monitoringMode';
import { pickFieldErrors } from '@/lib/serverFieldErrors';
import { saveCustomDataDraft, useCustomDataDraft } from '@/lib/useCustomDataDraft';
import { useDependsOnDraft } from '@/lib/useDependsOnDraft';
import { usePolledByDraft } from '@/lib/usePolledByDraft';

import { type DeviceFieldErrors, DeviceModelFields } from './DeviceModelFields';
import {
  hostSnmpProfileToSend,
  isAwsInstanceId,
  type SnmpTestOutcome,
  snmpTestOutcome,
} from './helpers';
import { SnmpTestResultCard } from './SnmpTestResultCard';

interface HostFormErrors {
  hostname?: string;
  ip?: string;
  deviceType?: string;
  awsInstanceId?: string;
  vrf?: string;
  vlan?: string;
  pollInterval?: string;
  save?: string;
}

// Host fields the server names in a 422 (data validation rules) -> the form's error keys.
const HOST_FIELD_ERRORS: Record<string, keyof HostFormErrors> = {
  hostname: 'hostname',
  ip_address: 'ip',
  device_type: 'deviceType',
  aws_instance_id: 'awsInstanceId',
  vrf_name: 'vrf',
  vlan_id: 'vlan',
  poll_interval_seconds: 'pollInterval',
};

interface Props {
  /** When set, edit mode. When null, create mode (groupId required). */
  host: (InventoryHost & { group_id: number }) | null;
  groupId: number | null;
  groups: InventoryGroupFull[];
  onClose: () => void;
}

export function HostModal({ host, groupId, groups, onClose }: Props) {
  const formId = useId();
  const isEdit = host != null;
  const add = useAddHost();
  const update = useUpdateHost();
  const saveData = useSaveObjectData();
  const draft = useCustomDataDraft('host', isEdit ? { type: 'host', id: host.id } : null);
  // Manual "depends on" parents (host down root cause), saved after the host.
  const dependsOn = useDependsOnDraft('host', isEdit ? host.id : null);
  // Which remote poller polls the host (docs/remote-pollers.md), saved after the host.
  const polledBy = usePolledByDraft('host', isEdit ? host.id : null);
  // Set once the host itself is saved; a retry after a failed custom-data
  // save then sends only the custom data.
  const [savedId, setSavedId] = useState<number | null>(null);

  const [hostname, setHostname] = useState(host?.hostname ?? '');
  const [ipAddress, setIpAddress] = useState(host?.ip_address ?? '');
  const [deviceType, setDeviceType] = useState(
    host?.device_type ?? DEFAULT_DEVICE_TYPE,
  );
  // A limited account moves a host only into a group it may change.
  const groupChoices = useObjectScope().writableGroups(groups);
  const [selectedGroupId, setSelectedGroupId] = useState<number>(
    host?.group_id ?? groupId ?? groupChoices[0]?.id ?? 0,
  );
  const [awsInstanceId, setAwsInstanceId] = useState(
    host?.aws_instance_id ?? '',
  );
  // Rows of the all-groups listing do not carry the VRF / VLAN: those start
  // empty and are only sent when typed, so an edit never clears them.
  const [vrfName, setVrfName] = useState(host?.vrf_name ?? '');
  const [vlanId, setVlanId] = useState(host?.vlan_id ?? '');
  // '' = the host uses its group's profile.
  const savedSnmpProfileId = host?.snmp_profile_id ?? '';
  const [snmpProfileId, setSnmpProfileId] = useState(savedSnmpProfileId);
  // '' = the host uses its group's poll interval (else the global one).
  const [pollText, setPollText] = useState(pollIntervalText(host?.poll_interval_seconds));
  // '' (INHERIT_MODE) = the host uses its group's monitoring mode.
  const [modeText, setModeText] = useState<string>(host?.monitoring_mode ?? INHERIT_MODE);
  const modeGroup = groups.find((g) => g.id === selectedGroupId);
  const shownMode = parseMonitoringMode(modeText) ?? modeGroup?.monitoring_mode ?? 'full';
  const profilesQ = useSnmpProfiles();
  const testSnmp = useTestHostSnmpProfile();
  const [snmpTest, setSnmpTest] = useState<SnmpTestOutcome | null>(null);
  // The test runs the saved profile, so an unsaved choice would test the wrong one.
  const snmpUnsaved = snmpProfileId !== savedSnmpProfileId;
  const runSnmpTest = () => {
    if (!host) return;
    setSnmpTest(null);
    testSnmp.mutate(
      { hostId: host.id },
      {
        onSuccess: (r) => setSnmpTest(snmpTestOutcome(r)),
        onError: (err) =>
          setSnmpTest({ ok: false, error: `The test did not run: ${err.message} Try again.` }),
      },
    );
  };
  const vrfsQ = useVrfs();
  const vlansQ = useVlans();
  const [errors, setErrors] = useState<HostFormErrors>({});
  // Device model values: what the user changed on top of the host's own (a
  // new host starts on the default lifecycle status). Only changed keys are
  // sent, so saving does not lock a value discovery set.
  const statusesQ = useHostStatuses();
  const defaultStatusId = statusesQ.data?.find((s) => s.is_default)?.id ?? null;
  const deviceInitial = initialHostDeviceValues(host, defaultStatusId);
  const [deviceEdits, setDeviceEdits] = useState<Partial<HostDeviceValues>>({});
  const device: HostDeviceValues = { ...deviceInitial, ...deviceEdits };
  const [deviceErrors, setDeviceErrors] = useState<DeviceFieldErrors>({});
  const editDevice = (key: DeviceIdKey | 'location_detail', value: number | string | null) => {
    setDeviceEdits((prev) => ({ ...prev, [key]: value }));
    setDeviceErrors((prev) => ({ ...prev, [key]: undefined }));
  };

  const isPending = add.isPending || update.isPending || saveData.isPending;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const h = hostname.trim();
    const ip = ipAddress.trim();
    const instanceId = awsInstanceId.trim();
    const next: typeof errors = {};
    if (!h) next.hostname = 'Hostname is required.';
    if (!ip) next.ip = 'IP address is required.';
    if (instanceId && !isAwsInstanceId(instanceId)) {
      next.awsInstanceId = 'AWS instance ID must look like i-0123456789abcdef0.';
    }
    // The server checks the minimum interval set in Settings > Monitoring.
    const poll = parsePollInterval(pollText, HARD_MIN_POLL_INTERVAL);
    if (poll.error) next.pollInterval = poll.error;
    setErrors(next);
    if (next.hostname || next.ip || next.awsInstanceId || next.pollInterval) return;
    const pollToSend = pollIntervalToSend(host?.poll_interval_seconds, poll.value, isEdit);
    const modeToSend = monitoringModeToSend(host?.monitoring_mode, parseMonitoringMode(modeText), isEdit);
    const deviceFields = changedHostDeviceFields(deviceInitial, device);
    const network = hostNetworkBody(
      isEdit && host ? { vrf_name: host.vrf_name, vlan_id: host.vlan_id } : null,
      vrfName,
      vlanId,
    );
    const snmpProfileToSend = hostSnmpProfileToSend(savedSnmpProfileId, snmpProfileId, isEdit);
    const withData = draft.ready && (draft.dirty || (!isEdit && draft.hasData));
    if (withData && Object.keys(draft.checkRequired()).length > 0) return;
    let hostId = savedId;
    try {
      if (hostId !== null) {
        // Saved on an earlier try; only the custom data is left.
      } else if (isEdit && host) {
        await update.mutateAsync({
          hostId: host.id,
          hostname: h,
          ip_address: ip,
          device_type: deviceType,
          group_id: selectedGroupId,
          aws_instance_id: instanceId,
          snmp_profile_id: snmpProfileToSend,
          poll_interval_seconds: pollToSend,
          monitoring_mode: modeToSend,
          device: deviceFields,
          network,
        });
        hostId = host.id;
      } else if (groupId != null) {
        const created = await add.mutateAsync({
          groupId,
          hostname: h,
          ip_address: ip,
          device_type: deviceType,
          aws_instance_id: instanceId,
          snmp_profile_id: snmpProfileToSend,
          ...(pollToSend != null ? { poll_interval_seconds: pollToSend } : {}),
          ...(modeToSend != null ? { monitoring_mode: modeToSend } : {}),
          device: deviceFields,
          network,
        });
        hostId = created.id;
      }
    } catch (err) {
      // A 400 names the device model values the server rejected (an id that no longer exists);
      // a 422 the host values a data validation rule refused.
      const failure = toCustomDataError(err);
      if (failure instanceof CustomDataError && Object.keys(failure.fields).length > 0) {
        const { picked, rest } = pickFieldErrors(failure.fields, HOST_FIELD_ERRORS);
        setDeviceErrors(rest as DeviceFieldErrors);
        setErrors({ ...picked, save: `The host was not saved: ${failure.message} Fix the marked fields and save again.` });
      } else {
        setErrors({ save: (err as Error).message });
      }
      return;
    }
    if (hostId === null) {
      onClose();
      return;
    }
    setSavedId(hostId);
    if (dependsOn.dirty) {
      const failure = await dependsOn.save(hostId);
      if (failure) {
        setErrors({ save: `The host was saved, but not what it depends on: ${failure}` });
        return;
      }
    }
    if (polledBy.dirty) {
      const failure = await polledBy.save(hostId);
      if (failure) {
        setErrors({ save: `The host was saved, but not which poller polls it: ${failure}` });
        return;
      }
    }
    if (withData) {
      const failure = await saveCustomDataDraft(saveData, draft, { type: 'host', id: hostId });
      if (failure) {
        setErrors({ save: `The host was saved, but its tags and custom fields were not: ${failure} Fix them and save again.` });
        return;
      }
    }
    onClose();
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={isEdit ? 'Edit Host' : 'Add Host'}
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={isPending}>
            {isPending ? 'Saving…' : isEdit ? 'Save' : 'Add Host'}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={submit}>
        {errors.save && <Callout tone="danger">{errors.save}</Callout>}
        {/* Once the host is saved only its custom data can still change here. */}
        <fieldset disabled={savedId !== null} className="fieldset-plain">
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-hostname`}>Hostname</label>
            <input
              id={`${formId}-hostname`}
              className="form-input"
              value={hostname}
              onChange={(e) => {
                setHostname(e.target.value);
                setErrors((prev) => ({ ...prev, hostname: undefined }));
              }}
              required
              autoFocus
              aria-invalid={!!errors.hostname}
            />
            <FieldError>{errors.hostname}</FieldError>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-ip`}>IP Address</label>
            <input
              id={`${formId}-ip`}
              className="form-input"
              value={ipAddress}
              onChange={(e) => {
                setIpAddress(e.target.value);
                setErrors((prev) => ({ ...prev, ip: undefined }));
              }}
              required
              aria-invalid={!!errors.ip}
            />
            <FieldError>{errors.ip}</FieldError>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-device-type`}>Platform</label>
            <select
              id={`${formId}-device-type`}
              className="form-select"
              value={deviceType ?? DEFAULT_DEVICE_TYPE}
              onChange={(e) => {
                setDeviceType(e.target.value);
                setErrors((prev) => ({ ...prev, deviceType: undefined }));
              }}
              aria-describedby={`${formId}-device-type-help`}
              aria-invalid={!!errors.deviceType}
            >
              {DEVICE_TYPES.map((t) => (
                <option key={t.value} value={t.value}>
                  {t.label}
                </option>
              ))}
            </select>
            <div className="form-help" id={`${formId}-device-type-help`}>
              The driver Plexus uses to connect to the host.
            </div>
            <FieldError>{errors.deviceType}</FieldError>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-aws-instance`}>AWS instance ID</label>
            <input
              id={`${formId}-aws-instance`}
              className="form-input"
              value={awsInstanceId}
              onChange={(e) => {
                setAwsInstanceId(e.target.value);
                setErrors((prev) => ({ ...prev, awsInstanceId: undefined }));
              }}
              placeholder="i-0123456789abcdef0"
              spellCheck={false}
              autoComplete="off"
              aria-invalid={!!errors.awsInstanceId}
            />
            <FieldError>{errors.awsInstanceId}</FieldError>
            <div
              className="text-muted"
              style={{ fontSize: '0.78rem', marginTop: '0.25rem' }}
            >
              Optional. Pins this host to an EC2 instance on the Topology map
              when its IP is not one of the instance&apos;s addresses.
            </div>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-vrf`}>VRF</label>
            <input
              id={`${formId}-vrf`}
              className="form-input"
              value={vrfName}
              onChange={(e) => {
                setVrfName(e.target.value);
                setErrors((prev) => ({ ...prev, vrf: undefined }));
              }}
              list={`${formId}-vrf-options`}
              spellCheck={false}
              autoComplete="off"
              aria-describedby={`${formId}-vrf-help`}
              aria-invalid={!!errors.vrf}
            />
            <datalist id={`${formId}-vrf-options`}>
              {(vrfsQ.data ?? []).map((v) => (
                <option key={v.id} value={v.name} />
              ))}
            </datalist>
            <div className="form-help" id={`${formId}-vrf-help`}>
              Optional. The VRF the host&apos;s address is in; empty is the global VRF.
            </div>
            <FieldError>{errors.vrf}</FieldError>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-vlan`}>VLAN ID</label>
            <input
              id={`${formId}-vlan`}
              className="form-input"
              value={vlanId}
              onChange={(e) => {
                setVlanId(e.target.value);
                setErrors((prev) => ({ ...prev, vlan: undefined }));
              }}
              list={`${formId}-vlan-options`}
              inputMode="numeric"
              autoComplete="off"
              aria-invalid={!!errors.vlan}
            />
            <datalist id={`${formId}-vlan-options`}>
              {(vlansQ.data ?? []).map((v) => (
                <option key={v.id} value={String(v.vid)}>
                  {[v.name, v.site?.name].filter(Boolean).join(' · ')}
                </option>
              ))}
            </datalist>
            <FieldError>{errors.vlan}</FieldError>
          </div>
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-snmp-profile`}>SNMP profile</label>
            <select
              id={`${formId}-snmp-profile`}
              className="form-select"
              value={snmpProfileId}
              onChange={(e) => {
                setSnmpProfileId(e.target.value);
                setSnmpTest(null);
              }}
              aria-describedby={`${formId}-snmp-profile-help`}
            >
              <option value="">Use the group&apos;s profile</option>
              {(profilesQ.data ?? []).map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
            <div className="form-help" id={`${formId}-snmp-profile-help`}>
              A profile set here overrides the group&apos;s for this host&apos;s monitoring, topology and
              MAC/ARP collection.
            </div>
            {isEdit && (
              <div style={{ marginTop: 'var(--space-2)' }}>
                <button
                  type="button"
                  className="btn btn-sm btn-secondary"
                  onClick={runSnmpTest}
                  disabled={snmpUnsaved || testSnmp.isPending}
                  aria-describedby={snmpUnsaved ? `${formId}-snmp-test-hint` : undefined}
                >
                  {testSnmp.isPending ? 'Testing…' : 'Test SNMP'}
                </button>
                {snmpUnsaved && (
                  <div className="form-help" id={`${formId}-snmp-test-hint`}>
                    Save the host first: the test uses its saved profile.
                  </div>
                )}
                {snmpTest && (
                  <div style={{ marginTop: 'var(--space-2)' }} role="status">
                    <SnmpTestResultCard outcome={snmpTest} />
                  </div>
                )}
              </div>
            )}
          </div>
          <PollIntervalField
            id={`${formId}-poll-interval`}
            value={pollText}
            onChange={(text) => {
              setPollText(text);
              setErrors((prev) => ({ ...prev, pollInterval: undefined }));
            }}
            onBlur={() =>
              setErrors((prev) => ({
                ...prev,
                pollInterval: parsePollInterval(pollText, HARD_MIN_POLL_INTERVAL).error ?? undefined,
              }))
            }
            error={errors.pollInterval}
            inherits="the group's interval, else the global one"
          />
          <MonitoringModeField
            id={`${formId}-monitoring-mode`}
            kind="host"
            value={modeText}
            onChange={setModeText}
            groupMode={modeGroup?.monitoring_mode ?? null}
            noSourceLink={shownMode === 'source' && !host?.source_linked}
          />
          {host?.monitoring_mode_source === 'kind' && (
            <div className="form-help">
              This device is not monitored: its kind is left out under Monitoring &gt; Configure &gt; Not monitored. The
              mode here applies once that choice is turned off.
            </div>
          )}
          {isEdit && (
            <div className="form-group">
              <label className="form-label" htmlFor={`${formId}-group`}>Group</label>
              <select
                id={`${formId}-group`}
                className="form-select"
                value={String(selectedGroupId)}
                onChange={(e) => setSelectedGroupId(Number(e.target.value))}
              >
                {groupChoices.map((g) => (
                  <option key={g.id} value={g.id}>
                    {groupLabel(g)}
                  </option>
                ))}
              </select>
            </div>
          )}
          <DependsOnField
            id={`${formId}-depends-on`}
            selfId={host?.id ?? null}
            value={dependsOn.value}
            onChange={dependsOn.setValue}
            savedRows={dependsOn.savedRows}
            groupParents={dependsOn.groupParents}
            help="Optional. Hosts this one is reached through (a WAN router, a firewall) when no CDP / LLDP link shows it. When they are all down, this host is reported unreachable behind them, without a page of its own. Empty uses the group's."
          />
          {polledBy.visible && (
            <PolledByField
              id={`${formId}-polled-by`}
              kind="host"
              value={polledBy.value}
              onChange={polledBy.setValue}
              choices={polledBy.choices}
              canEdit={polledBy.canEdit}
              groupPollerId={polledBy.groupPollerId}
            />
          )}
          <section className="custom-data-section">
            <h4 className="custom-data-section-title">Device</h4>
            <DeviceModelFields
              idPrefix={formId}
              ids={{
                device_type_id: idToSelect(device.device_type_id),
                role_id: idToSelect(device.role_id),
                lifecycle_status_id: idToSelect(device.lifecycle_status_id),
                site_id: idToSelect(device.site_id),
                tenant_id: idToSelect(device.tenant_id),
              }}
              onIdChange={(key, value) => editDevice(key, selectToId(value))}
              location={device.location_detail}
              onLocationChange={(value) => editDevice('location_detail', value ?? '')}
              errors={deviceErrors}
            />
          </section>
        </fieldset>
        <CustomDataSection objectType="host" draft={draft} canCreateTags />
      </form>
    </Modal>
  );
}
