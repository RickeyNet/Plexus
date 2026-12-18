import { describe, expect, it } from 'vitest';
import { sameDetail, statusColor, tidyDetail, tidyLine, worstStatus } from './tidyDetail';

describe('tidyDetail', () => {
  it('shows status dots only when zoomed far out', () => {
    expect(tidyDetail(0.22)).toMatchObject({ far: true, names: false, info: false, ports: false });
  });

  it('adds names, then model and address, then port names while zooming in', () => {
    expect(tidyDetail(0.3)).toMatchObject({ far: false, names: false });
    expect(tidyDetail(0.55)).toMatchObject({ names: true, info: false, ports: false });
    expect(tidyDetail(0.9)).toMatchObject({ info: true, ports: false });
    expect(tidyDetail(1.4)).toMatchObject({ ports: true, line: 1 });
  });

  it('widens lines in steps below full zoom so they keep their width on screen', () => {
    for (const scale of [0.1, 0.25, 0.55, 0.9]) expect(tidyDetail(scale).line * scale).toBeCloseTo(1, 0);
    expect(sameDetail(tidyDetail(0.55), tidyDetail(0.551))).toBe(true);
    expect(sameDetail(tidyDetail(0.55), tidyDetail(0.2))).toBe(false);
  });
});

describe('tidy site status', () => {
  it('is the worst of the site devices', () => {
    expect(worstStatus(['up', 'alerting', 'down'])).toBe('offline');
    expect(worstStatus(['up', 'alerting'])).toBe('alerting');
    expect(worstStatus(['up', null])).toBe('unknown');
    expect(worstStatus(['up', 'online'])).toBe('online');
    expect(worstStatus([])).toBe('unknown');
  });

  it('colours a dormant device like an unknown one', () => {
    expect(statusColor('dormant')).toBe(statusColor(undefined));
    expect(statusColor('up')).not.toBe(statusColor('down'));
  });
});

describe('tidyLine', () => {
  it('draws CDP and LLDP links as the same solid LAN line', () => {
    expect(tidyLine('lldp')).toEqual(tidyLine('cdp'));
    expect(tidyLine('lldp')?.dashes).toBe(false);
  });

  it('leaves the links the export never holds as they are', () => {
    for (const protocol of ['ospf', 'bgp', 'inferred-fdb']) expect(tidyLine(protocol)).toBeNull();
  });
});
