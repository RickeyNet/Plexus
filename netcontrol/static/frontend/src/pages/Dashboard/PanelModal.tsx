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

import { MIN_PANEL_ROWS, panelQueryJson, parsePanelQuery } from './helpers';

interface Props {
  isOpen: boolean;
  onClose: () => void;
  dashboardId: number;
  panel?: DashboardPanel | null;
}

const CHART_TYPES = ['line', 'bar', 'gauge', 'heatmap', 'table'] as const;

export function PanelModal({ isOpen, onClose, dashboardId, panel }: Props) {
  const formId = useId();
  const customMetrics = useCustomMetricOptions(isOpen);
  const create = useCreatePanel(dashboardId);
  const update = useUpdatePanel(dashboardId);
  const editing = panel != null;

  const [title, setTitle] = useState('');
  const [chartType, setChartType] = useState('line');
  const [metric, setMetric] = useState('cpu_percent');
  const [host, setHost] = useState('*');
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
        setMetric(q.metric ?? 'cpu_percent');
        setHost(q.host ?? '*');
        setGridW(String(panel.grid_w || 6));
        setGridH(String(panel.grid_h || 4));
      } else {
        setTitle('');
        setChartType('line');
        setMetric('cpu_percent');
        setHost('*');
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
      metric_query_json: panelQueryJson(panel?.metric_query_json, metric, host),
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
                {t[0].toUpperCase() + t.slice(1)}
              </option>
            ))}
          </select>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${formId}-metric`}>Metric</label>
          <input
            id={`${formId}-metric`}
            type="text"
            className="form-input"
            value={metric}
            onChange={(e) => setMetric(e.target.value)}
            placeholder="e.g. cpu_percent"
            list={`${formId}-metrics`}
          />
          <datalist id={`${formId}-metrics`}>
            {customMetrics.map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
          </datalist>
        </div>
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
