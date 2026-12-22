// Settings > Notifications: routing rules. An alert that matches every
// condition a rule sets (inventory group, site, severity, source) also goes
// to the rule's channels; the default channels stay the fallback.
import { useId, useState } from 'react';

import { useGeoSites } from '@/api/floorPlan';
import { groupLabel, useInventoryGroupsFull } from '@/api/inventory';
import { type NotificationChannel, type NotificationRoute, useSetNotificationRoutes } from '@/api/settings';
import { Badge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { Modal } from '@/components/Modal';

import { NoticeCallout } from './DeliveryTargets';
import { CheckboxField, TextField } from './FormFields';
import { EMPTY_ROUTE, moveRoute, parseSources, ROUTE_SOURCE_SUGGESTIONS, routeConditions, upsertRoute } from './notificationRoutes';
import { SectionCard } from './SectionCard';
import type { FormStatus } from './StatusLine';

const SEVERITIES = ['critical', 'warning', 'info'];

interface Props {
  channels: NotificationChannel[];
  routes: NotificationRoute[];
}

interface EditorState {
  route: NotificationRoute;
  /** Its place in the list; null for a new rule. */
  index: number | null;
}

export function NotificationRoutesSection({ channels, routes }: Props) {
  const { confirm } = useDialogs();
  const saveMut = useSetNotificationRoutes();
  const groups = useInventoryGroupsFull(false);
  const sites = useGeoSites();
  const [editor, setEditor] = useState<EditorState | null>(null);
  const [notice, setNotice] = useState<FormStatus | null>(null);

  const channelName = (id: string) => channels.find((c) => c.id === id)?.name || id;
  const groupName = (id: number) => {
    const g = (groups.data ?? []).find((x) => x.id === id);
    return g ? groupLabel(g) : `#${id}`;
  };
  const siteName = (id: number) => (sites.data ?? []).find((s) => s.id === id)?.name || `#${id}`;

  const save = (next: NotificationRoute[], message: string) =>
    saveMut.mutateAsync(next).then(
      () => setNotice({ kind: 'success', message }),
      (err: Error) => {
        setNotice({ kind: 'error', message: `Failed to save the routing rules: ${err.message}` });
        throw err;
      },
    );

  const remove = async (route: NotificationRoute, index: number) => {
    if (
      !(await confirm({
        title: 'Delete routing rule',
        message: `Delete routing rule "${route.name || route.id}"?`,
        confirmLabel: 'Delete',
      }))
    )
      return;
    await save(routes.filter((_, i) => i !== index), `Routing rule ${route.name || route.id} deleted.`).catch(() => undefined);
  };

  return (
    <SectionCard
      title="Routing rules"
      description="An alert that matches every condition a rule sets also goes to its channels, in order; a rule marked Stop ends the list for the alerts it matches. Alerts no rule or channel assignment covers go to the default channels."
      actions={
        <button
          className="btn btn-sm btn-secondary"
          disabled={channels.length === 0}
          onClick={() => setEditor({ route: { ...EMPTY_ROUTE }, index: null })}
        >
          Add Routing Rule
        </button>
      }
    >
      <div className="stack">
        <NoticeCallout notice={notice} onDismiss={() => setNotice(null)} />
        {routes.length === 0 ? (
          <EmptyState
            compact
            message="No routing rules. Alerts go to their rule's channels or the default ones."
            description={channels.length === 0 ? 'A routing rule sends alerts to channels: add a channel above first.' : undefined}
          />
        ) : (
          <DataTable compact aria-label="Routing rules">
            <thead>
              <tr>
                <th>Order</th>
                <th>Name</th>
                <th>When</th>
                <th>Channels</th>
                <th>State</th>
                <th aria-label="Actions"></th>
              </tr>
            </thead>
            <tbody>
              {routes.map((r, i) => (
                <tr key={r.id}>
                  <td style={{ whiteSpace: 'nowrap' }}>
                    {i + 1}{' '}
                    <button
                      className="btn btn-sm btn-secondary"
                      aria-label={`Move ${r.name || r.id} up`}
                      disabled={i === 0 || saveMut.isPending}
                      onClick={() => void save(moveRoute(routes, i, -1), 'Routing rules reordered.').catch(() => undefined)}
                    >
                      ↑
                    </button>{' '}
                    <button
                      className="btn btn-sm btn-secondary"
                      aria-label={`Move ${r.name || r.id} down`}
                      disabled={i === routes.length - 1 || saveMut.isPending}
                      onClick={() => void save(moveRoute(routes, i, 1), 'Routing rules reordered.').catch(() => undefined)}
                    >
                      ↓
                    </button>
                  </td>
                  <td>
                    {r.name || r.id}{' '}
                    {r.stop && (
                      <Badge tone="info" size="sm">
                        Stop
                      </Badge>
                    )}
                  </td>
                  <td>{routeConditions(r, groupName, siteName)}</td>
                  <td>{r.channel_ids.map(channelName).join(', ')}</td>
                  <td>
                    <Badge tone={r.enabled ? 'success' : 'info'} size="sm">
                      {r.enabled ? 'Enabled' : 'Disabled'}
                    </Badge>
                  </td>
                  <td style={{ whiteSpace: 'nowrap' }}>
                    <button className="btn btn-sm btn-secondary" onClick={() => setEditor({ route: { ...r }, index: i })}>
                      Edit
                    </button>{' '}
                    <button
                      className="btn btn-sm btn-danger"
                      aria-label={`Delete routing rule ${r.name || r.id}`}
                      onClick={() => void remove(r, i)}
                    >
                      Delete
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </DataTable>
        )}
      </div>
      {editor && (
        <RouteEditor
          key={editor.index ?? 'new'}
          initial={editor.route}
          channels={channels}
          groups={(groups.data ?? []).map((g) => ({ id: g.id, name: groupLabel(g) }))}
          sites={(sites.data ?? []).map((s) => ({ id: s.id, name: s.name }))}
          saving={saveMut.isPending}
          onClose={() => setEditor(null)}
          onSave={(route) =>
            save(
              upsertRoute(routes, route, editor.index),
              `Routing rule ${route.name || 'new rule'} ${editor.index == null ? 'added' : 'saved'}.`,
            ).then(() => setEditor(null))
          }
        />
      )}
    </SectionCard>
  );
}

interface Named {
  id: number;
  name: string;
}

function RouteEditor({ initial, channels, groups, sites, saving, onClose, onSave }: {
  initial: NotificationRoute;
  channels: NotificationChannel[];
  groups: Named[];
  sites: Named[];
  saving: boolean;
  onClose: () => void;
  onSave: (route: NotificationRoute) => Promise<void>;
}) {
  const fid = useId();
  const [route, setRoute] = useState<NotificationRoute>(initial);
  const [sourcesText, setSourcesText] = useState(initial.sources.join(', '));
  const [error, setError] = useState('');
  const set = <K extends keyof NotificationRoute>(key: K, value: NotificationRoute[K]) => setRoute((r) => ({ ...r, [key]: value }));
  const toggle = <T,>(list: T[], value: T, on: boolean): T[] => (on ? [...list, value] : list.filter((x) => x !== value));

  const submit = () => {
    setError('');
    const next = { ...route, sources: parseSources(sourcesText) };
    if (next.channel_ids.length === 0) {
      setError('Choose at least one channel.');
      return;
    }
    onSave(next).catch((err: Error) => setError(err.message));
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={initial.id ? 'Edit Routing Rule' : 'New Routing Rule'}
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <button type="button" className="btn btn-primary" disabled={saving} onClick={submit}>
            {saving ? 'Saving…' : 'Save Rule'}
          </button>
        </>
      }
    >
      <div className="stack">
        {error && <Callout tone="danger">{error}</Callout>}
        <TextField label="Name" value={route.name} onChange={(v) => set('name', v)} placeholder="e.g. Data centre criticals to the pager" />
        <fieldset className="form-group">
          <legend className="form-label">Severities (none: any)</legend>
          {SEVERITIES.map((s) => (
            <CheckboxField
              key={s}
              label={s}
              checked={route.severities.includes(s)}
              onChange={(on) => set('severities', toggle(route.severities, s, on))}
            />
          ))}
        </fieldset>
        <TextField
          label="Sources (alert types, comma separated; empty: any)"
          value={sourcesText}
          onChange={setSourcesText}
          placeholder="syslog, trap"
          help={<>For example: {ROUTE_SOURCE_SUGGESTIONS.join(', ')}.</>}
        />
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-groups`}>Inventory groups (none: any)</label>
          <select
            id={`${fid}-groups`}
            className="form-select"
            multiple
            size={Math.min(6, Math.max(2, groups.length))}
            value={route.group_ids.map(String)}
            onChange={(e) => set('group_ids', Array.from(e.target.selectedOptions, (o) => Number(o.value)))}
          >
            {groups.map((g) => (
              <option key={g.id} value={g.id}>
                {g.name}
              </option>
            ))}
          </select>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${fid}-sites`}>Sites (none: any)</label>
          <select
            id={`${fid}-sites`}
            className="form-select"
            multiple
            size={Math.min(6, Math.max(2, sites.length))}
            value={route.site_ids.map(String)}
            onChange={(e) => set('site_ids', Array.from(e.target.selectedOptions, (o) => Number(o.value)))}
          >
            {sites.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))}
          </select>
        </div>
        <fieldset className="form-group">
          <legend className="form-label">Send to</legend>
          {channels.map((c) => (
            <CheckboxField
              key={c.id}
              label={`${c.name || c.id} (${c.type})`}
              checked={route.channel_ids.includes(c.id)}
              onChange={(on) => set('channel_ids', toggle(route.channel_ids, c.id, on))}
            />
          ))}
        </fieldset>
        <CheckboxField label="Enabled" checked={route.enabled} onChange={(v) => set('enabled', v)} />
        <CheckboxField
          label="Stop: rules after this one are not looked at for the alerts it matches"
          checked={route.stop}
          onChange={(v) => set('stop', v)}
        />
      </div>
    </Modal>
  );
}
