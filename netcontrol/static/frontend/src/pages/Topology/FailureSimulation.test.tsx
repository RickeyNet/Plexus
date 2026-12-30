import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import type { FailureImpact } from '@/api/failure';

import { CHANGED, LOST, UNDECIDED, impact } from './failureFixtures';
import { FailureSimulation, type FailureSimulationProps } from './FailureSimulation';
import type { FailurePick } from './failureSim';

const DEVICE: FailurePick = { kind: 'device', id: '2' };
const LINK: FailurePick = { kind: 'link', id: 'e25' };
const LABELS: Record<string, string> = { 'device:2': 'Dist 01', 'link:e25': 'Dist 01 to Branch 01', 'site:3': 'Site East' };
const SHARE = 'https://plexus.example.com/topology?fail=device%3A2';
const NOW = Date.parse('2026-12-30T09:10:00Z');

function render(report: FailureImpact | undefined, change: Partial<FailureSimulationProps> = {}) {
  const picks = change.picks ?? [DEVICE];
  return renderToStaticMarkup(
    <FailureSimulation
      picks={picks}
      applied={report ? picks : []}
      labelOf={(pick) => LABELS[`${pick.kind}:${pick.id}`] ?? pick.id}
      note=""
      result={{ data: report, error: null, isError: false, isFetching: false, dataUpdatedAt: NOW, refetch: () => {} }}
      narrow={false}
      shareUrl={SHARE}
      selected={null}
      sites={[{ id: 3, name: 'Site East' }]}
      circuits={[{ id: 7, cid: 'CKT-1001' }]}
      onToggle={() => {}}
      onSimulate={() => {}}
      onSelect={() => {}}
      onDownload={() => {}}
      onClose={() => {}}
      {...change}
    />,
  );
}

describe('FailureSimulation', () => {
  it('before a run: offers the picks, a site and a circuit, and says nothing is changed', () => {
    const html = render(undefined, { picks: [] });
    expect(html).toContain('Nothing is changed on the network.');
    expect(html).toContain('<option value="3">Site East</option>');
    expect(html).toContain('<option value="7">CKT-1001</option>');
    // Nothing to simulate yet.
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Simulate failure<\/button>/);
    expect(html).not.toContain('This is a simulation');
  });

  it('one failure: says it is a simulation and how old the data is, and lists the lost path', () => {
    const html = render(impact({}, [LOST]));
    expect(html).toContain('This is a simulation');
    expect(html).toContain('Nothing was failed or changed on the network.');
    expect(html).toContain('The oldest data this rests on was collected 2d ago');
    expect(html).toContain('<strong>Failed together:</strong> Dist 01');
    expect(html).toContain('Lost: 1');
    expect(html).toContain('Undecided: 0');
    expect(html).toContain('Changed: 0');
    expect(html).toContain('5 saved paths, 4 not affected');
    expect(html).toContain('Path 11');
    expect(html).toContain('192.0.2.10 to 198.51.100.20 (tcp/443)');
    expect(html).toContain('Core 01 has no route left to 198.51.100.20.');
    expect(html).toContain('Show on map');
  });

  it('a result can be shared by its link and downloaded', () => {
    const html = render(impact({}, [LOST]));
    expect(html).toContain('<a href="https://plexus.example.com/topology?fail=device%3A2">Link to this result</a>');
    expect(html).toContain('Copy link');
    expect(html).toContain('>Download</button>');
  });

  it('two at once: names both, each removable, and lists the changed path with its new way', () => {
    const report = impact(
      { failed: [{ kind: 'device', node: 2, label: 'Dist 01' }, { kind: 'link', edge: 'e25', label: 'Dist 01 to Branch 01' }] },
      [CHANGED, LOST],
    );
    const html = render(report, { picks: [DEVICE, LINK] });
    expect(html).toContain('<strong>Failed together:</strong> Dist 01, Dist 01 to Branch 01');
    expect(html).toContain('aria-label="Remove Dist 01"');
    expect(html).toContain('aria-label="Remove Dist 01 to Branch 01"');
    expect(html).toContain('Lost: 1');
    expect(html).toContain('Changed: 1');
    expect(html).toContain('static route via Dist 02');
    // Worst first: the lost path is listed before the changed one.
    expect(html.indexOf('Path 11')).toBeLessThan(html.indexOf('Path 12'));
  });

  it('an undecided path is counted apart, with why and what to collect', () => {
    const html = render(impact({}, [UNDECIDED]));
    expect(html).toContain('Undecided: 1');
    expect(html).toContain('Lost: 0');
    expect(html).toContain('badge-warning');
    expect(html).toContain('Collect the routing state of a router in area 0.');
    expect(html).toContain('<td>Unknown</td>');
  });

  it('a site failed as a whole is listed once, with what belongs to it', () => {
    const report = impact({ failed: [{ kind: 'site', id: 3, label: 'Site East', parts: ['Edge 01', 'Core 01 Gi0/0/0'] }] });
    const html = render(report, { picks: [{ kind: 'site', id: '3' }] });
    expect(html).toContain('Site East (site: Edge 01, Core 01 Gi0/0/0)');
    expect(html).toContain('site: Site East ');
    expect(html).toContain('Dist 01: down. It is failed.');
    // A picked site is not offered again.
    expect(html).not.toContain('<option value="3">Site East</option>');
    expect(html).toContain('No saved path is affected by this failure.');
  });

  it('phone width: the paths are cards, not a table, and nothing is left out', () => {
    const html = render(impact({}, [LOST, UNDECIDED, CHANGED]), { narrow: true });
    expect(html).not.toContain('<table');
    expect(html).toContain('<ul class="stack-sm"');
    expect(html.match(/<li class="card card-sm card-inset">/g)).toHaveLength(3);
    for (const text of ['Path 11', 'Path 12', 'Path 13', 'Allowed now, with the failure: <strong>Unknown</strong>', 'This is a simulation', 'Link to this result']) {
      expect(html).toContain(text);
    }
    expect(html.match(/Show on map/g)).toHaveLength(3);
    // The wide layout of the same result is the table.
    expect(render(impact({}, [LOST]))).toContain('<table');
  });

  it('changed picks keep the earlier result on screen and say whose it is', () => {
    const html = render(impact({}, [LOST]), { picks: [DEVICE, LINK], applied: [DEVICE] });
    expect(html).toContain('The picks have changed. The result below is still for Dist 01.');
    expect(html).toContain('Path 11');
  });

  it('says so when the fifth pick is refused, while one runs and when it fails', () => {
    expect(render(undefined, { note: 'At most 4 can be failed together. Remove one to pick another.' })).toContain('At most 4 can be failed together.');
    const running = { data: undefined, error: null, isError: false, isFetching: true, dataUpdatedAt: 0, refetch: () => {} };
    expect(render(undefined, { result: running })).toContain('This can take up to a minute.');
    const failed = { ...running, isFetching: false, isError: true, error: new Error('Nothing on the map is tied to circuit CKT-1001: give a termination a device and an interface.') };
    const html = render(undefined, { result: failed });
    expect(html).toContain('Failed to load the failure simulation');
    expect(html).toContain('Nothing on the map is tied to circuit CKT-1001');
  });

  it('an account limited to some groups is told what is left out, and gets no saved path counts', () => {
    const report = impact({
      limited: true,
      saved_paths: { available: false, checked: 0, not_checked: 0, not_affected: 0, affected: [] },
      left_out: ['Saved paths are not checked: they cover the whole map, and you can read a part of it.'],
    });
    const html = render(report);
    expect(html).toContain('Saved paths are not checked');
    expect(html).not.toContain('saved paths,');
    expect(html).not.toContain('No saved path is affected');
  });
});
