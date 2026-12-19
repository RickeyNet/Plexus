import { describe, expect, it } from 'vitest';

import { panelMetricOptions } from '@/pages/Dashboard/helpers';
import { METRIC_SUGGESTIONS } from '@/pages/GraphTemplates/helpers';

import { METRIC_LABELS, METRIC_NAMES, withCurrentOption } from './metricCatalog';

describe('metric catalog', () => {
  it('feeds the panel picker and the graph template suggestions the same metrics', () => {
    expect([...METRIC_SUGGESTIONS]).toEqual([...METRIC_NAMES]);
    expect(panelMetricOptions([], '').map((o) => o.value)).toEqual(METRIC_LABELS.map(([v]) => v));
  });

  it('keeps a current value that is not listed, once', () => {
    expect(withCurrentOption([{ value: 'a', label: 'A' }], 'b')).toHaveLength(2);
    expect(withCurrentOption([{ value: 'a', label: 'A' }], 'a')).toHaveLength(1);
  });
});
