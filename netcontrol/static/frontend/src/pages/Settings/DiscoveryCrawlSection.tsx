import { useId, useMemo, useState } from 'react';

import {
  type CrawlFindStatus,
  useAddCrawlFinds,
  useCrawlFinds,
  useDiscoveryCrawl,
  useRunDiscoveryCrawl,
  useSetCrawlFindsStatus,
  useUpdateDiscoveryCrawl,
} from '@/api/discoveryCrawl';
import { groupLabel } from '@/api/inventory';
import { useInventoryGroupsList } from '@/api/settings';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { CheckList } from '@/components/CheckList';
import { DataTable } from '@/components/DataTable';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { SegmentedControl } from '@/components/SegmentedControl';
import { formatRelativeTime } from '@/lib/datetime';
import { DEVICE_TYPES } from '@/lib/deviceTypes';
import { chosenOrFirst } from '@/lib/selection';

import { crawlDraft, crawlSummaryText, snmpAnsweredLabel } from './discoveryCrawl';
import { CheckboxField, FormRow, LinesField, NumberField, SettingList } from './FormFields';
import { SaveBar } from './SaveBar';
import { FormStatus, StatusLine } from './StatusLine';
import { useSavedDraft } from './useSavedDraft';

const clean = (lines: string[]) => lines.map((l) => l.trim()).filter(Boolean);

/** The crawl's setting: seeds, hop limit, address ranges, schedule. */
export function DiscoveryCrawlSettings() {
  const query = useDiscoveryCrawl();
  const groups = useInventoryGroupsList();
  const update = useUpdateDiscoveryCrawl();
  const runNow = useRunDiscoveryCrawl();
  const server = useMemo(() => (query.data ? crawlDraft(query.data.config) : undefined), [query.data]);
  const { draft, setDraft, dirty, discard, markSaved } = useSavedDraft(server);
  const [status, setStatus] = useState<FormStatus | null>(null);

  if (!draft || !query.data) {
    if (query.isError) return <QueryError what="discovery crawl" query={query} />;
    return <LoadingState />;
  }
  const summary = crawlSummaryText(query.data.status);
  const running = query.data.status.running;

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        setStatus(null);
        const body = {
          ...draft,
          seed_hosts: clean(draft.seed_hosts),
          address_ranges: clean(draft.address_ranges),
        };
        update.mutate(body, {
          onSuccess: (saved) => {
            markSaved(crawlDraft(saved.config));
            setStatus({ kind: 'success', message: 'Discovery crawl saved' });
          },
          onError: (err) =>
            setStatus({ kind: 'error', message: `Failed to save: ${(err as Error).message}` }),
        });
      }}
    >
      <SettingList>
        <CheckboxField
          label="Crawl on a schedule"
          checked={draft.enabled}
          onChange={(v) => setDraft({ ...draft, enabled: v })}
        />
        <FormRow>
          <NumberField
            label="Every (hours)"
            value={draft.interval_hours}
            min={1}
            max={168}
            onChange={(v) => setDraft({ ...draft, interval_hours: v })}
          />
          <NumberField
            label="Hop limit"
            value={draft.max_hops}
            min={1}
            max={6}
            help="Neighbors this many hops from a seed are listed, not walked."
            onChange={(v) => setDraft({ ...draft, max_hops: v })}
          />
          <NumberField
            label="Device limit"
            value={draft.max_devices}
            min={1}
            max={2000}
            help="Most devices walked in one crawl."
            onChange={(v) => setDraft({ ...draft, max_devices: v })}
          />
        </FormRow>
        <CheckList
          label="Seed groups"
          items={(groups.data || []).map((g) => ({ id: g.id, name: groupLabel(g) }))}
          selected={new Set(draft.seed_group_ids)}
          onChange={(next) => setDraft({ ...draft, seed_group_ids: [...next] })}
          placeholder={
            groups.isLoading ? 'Loading groups…' : groups.data?.length ? undefined : 'No inventory groups yet.'
          }
        />
        <LinesField
          label="Seed devices"
          lines={draft.seed_hosts}
          rows={3}
          placeholder={'core-sw-01\n192.0.2.1'}
          help="Inventory devices by name or address, one per line. A seed needs SNMP and a confirmed address."
          onChange={(v) => setDraft({ ...draft, seed_hosts: v })}
        />
        <LinesField
          label="Address ranges"
          lines={draft.address_ranges}
          rows={3}
          placeholder={'192.0.2.0/24\n198.51.100.0/24'}
          help="Past the seeds, only neighbors inside these ranges are listed or walked; the seeds' SNMP settings are sent only there."
          onChange={(v) => setDraft({ ...draft, address_ranges: v })}
        />
      </SettingList>
      <SaveBar
        name="Discovery Crawl"
        dirty={dirty}
        busy={update.isPending}
        label="Save Crawl"
        status={status}
        onDiscard={discard}
      >
        <BusyButton
          className="btn btn-secondary"
          busy={runNow.isPending || running}
          busyLabel="Crawling…"
          disabled={dirty}
          title={dirty ? 'Save the changes first' : undefined}
          onClick={() => {
            setStatus(null);
            runNow.mutate(undefined, {
              onError: (err) =>
                setStatus({ kind: 'error', message: `Crawl not started: ${(err as Error).message}` }),
            });
          }}
        >
          Crawl Now
        </BusyButton>
      </SaveBar>
      {summary && (
        <p className="form-help" role="status">
          {query.data.status.finished_at && !running && (
            <>Last crawl {formatRelativeTime(query.data.status.finished_at)}: </>
          )}
          {summary}
        </p>
      )}
    </form>
  );
}

/** What the crawl found outside the inventory, to add or dismiss. */
export function DiscoveryCrawlFinds() {
  const fid = useId();
  const [view, setView] = useState<CrawlFindStatus | 'all'>('new');
  const finds = useCrawlFinds(view);
  const groups = useInventoryGroupsList();
  const add = useAddCrawlFinds();
  const setFindStatus = useSetCrawlFindsStatus();
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [pickedGroupId, setGroupId] = useState<number | null>(null);
  const [deviceType, setDeviceType] = useState('cisco_ios');
  const [status, setStatus] = useState<FormStatus | null>(null);
  const groupId = chosenOrFirst(pickedGroupId, groups.data);

  const rows = finds.data?.finds ?? [];
  const chosen = rows.filter((f) => selected.has(f.id)).map((f) => f.id);
  const reviewable = rows.filter((f) => f.status !== 'added');

  const clearAfter = (message: string) => {
    setSelected(new Set());
    setStatus({ kind: 'success', message });
  };

  return (
    <div className="stack stack-sm">
      <div className="toolbar">
        <SegmentedControl
          aria-label="Finds to show"
          value={view}
          onChange={(v) => {
            setView(v);
            setSelected(new Set());
          }}
          options={[
            { key: 'new', label: 'To review' },
            { key: 'dismissed', label: 'Dismissed' },
            { key: 'added', label: 'Added' },
            { key: 'all', label: 'All' },
          ]}
        />
      </div>
      {finds.isLoading && <LoadingState text="Loading finds…" />}
      {finds.isError && !finds.data && <QueryError what="crawl finds" query={finds} />}
      {finds.data && rows.length === 0 && (
        <EmptyState
          compact
          message={
            view === 'new'
              ? 'Nothing to review. Set seeds and address ranges above, then crawl.'
              : 'No finds here.'
          }
        />
      )}
      {rows.length > 0 && (
        <>
          <DataTable compact aria-label="Discovery crawl finds">
            <thead>
              <tr>
                <th>
                  <input
                    type="checkbox"
                    aria-label="Select every find"
                    checked={reviewable.length > 0 && chosen.length === reviewable.length}
                    onChange={(e) =>
                      setSelected(new Set(e.target.checked ? reviewable.map((f) => f.id) : []))
                    }
                  />
                </th>
                <th>Device</th>
                <th>Address</th>
                <th>Platform</th>
                <th>Seen from</th>
                <th>Hops</th>
                <th>SNMP</th>
                <th>Last seen</th>
                {view === 'all' && <th>Status</th>}
              </tr>
            </thead>
            <tbody>
              {rows.map((f) => (
                <tr key={f.id}>
                  <td>
                    <input
                      type="checkbox"
                      aria-label={`Select ${f.hostname || f.ip_address}`}
                      disabled={f.status === 'added'}
                      checked={selected.has(f.id)}
                      onChange={(e) => {
                        const next = new Set(selected);
                        if (e.target.checked) next.add(f.id);
                        else next.delete(f.id);
                        setSelected(next);
                      }}
                    />
                  </td>
                  <td>{f.hostname || '-'}</td>
                  <td><code>{f.ip_address}</code></td>
                  <td>{f.platform || '-'}</td>
                  <td>
                    {f.seen_from_name || f.seen_from_ip}
                    {f.local_interface && ` · ${f.local_interface}`}
                    {f.protocol && ` (${f.protocol.toUpperCase()})`}
                  </td>
                  <td>{f.hops}</td>
                  <td>
                    <Badge
                      size="sm"
                      tone={f.snmp_answered === 1 ? 'success' : f.snmp_answered === 0 ? 'warning' : 'info'}
                    >
                      {snmpAnsweredLabel(f)}
                    </Badge>
                  </td>
                  <td>{formatRelativeTime(f.last_seen)}</td>
                  {view === 'all' && <td>{f.status}</td>}
                </tr>
              ))}
            </tbody>
          </DataTable>
          {view !== 'added' && (
            <FormRow>
              <div className="form-group">
                <label className="form-label" htmlFor={`${fid}-group`}>Add to group</label>
                <select
                  id={`${fid}-group`}
                  className="form-select"
                  value={groupId ?? ''}
                  onChange={(e) => setGroupId(e.target.value ? Number(e.target.value) : null)}
                >
                  {(groups.data || []).map((g) => (
                    <option key={g.id} value={g.id}>{groupLabel(g)}</option>
                  ))}
                </select>
              </div>
              <div className="form-group">
                <label className="form-label" htmlFor={`${fid}-type`}>Device type</label>
                <select
                  id={`${fid}-type`}
                  className="form-select"
                  value={deviceType}
                  onChange={(e) => setDeviceType(e.target.value)}
                >
                  {DEVICE_TYPES.map((t) => (
                    <option key={t.value} value={t.value}>{t.label}</option>
                  ))}
                </select>
              </div>
            </FormRow>
          )}
          {view !== 'added' && (
            <div className="toolbar">
              <BusyButton
                className="btn btn-primary btn-sm"
                busy={add.isPending}
                busyLabel="Adding…"
                disabled={chosen.length === 0 || groupId == null}
                onClick={() => {
                  if (groupId == null) return;
                  setStatus(null);
                  add.mutate(
                    { ids: chosen, group_id: groupId, device_type: deviceType },
                    {
                      onSuccess: (r) =>
                        clearAfter(
                          `Added ${r.added} device${r.added === 1 ? '' : 's'} to the inventory` +
                            (r.matched > 0 ? `; ${r.matched} matched a device the group has` : '') +
                            (r.not_added.length ? `; ${r.not_added.length} could not be added` : ''),
                        ),
                      onError: (err) =>
                        setStatus({ kind: 'error', message: `Failed to add: ${(err as Error).message}` }),
                    },
                  );
                }}
              >
                Add {chosen.length || ''} to Inventory
              </BusyButton>
              <BusyButton
                className="btn btn-secondary btn-sm"
                busy={setFindStatus.isPending}
                busyLabel="Saving…"
                disabled={chosen.length === 0}
                onClick={() => {
                  setStatus(null);
                  const action = view === 'dismissed' ? 'restore' : 'dismiss';
                  setFindStatus.mutate(
                    { ids: chosen, action },
                    {
                      onSuccess: (r) =>
                        clearAfter(`${action === 'dismiss' ? 'Dismissed' : 'Restored'} ${r.changed}`),
                      onError: (err) =>
                        setStatus({ kind: 'error', message: `Failed: ${(err as Error).message}` }),
                    },
                  );
                }}
              >
                {view === 'dismissed' ? 'Restore to Review' : 'Dismiss'}
              </BusyButton>
            </div>
          )}
        </>
      )}
      <StatusLine status={status} />
    </div>
  );
}
