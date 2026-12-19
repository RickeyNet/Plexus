import { useId, useState } from 'react';

import {
  type DashboardPanel,
  type PanelPayload,
  useCreatePanel,
  useUpdatePanel,
} from '@/api/dashboard';
import { Callout } from '@/components/Callout';
import { Modal } from '@/components/Modal';
import { parseBoundedInt } from '@/lib/numberInput';
import { useCustomMetricOptions } from '@/pages/Monitoring/useCustomMetricOptions';

import {
  MIN_PANEL_ROWS,
  TOP_LIST_DEFAULT_LIMIT,
  TOP_LIST_MAX_LIMIT,
  ALERT_LIST_SEVERITIES,
  ALERT_LIST_STATES,
  alertListSeverity,
  alertListState,
  TEXT_PANEL_MAX_LENGTH,
  PANEL_MAX_EXTRA_METRICS,
  panelExtraMetrics,
  panelMetricOptions,
  panelQueryJson,
  parsePanelQuery,
  textPanelText,
  topListLimit,
} from './helpers';

interface Props {
  isOpen: boolean;
  onClose: () => void;
  dashboardId: number;
  panel?: DashboardPanel | null;
}

const CHART_TYPES = ['line', 'bar', 'gauge', 'heatmap', 'table', 'toplist', 'alertlist', 'status', 'text'] as const;
const CHART_TYPE_LABELS: Record<string, string> = { toplist: 'Top list', alertlist: 'Alert list', status: 'Status', text: 'Text' };

export function PanelModal({ isOpen, onClose, dashboardId, panel }: Props) {
  const formId = useId();
  const customMetrics = useCustomMetricOptions(isOpen);
  const create = useCreatePanel(dashboardId);
  const update = useUpdatePanel(dashboardId);
  const editing = panel != null;

  const [title, setTitle] = useState('');
  const [chartType, setChartType] = useState('line');
  const [metric, setMetric] = useState('cpu_percent');
  const [extraMetrics, setExtraMetrics] = useState<string[]>([]);
  const [host, setHost] = useState('*');
  const [group, setGroup] = useState('');
  const [limit, setLimit] = useState(String(TOP_LIST_DEFAULT_LIMIT));
  const [order, setOrder] = useState<'desc' | 'asc'>('desc');
  const [severity, setSeverity] = useState('');
  const [alertState, setAlertState] = useState('unresolved');
  const [text, setText] = useState('');
  // Raw field text, so a number field can be cleared and retyped; parsed on submit.
  const [gridW, setGridW] = useState('6');
  const [gridH, setGridH] = useState('4');
  const [saveError, setSaveError] = useState('');

  // Seed form fields when the modal opens (mounted open too) or the edited panel changes.
  const [prevSeed, setPrevSeed] = useState<{ isOpen: boolean; panel?: DashboardPanel | null }>({
    isOpen: false,
    panel: null,
  });
  if (prevSeed.isOpen !== isOpen || prevSeed.panel !== panel) {
    setPrevSeed({ isOpen, panel });
    setSaveError('');
    if (isOpen) {
      if (panel) {
        const q = parsePanelQuery(panel.metric_query_json);
        setTitle(panel.title || '');
        setChartType(panel.chart_type || 'line');
        setMetric((typeof q.metric === 'string' ? q.metric.trim() : '') || 'cpu_percent');
        setExtraMetrics(panelExtraMetrics(q));
        setHost(q.host ?? '*');
        setGroup(q.group ?? '');
        setLimit(String(topListLimit(q.limit)));
        setOrder(q.order === 'asc' ? 'asc' : 'desc');
        setSeverity(alertListSeverity(q.severity));
        setAlertState(alertListState(q.state));
        setText(textPanelText(q.text));
        setGridW(String(panel.grid_w || 6));
        setGridH(String(panel.grid_h || 4));
      } else {
        setTitle('');
        setChartType('line');
        setMetric('cpu_percent');
        setExtraMetrics([]);
        setHost('*');
        setGroup('');
        setLimit(String(TOP_LIST_DEFAULT_LIMIT));
        setOrder('desc');
        setSeverity('');
        setAlertState('unresolved');
        setText('');
        setGridW('6');
        setGridH('4');
      }
    }
  }

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setSaveError('');
    // An edit keeps what the form does not show: the query's group and the
    // panel's place on the grid (a new panel starts at the top left).
    const payload: PanelPayload = {
      title: title.trim() || 'Untitled',
      chart_type: chartType,
      metric_query_json: panelQueryJson(panel?.metric_query_json, metric, host, {
        group,
        // Only a line chart keeps further metrics; another type drops them.
        metrics: chartType === 'line' ? extraMetrics : [],
        ...(chartType === 'text' ? { text: textPanelText(text) } : {}),
        ...(chartType === 'toplist' ? { limit: parseBoundedInt(limit, 1, TOP_LIST_MAX_LIMIT, TOP_LIST_DEFAULT_LIMIT), order } : {}),
        ...(chartType === 'alertlist' || chartType === 'status'
          ? { limit: parseBoundedInt(limit, 1, TOP_LIST_MAX_LIMIT, TOP_LIST_DEFAULT_LIMIT), ...(chartType === 'alertlist' ? { severity, state: alertState } : {}) }
          : {}),
      }),
      grid_w: parseBoundedInt(gridW, 1, 12, 6),
      grid_h: parseBoundedInt(gridH, MIN_PANEL_ROWS, 12, 4),
      ...(editing ? {} : { grid_x: 0, grid_y: 0 }),
    };

    const onError = (err: unknown) => {
      setSaveError((err as Error).message);
    };
    if (editing && panel) {
      update.mutate(
        { panelId: panel.id, data: payload },
        { onSuccess: onClose, onError },
      );
    } else {
      create.mutate(payload, { onSuccess: onClose, onError });
    }
  };

  const pending = create.isPending || update.isPending;

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title={editing ? 'Edit Panel' : 'Add Panel'}
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={pending}>
            {pending ? 'Saving…' : editing ? 'Save' : 'Add Panel'}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={handleSubmit}>
        {saveError && <Callout tone="danger">{saveError}</Callout>}
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-title`}>Panel Title</label>
          <input
            id={`${formId}-title`}
            type="text"
            className="form-input"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            autoFocus
          />
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-chart-type`}>Chart Type</label>
          <select
            id={`${formId}-chart-type`}
            className="form-select"
            value={chartType}
            onChange={(e) => setChartType(e.target.value)}
          >
            {CHART_TYPES.map((t) => (
              <option key={t} value={t}>
                {CHART_TYPE_LABELS[t] ?? t[0].toUpperCase() + t.slice(1)}
              </option>
            ))}
          </select>
        </div>
        {chartType === 'text' && (
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-text`}>Text</label>
            <textarea
              id={`${formId}-text`}
              className="form-input"
              rows={6}
              maxLength={TEXT_PANEL_MAX_LENGTH}
              value={text}
              onChange={(e) => setText(e.target.value)}
            />
          </div>
        )}
        {chartType !== 'alertlist' && chartType !== 'status' && chartType !== 'text' && (
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-metric`}>Metric</label>
          <select
            id={`${formId}-metric`}
            className="form-select"
            value={metric}
            onChange={(e) => setMetric(e.target.value)}
          >
            {panelMetricOptions(customMetrics, metric).map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
          </select>
        </div>
        )}
        {chartType === 'line' && Array.from({ length: PANEL_MAX_EXTRA_METRICS }, (_, i) => {
          // A slot opens once the one before it is filled.
          if (i > extraMetrics.length) return null;
          const value = extraMetrics[i] ?? '';
          return (
            <div className="form-group" key={i}>
              <label className="form-label" htmlFor={`${formId}-metric-${i + 2}`}>Also chart metric {i + 2}</label>
              <select
                id={`${formId}-metric-${i + 2}`}
                className="form-select"
                value={value}
                onChange={(e) => {
                  const next = [...extraMetrics];
                  if (e.target.value) next[i] = e.target.value;
                  else next.splice(i, 1);
                  setExtraMetrics(next);
                }}
              >
                <option value="">None</option>
                {panelMetricOptions(customMetrics, value).filter((m) => m.value !== metric).map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
              </select>
            </div>
          );
        })}
        {chartType !== 'text' && (
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-host`}>Host (ID, &quot;*&quot;, or &quot;$host&quot;)</label>
          <input
            id={`${formId}-host`}
            type="text"
            className="form-input"
            value={host}
            onChange={(e) => setHost(e.target.value)}
          />
        </div>
        )}
        {chartType !== 'alertlist' && chartType !== 'text' && (
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-group`}>Host group (ID, &quot;$group&quot;, or blank for all)</label>
          <input
            id={`${formId}-group`}
            type="text"
            className="form-input"
            value={group}
            onChange={(e) => setGroup(e.target.value)}
          />
        </div>
        )}
        {chartType === 'alertlist' && (
          <div className="form-group" style={{ display: 'flex', gap: '1rem' }}>
            <div style={{ flex: 1 }}>
              <label className="form-label" htmlFor={`${formId}-alert-severity`}>Severity</label>
              <select
                id={`${formId}-alert-severity`}
                className="form-select"
                value={severity}
                onChange={(e) => setSeverity(alertListSeverity(e.target.value))}
              >
                <option value="">Every severity</option>
                {ALERT_LIST_SEVERITIES.map((s) => <option key={s} value={s}>{s[0].toUpperCase() + s.slice(1)}</option>)}
              </select>
            </div>
            <div style={{ flex: 1 }}>
              <label className="form-label" htmlFor={`${formId}-alert-state`}>Alerts</label>
              <select
                id={`${formId}-alert-state`}
                className="form-select"
                value={alertState}
                onChange={(e) => setAlertState(alertListState(e.target.value))}
              >
                {ALERT_LIST_STATES.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
              </select>
            </div>
            <div style={{ flex: 1 }}>
              <label className="form-label" htmlFor={`${formId}-limit`}>Alerts shown (1-{TOP_LIST_MAX_LIMIT})</label>
              <input
                id={`${formId}-limit`}
                type="number"
                className="form-input"
                min={1}
                max={TOP_LIST_MAX_LIMIT}
                value={limit}
                onChange={(e) => setLimit(e.target.value)}
              />
            </div>
          </div>
        )}
        {chartType === 'status' && (
          <div className="form-group">
            <label className="form-label" htmlFor={`${formId}-limit`}>Devices shown (1-{TOP_LIST_MAX_LIMIT})</label>
            <input
              id={`${formId}-limit`}
              type="number"
              className="form-input"
              min={1}
              max={TOP_LIST_MAX_LIMIT}
              value={limit}
              onChange={(e) => setLimit(e.target.value)}
            />
          </div>
        )}
        {chartType === 'toplist' && (
          <div className="form-group" style={{ display: 'flex', gap: '1rem' }}>
            <div style={{ flex: 1 }}>
              <label className="form-label" htmlFor={`${formId}-limit`}>Hosts shown (1-{TOP_LIST_MAX_LIMIT})</label>
              <input
                id={`${formId}-limit`}
                type="number"
                className="form-input"
                min={1}
                max={TOP_LIST_MAX_LIMIT}
                value={limit}
                onChange={(e) => setLimit(e.target.value)}
              />
            </div>
            <div style={{ flex: 1 }}>
              <label className="form-label" htmlFor={`${formId}-order`}>Rank</label>
              <select
                id={`${formId}-order`}
                className="form-select"
                value={order}
                onChange={(e) => setOrder(e.target.value === 'asc' ? 'asc' : 'desc')}
              >
                <option value="desc">Highest first</option>
                <option value="asc">Lowest first</option>
              </select>
            </div>
          </div>
        )}
        <div className="form-group" style={{ display: 'flex', gap: '1rem' }}>
          <div style={{ flex: 1 }}>
            <label className="form-label" htmlFor={`${formId}-width`}>Width (1-12)</label>
            <input
              id={`${formId}-width`}
              type="number"
              className="form-input"
              min={1}
              max={12}
              value={gridW}
              onChange={(e) => setGridW(e.target.value)}
            />
          </div>
          <div style={{ flex: 1 }}>
            <label className="form-label" htmlFor={`${formId}-height`}>Height (rows, {MIN_PANEL_ROWS}-12)</label>
            <input
              id={`${formId}-height`}
              type="number"
              className="form-input"
              min={MIN_PANEL_ROWS}
              max={12}
              value={gridH}
              onChange={(e) => setGridH(e.target.value)}
            />
          </div>
        </div>
      </form>
    </Modal>
  );
}
