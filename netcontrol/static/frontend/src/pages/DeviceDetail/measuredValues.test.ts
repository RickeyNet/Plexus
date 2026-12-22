import { describe, expect, it } from 'vitest';

import { IP_SLA_CHARTS, chartsWithPoints, labelledSeries } from './measuredValues';

describe('labelledSeries', () => {
  it('groups rows by labels, oldest first, and leaves out the host value', () => {
    const series = labelledSeries({
      data: [
        { sampled_at: '2026-12-14 10:02:00', value: 22, labels_json: '{"index": "10", "name": "IP SLA 10 (wan-voice)"}' },
        { sampled_at: '2026-12-14 10:01:00', value: 20, labels_json: '{"index": "10", "name": "IP SLA 10 (wan-voice)"}' },
        { sampled_at: '2026-12-14 10:01:00', value: 9, labels_json: '{"index": "2", "name": "IP SLA 2"}' },
        { sampled_at: '2026-12-14 10:01:00', value: 22, labels_json: '{}' },
        { sampled_at: '2026-12-14 10:01:00', labels_json: '{"index": "3", "name": "IP SLA 3"}' },
      ],
    });
    expect(series.map((s) => s.name)).toEqual(['IP SLA 2', 'IP SLA 10 (wan-voice)']);
    expect(series[1].data.map((p) => p.value)).toEqual([20, 22]);
  });

  it('names a series by its index when it has no name', () => {
    const [s] = labelledSeries({ data: [{ period_start: '2026-12-14 10:00:00', val_avg: 1, labels_json: '{"index": "7"}' }] });
    expect(s.name).toBe('#7');
  });
});

describe('chartsWithPoints', () => {
  it('keeps only the charts with points', () => {
    const charts = chartsWithPoints(IP_SLA_CHARTS, [
      { data: [{ sampled_at: '2026-12-14 10:00:00', value: 12, labels_json: '{"index": "1", "name": "IP SLA 1"}' }] },
      { data: [] },
      undefined,
      undefined,
    ]);
    expect(charts.map((c) => c.chart.metric)).toEqual(['ip_sla_rtt_ms']);
  });
});
