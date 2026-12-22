import { useId, useState } from 'react';

import { useMacTrackingSchedule, useUpdateMacTrackingSchedule } from '@/api/endpointTracking';
import { groupLabel } from '@/api/inventory';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { DataTable } from '@/components/DataTable';
import { DeleteButton } from '@/components/DeleteButton';
import { useDialogs } from '@/components/DialogProvider-context';
import {
  useDeleteStpRootPolicy,
  useInventoryGroupsList,
  useRunStpDiscovery,
  useRunTopologyDiscovery,
  useStpDiscoveryConfig,
  useStpRootPolicies,
  useTopologyDiscoveryConfig,
  useUpdateStpDiscoveryConfig,
  useUpdateTopologyDiscoveryConfig,
  useUpsertStpRootPolicy,
} from '@/api/settings';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { chosenOrFirst } from '@/lib/selection';
import { usePendingKeys } from '@/lib/usePendingKeys';

import { DiscoveryCrawlFinds, DiscoveryCrawlSettings } from './DiscoveryCrawlSection';
import { CheckboxField, FormRow, NumberField, SettingList, TextField } from './FormFields';
import { SaveBar } from './SaveBar';
import { SectionCard } from './SectionCard';
import { FormStatus, StatusLine } from './StatusLine';
import { useReportUnsaved } from './unsaved-context';
import { useSavedDraft } from './useSavedDraft';

function TopologyDiscoverySection() {
  const query = useTopologyDiscoveryConfig();
  const update = useUpdateTopologyDiscoveryConfig();
  const runNow = useRunTopologyDiscovery();
  const { draft, setDraft, dirty, discard, markSaved } = useSavedDraft(query.data);
  const [status, setStatus] = useState<FormStatus | null>(null);

  if (!draft) {
    if (query.isError)
      return (
        <QueryError what="topology discovery" query={query} />
      );
    return <LoadingState />;
  }

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        setStatus(null);
        update.mutate(draft, {
          onSuccess: (saved) => {
            markSaved(saved);
            setStatus({
              kind: 'success',
              message: 'Topology discovery schedule saved',
            });
          },
          onError: (err) =>
            setStatus({
              kind: 'error',
              message: `Failed to save: ${(err as Error).message}`,
            }),
        });
      }}
    >
      <SettingList>
        <CheckboxField
          label="Enable scheduled topology discovery"
          checked={draft.enabled}
          onChange={(v) => setDraft({ ...draft, enabled: v })}
        />
        <NumberField
          label="Interval (seconds)"
          value={draft.interval_seconds}
          min={60}
          onChange={(v) => setDraft({ ...draft, interval_seconds: v })}
        />
      </SettingList>
      <SaveBar
        name="Topology Discovery"
        dirty={dirty}
        busy={update.isPending}
        label="Save Schedule"
        status={status}
        onDiscard={discard}
      >
        <BusyButton
          className="btn btn-secondary"
          busy={runNow.isPending}
          busyLabel="Running…"
          onClick={() => {
            setStatus(null);
            runNow.mutate(undefined, {
              onSuccess: (resp) => {
                const r = resp.result || {};
                const kind = (r.errors ?? 0) > 0 ? 'error' : 'success';
                setStatus({
                  kind,
                  message: `Topology discovery complete: ${r.groups_scanned ?? 0} groups, ${r.links_discovered ?? 0} links, ${r.errors ?? 0} errors`,
                });
              },
              onError: (err) =>
                setStatus({
                  kind: 'error',
                  message: `Topology discovery failed: ${(err as Error).message}`,
                }),
            });
          }}
        >
          Run Now
        </BusyButton>
      </SaveBar>
    </form>
  );
}

function StpDiscoverySection() {
  const query = useStpDiscoveryConfig();
  const update = useUpdateStpDiscoveryConfig();
  const runNow = useRunStpDiscovery();
  const { draft, setDraft, dirty, discard, markSaved } = useSavedDraft(query.data);
  const [status, setStatus] = useState<FormStatus | null>(null);

  if (!draft) {
    if (query.isError)
      return (
        <QueryError what="STP discovery" query={query} />
      );
    return <LoadingState />;
  }

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        setStatus(null);
        update.mutate(draft, {
          onSuccess: (saved) => {
            markSaved(saved);
            setStatus({
              kind: 'success',
              message: 'STP polling schedule saved',
            });
          },
          onError: (err) =>
            setStatus({
              kind: 'error',
              message: `Failed to save STP schedule: ${(err as Error).message}`,
            }),
        });
      }}
    >
      <SettingList>
        <CheckboxField
          label="Enable scheduled STP polling"
          checked={draft.enabled}
          onChange={(v) => setDraft({ ...draft, enabled: v })}
        />
        <NumberField
          label="Interval (seconds)"
          value={draft.interval_seconds}
          min={60}
          onChange={(v) => setDraft({ ...draft, interval_seconds: v })}
        />
        <CheckboxField
          label="Poll all VLANs"
          checked={draft.all_vlans}
          onChange={(v) => setDraft({ ...draft, all_vlans: v })}
        />
        <NumberField
          label="VLAN ID"
          value={draft.vlan_id}
          min={1}
          disabled={draft.all_vlans}
          onChange={(v) => setDraft({ ...draft, vlan_id: v })}
        />
        <NumberField
          label="Max VLANs"
          value={draft.max_vlans}
          min={1}
          onChange={(v) => setDraft({ ...draft, max_vlans: v })}
        />
      </SettingList>
      <SaveBar
        name="STP Polling"
        dirty={dirty}
        busy={update.isPending}
        label="Save Schedule"
        status={status}
        onDiscard={discard}
      >
        <BusyButton
          className="btn btn-secondary"
          busy={runNow.isPending}
          busyLabel="Running…"
          onClick={() => {
            setStatus(null);
            runNow.mutate(undefined, {
              onSuccess: (resp) => {
                const r = resp.result || {};
                if (r.enabled === false) {
                  setStatus({
                    kind: 'success',
                    message:
                      'Scheduled STP polling is disabled. Enable it or run Scan STP from Topology.',
                  });
                  return;
                }
                const kind = (r.errors ?? 0) > 0 ? 'error' : 'success';
                setStatus({
                  kind,
                  message: `STP polling complete: ${r.groups_scanned ?? 0} groups, ${r.ports_collected ?? 0} ports, ${r.errors ?? 0} errors`,
                });
              },
              onError: (err) =>
                setStatus({
                  kind: 'error',
                  message: `STP polling failed: ${(err as Error).message}`,
                }),
            });
          }}
        >
          Run Now
        </BusyButton>
      </SaveBar>
    </form>
  );
}

function StpRootPoliciesSection() {
  const { confirm, alert } = useDialogs();
  const groups = useInventoryGroupsList();
  const policies = useStpRootPolicies();
  const upsert = useUpsertStpRootPolicy();
  const remove = useDeleteStpRootPolicy();
  const deleting = usePendingKeys<number>();
  const fid = useId();

  const [pickedGroupId, setGroupId] = useState<number | null>(null);
  const [vlanId, setVlanId] = useState<number>(1);
  const [bridgeId, setBridgeId] = useState('');
  const [hostname, setHostname] = useState('');
  const [enabled, setEnabled] = useState(true);
  const [status, setStatus] = useState<FormStatus | null>(null);
  // The first group until another is picked. Read here, not copied into state
  // when the list loads: a cached list never loads again.
  const groupId = chosenOrFirst(pickedGroupId, groups.data);

  // A half-typed policy counts as unsaved; the group/VLAN pickers alone do not.
  useReportUnsaved('STP Root Policy', bridgeId.trim() !== '' || hostname.trim() !== '');

  return (
    <div>
      {groups.isError && !groups.data && (
        <QueryError what="inventory groups" query={groups} />
      )}
      <form
        onSubmit={(e) => {
          e.preventDefault();
          setStatus(null);
          if (groupId == null || !bridgeId.trim()) {
            setStatus({
              kind: 'error',
              message: 'Group and expected root bridge ID are required.',
            });
            return;
          }
          upsert.mutate(
            {
              group_id: groupId,
              vlan_id: vlanId,
              expected_root_bridge_id: bridgeId.trim(),
              expected_root_hostname: hostname.trim(),
              enabled,
            },
            {
              onSuccess: () => {
                setStatus({ kind: 'success', message: 'STP root policy saved' });
                setBridgeId('');
                setHostname('');
              },
              onError: (err) =>
                setStatus({
                  kind: 'error',
                  message: `Failed to save STP root policy: ${(err as Error).message}`,
                }),
            },
          );
        }}
      >
        <FormRow>
          <div className="form-group">
            <label className="form-label" htmlFor={`${fid}-group`}>Group</label>
            <select
              id={`${fid}-group`}
              className="form-select"
              value={groupId ?? ''}
              onChange={(e) =>
                setGroupId(e.target.value ? Number(e.target.value) : null)
              }
            >
              {(groups.data || []).map((g) => (
                <option key={g.id} value={g.id}>
                  {groupLabel(g)}
                </option>
              ))}
            </select>
          </div>
          <NumberField
            label="VLAN"
            value={vlanId}
            min={1}
            onChange={setVlanId}
          />
        </FormRow>
        <FormRow>
          <TextField
            label="Expected Root Bridge ID"
            value={bridgeId}
            placeholder="32768.aabb.ccdd.eeff"
            onChange={setBridgeId}
          />
          <TextField
            label="Expected Hostname"
            value={hostname}
            onChange={setHostname}
          />
        </FormRow>
        <div className="toolbar">
          <CheckboxField
            label="Enabled"
            checked={enabled}
            onChange={setEnabled}
          />
          <BusyButton
            type="submit"
            className="btn btn-primary btn-sm"
            busy={upsert.isPending}
            busyLabel="Saving…"
          >
            Save Policy
          </BusyButton>
        </div>
        <StatusLine status={status} />
      </form>

      <div className="stack stack-sm" style={{ marginTop: 'var(--space-4)' }}>
        {policies.isLoading && <LoadingState text="Loading policies…" />}
        {policies.isError && !policies.data && (
          <QueryError what="STP root policies" query={policies} />
        )}
        {policies.data?.policies?.length === 0 && (
          <EmptyState compact message="No STP root policies defined yet." />
        )}
        {!!policies.data?.policies?.length && (
          <DataTable compact aria-label="STP root policies">
            <thead>
              <tr>
                <th>Group</th>
                <th>VLAN</th>
                <th>Expected root bridge ID</th>
                <th>Expected hostname</th>
                <th>State</th>
                <th aria-label="Actions" />
              </tr>
            </thead>
            <tbody>
              {policies.data.policies.map((p) => (
                <tr key={p.id}>
                  <td>{p.group_name || `Group ${p.group_id}`}</td>
                  <td>{p.vlan_id}</td>
                  <td><code>{p.expected_root_bridge_id}</code></td>
                  <td>{p.expected_root_hostname || '-'}</td>
                  <td>
                    <Badge tone={p.enabled ? 'success' : 'info'} size="sm">
                      {p.enabled ? 'Enabled' : 'Disabled'}
                    </Badge>
                  </td>
                  <td>
                    <div className="table-actions">
                      <DeleteButton
                        busy={deleting.isPending(p.id)}
                        onClick={async () => {
                          if (!(await confirm({
                            title: 'Delete STP root policy',
                            message: `Delete the STP root policy for ${p.group_name || `Group ${p.group_id}`} · VLAN ${p.vlan_id}?`,
                            confirmLabel: 'Delete',
                          }))) return;
                          await deleting.run(p.id, async () => {
                            try {
                              await remove.mutateAsync(p.id);
                            } catch (e) {
                              void alert({ message: `Failed to delete: ${(e as Error).message}`, variant: 'error' });
                            }
                          });
                        }}
                      />
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </DataTable>
        )}
      </div>
    </div>
  );
}

function MacTrackingSection() {
  const query = useMacTrackingSchedule();
  const update = useUpdateMacTrackingSchedule();
  const { draft, setDraft, dirty, discard, markSaved } = useSavedDraft(query.data);
  const [status, setStatus] = useState<FormStatus | null>(null);

  if (!draft) return query.isError ? <QueryError what="the MAC tracking schedule" query={query} /> : <LoadingState />;
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        setStatus(null);
        update.mutate(draft, {
          onSuccess: (saved) => {
            markSaved(saved);
            setStatus({ kind: 'success', message: 'MAC tracking schedule saved' });
          },
          onError: (err) => setStatus({ kind: 'error', message: `Failed to save: ${err.message}` }),
        });
      }}
    >
      <SettingList>
        <CheckboxField
          label="Collect MAC and ARP tables on a schedule"
          checked={draft.enabled}
          onChange={(v) => setDraft({ ...draft, enabled: v })}
        />
        <NumberField
          label="Interval (seconds)"
          value={draft.interval_seconds}
          min={300}
          max={86400}
          onChange={(v) => setDraft({ ...draft, interval_seconds: v })}
        />
      </SettingList>
      <SaveBar name="MAC Tracking" dirty={dirty} busy={update.isPending} label="Save Schedule" status={status} onDiscard={discard} />
    </form>
  );
}

export function DiscoveryTab() {
  return (
    <div className="stack">
      <SectionCard title="Topology discovery">
        <TopologyDiscoverySection />
      </SectionCard>
      <SectionCard
        title="MAC tracking"
        description="Reads the MAC and ARP tables and the ports of every SNMP-enabled switch. While this is off, topology discovery reads the tables on its own schedule."
      >
        <MacTrackingSection />
      </SectionCard>
      <SectionCard
        title="Discovery crawl"
        description="Walks CDP and LLDP neighbors out from seed devices, a hop at a time, and lists the devices the inventory does not have for review."
      >
        <DiscoveryCrawlSettings />
      </SectionCard>
      <SectionCard title="Crawl finds" description="Devices the crawl found outside the inventory. Nothing is added until you add it.">
        <DiscoveryCrawlFinds />
      </SectionCard>
      <SectionCard title="STP polling">
        <StpDiscoverySection />
      </SectionCard>
      <SectionCard title="STP root policies">
        <StpRootPoliciesSection />
      </SectionCard>
    </div>
  );
}
