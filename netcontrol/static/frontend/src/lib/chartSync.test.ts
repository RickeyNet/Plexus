import { SVGRenderer } from 'echarts/renderers';
import { describe, expect, it } from 'vitest';

import { chartTime } from './chartLayout';
import { setCursorGroup, sharedTimeWindow } from './chartSync';
import { echarts } from './echart-core';

// The page draws on canvas; the test draws server-side (no canvas in jsdom).
echarts.use([SVGRenderer]);

const series = (times: string[]) => ({ data: times.map((time) => ({ time })) });

describe('sharedTimeWindow', () => {
  it('spans the points of every chart, whatever each one plots', () => {
    const w = sharedTimeWindow(
      [{ series: [series(['2026-01-01 00:03:00', '2026-01-01 00:07:00'])] }, { series: [series(['2026-01-01 00:00:00'])] }],
      chartTime,
    );
    expect(w).toEqual([Date.UTC(2026, 0, 1, 0, 0), Date.UTC(2026, 0, 1, 0, 7)]);
  });

  it('is undefined when nothing has a point or a readable time', () => {
    expect(sharedTimeWindow([{ series: [series([])] }], chartTime)).toBeUndefined();
    expect(sharedTimeWindow([{ series: [series(['not a time'])] }], chartTime)).toBeUndefined();
  });
});

describe('setCursorGroup', () => {
  const make = (data: [number, number][]) => {
    const chart = echarts.init(null, undefined, { renderer: 'svg', ssr: true, width: 400, height: 200 });
    chart.setOption({
      animation: false,
      tooltip: { trigger: 'axis' },
      xAxis: { type: 'time', min: Date.UTC(2026, 0, 1), max: Date.UTC(2026, 0, 1, 1) },
      yAxis: { type: 'value' },
      series: [{ type: 'line', data }],
    });
    return chart;
  };

  it('puts the cursor of two charts at the same timestamp', () => {
    const t = Date.UTC(2026, 0, 1, 0, 30);
    const a = make([[Date.UTC(2026, 0, 1), 1], [t, 2]]);
    const b = make([[Date.UTC(2026, 0, 1), 100], [t, 200]]);
    setCursorGroup(a, 'test-cursor');
    setCursorGroup(b, 'test-cursor');
    const seen: number[] = [];
    b.on('updateAxisPointer', (e: unknown) => {
      const v = (e as { axesInfo?: { value: number }[] }).axesInfo?.[0]?.value;
      if (typeof v === 'number') seen.push(v);
    });
    // Hover the first chart at the pixel of `t`.
    const [px, py] = a.convertToPixel({ seriesIndex: 0 }, [t, 2]) as number[];
    a.dispatchAction({ type: 'updateAxisPointer', x: px, y: py });
    expect(a.group).toBe('test-cursor');
    expect(b.group).toBe('test-cursor');
    expect(seen.length).toBeGreaterThan(0);
    expect(seen[seen.length - 1]).toBe(t);
    // Same window on both: the timestamp is at the same pixel of each chart.
    expect((b.convertToPixel({ seriesIndex: 0 }, [t, 200]) as number[])[0]).toBe(px);
    a.dispose();
    b.dispose();
  });

  it('takes a chart out of its group', () => {
    const a = make([[Date.UTC(2026, 0, 1), 1]]);
    setCursorGroup(a, 'g');
    setCursorGroup(a, undefined);
    expect(a.group).toBe('');
    a.dispose();
  });
});
