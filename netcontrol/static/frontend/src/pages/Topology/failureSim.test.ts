import { describe, expect, it } from 'vitest';

import { CHANGED, LOST, UNDECIDED, impact, impactPath } from './failureFixtures';
import {
  MAX_PICKS,
  beforeText,
  dataAge,
  failureMarks,
  failureParam,
  groupCounts,
  hasMarks,
  impactCsv,
  impactFileName,
  pathGroup,
  pickLabel,
  readFailure,
  samePicks,
  shareLink,
  sortedPaths,
  togglePick,
  toRequest,
  type FailurePick,
} from './failureSim';

const DEVICE: FailurePick = { kind: 'device', id: '2' };
const LINK: FailurePick = { kind: 'link', id: 'e13' };
const NOW = Date.parse('2026-12-30T09:10:00Z');

describe('picking what fails', () => {
  it('adds a pick and takes it out again', () => {
    const one = togglePick([], DEVICE);
    expect(one).toEqual({ picks: [DEVICE], note: '' });
    expect(togglePick(one.picks, { ...DEVICE })).toEqual({ picks: [], note: '' });
  });

  it('refuses a fifth pick and keeps the four', () => {
    const four: FailurePick[] = ['1', '2', '3', '4'].map((id) => ({ kind: 'device', id }));
    const next = togglePick(four, { kind: 'site', id: '9' });
    expect(next.picks).toEqual(four);
    expect(next.note).toContain(`At most ${MAX_PICKS}`);
  });

  it('gives the server each kind under its own name', () => {
    expect(toRequest([])).toBeNull();
    expect(toRequest([DEVICE, LINK, { kind: 'site', id: '3' }, { kind: 'circuit', id: '7' }])).toEqual({
      devices: ['2'],
      links: ['e13'],
      sites: [3],
      circuits: [7],
    });
  });

  it('names a pick as the map, the sites and the circuits do', () => {
    const names = {
      nodes: [{ id: 1, label: 'Core 01' }, { id: 3, label: 'Dist 02' }],
      edges: [{ id: 'e13', from: 1, to: 3 }],
      sites: [{ id: 3, name: 'Site East' }],
      circuits: [{ id: 7, cid: 'CKT-1001' }],
    };
    expect(pickLabel(LINK, names)).toBe('Core 01 to Dist 02');
    expect(pickLabel({ kind: 'device', id: '3' }, names)).toBe('Dist 02');
    expect(pickLabel({ kind: 'site', id: '3' }, names)).toBe('Site East');
    expect(pickLabel({ kind: 'circuit', id: '7' }, names)).toBe('CKT-1001');
    expect(pickLabel({ kind: 'circuit', id: '8' }, names)).toBe('Circuit 8');
  });
});

describe('the link of a result', () => {
  it('holds the picks and reads them back, whatever a link id contains', () => {
    const picks: FailurePick[] = [DEVICE, { kind: 'link', id: 'a,b:c d' }, { kind: 'site', id: '3' }];
    const params = new URLSearchParams({ fail: failureParam(picks) ?? '' });
    expect(readFailure(new URLSearchParams(params.toString()))).toEqual(picks);
    expect(failureParam([])).toBeNull();
  });

  it('drops what is not a pick, a repeat and a fifth', () => {
    const read = (fail: string) => readFailure(new URLSearchParams({ fail }));
    expect(read('device:2,device:2,router:9,site:east,circuit:0,link:')).toEqual([DEVICE]);
    expect(read('device:1,device:2,device:3,device:4,device:5')).toHaveLength(MAX_PICKS);
    expect(readFailure(new URLSearchParams())).toEqual([]);
  });

  it('keeps the rest of the address', () => {
    const link = shareLink('https://plexus.example.com/topology?group=4', [DEVICE, LINK]);
    expect(link).toBe('https://plexus.example.com/topology?group=4&fail=device%3A2%2Clink%3Ae13');
    expect(readFailure(new URL(link).searchParams)).toEqual([DEVICE, LINK]);
    expect(shareLink(link, [])).toBe('https://plexus.example.com/topology?group=4');
  });

  it('tells the same picks in another order from other picks', () => {
    expect(samePicks([DEVICE, LINK], [LINK, DEVICE])).toBe(true);
    expect(samePicks([DEVICE], [DEVICE, LINK])).toBe(false);
  });
});

describe('the saved paths of a result', () => {
  it('groups each result as lost, changed or undecided', () => {
    expect(pathGroup(LOST)).toBe('lost');
    expect(pathGroup(impactPath({ id: 1, after: 'blocked' }))).toBe('lost');
    expect(pathGroup(CHANGED)).toBe('changed');
    expect(pathGroup(impactPath({ id: 1, after: 'survives_in_part' }))).toBe('changed');
    expect(pathGroup(UNDECIDED)).toBe('undecided');
    expect(pathGroup(impactPath({ id: 1, after: 'ends_at_failed' }))).toBe('ended');
  });

  it('never counts a path that was not checked as anything but undecided', () => {
    expect(pathGroup(impactPath({ id: 1, after: 'unknown', checked: false, before: null }))).toBe('undecided');
    expect(beforeText(null)).toBe('Not checked');
    expect(beforeText('allowed')).toBe('Allowed');
  });

  it('lists the worst first and counts each group', () => {
    const paths = [CHANGED, UNDECIDED, LOST];
    expect(sortedPaths(paths).map((p) => p.id)).toEqual([11, 13, 12]);
    expect(groupCounts(paths)).toEqual({ lost: 1, undecided: 1, changed: 1, ended: 0 });
  });
});

describe('the map of a result', () => {
  it('one failure: the failed device, the lost path where it runs now', () => {
    const marks = failureMarks(impact({}, [LOST]), [DEVICE]);
    expect([...marks.failedNodes]).toEqual(['2']);
    expect(marks.nodes.get('1')).toBe('lost');
    expect(marks.nodes.get('4')).toBe('lost');
    expect(marks.edges.get('e24')).toBe('lost');
    expect(marks.cutOff.size).toBe(0);
  });

  it('two at once: both are failed, and a changed path is drawn where it would run', () => {
    const report = impact(
      { failed: [{ kind: 'device', node: 2, label: 'Dist 01' }, { kind: 'link', edge: 'e25', label: 'Dist 01 to Branch 01' }] },
      [CHANGED],
    );
    const marks = failureMarks(report, [DEVICE, { kind: 'link', id: 'e25' }]);
    expect([...marks.failedNodes]).toEqual(['2']);
    expect([...marks.failedEdges]).toEqual(['e25']);
    expect(marks.edges.get('e13')).toBe('changed');
    expect(marks.edges.get('e34')).toBe('changed');
    // The path it takes now is drawn only when the path is the one selected.
    expect(marks.edges.has('e12')).toBe(false);
    expect(failureMarks(report, [DEVICE], 12).edges.get('e12')).toBe('was');
  });

  it('an undecided path is drawn where it runs now, and the worse result wins a shared link', () => {
    const marks = failureMarks(impact({}, [CHANGED, UNDECIDED, LOST]), [DEVICE]);
    expect(marks.edges.get('e25')).toBe('undecided');
    expect(marks.nodes.get('5')).toBe('undecided');
    expect(marks.edges.get('e12')).toBe('lost');
    expect(marks.nodes.get('1')).toBe('lost');
    expect(marks.edges.get('e13')).toBe('changed');
  });

  it('draws one path alone when it is selected', () => {
    const marks = failureMarks(impact({}, [UNDECIDED, LOST]), [DEVICE], 13);
    expect(marks.edges.get('e25')).toBe('undecided');
    expect(marks.edges.get('e12')).toBe('undecided');
    expect(marks.edges.has('e24')).toBe(false);
  });

  it('marks a device that is cut off apart from one that is failed', () => {
    const report = impact({
      devices: [
        { node: 2, host_id: 2, label: 'Dist 01', before: 'up', after: 'down', reason: 'It is failed.' },
        { node: 'b1', host_id: null, label: 'Branch 01', before: 'up', after: 'unreachable', reason: 'No link.' },
      ],
    });
    const marks = failureMarks(report, [DEVICE]);
    expect([...marks.cutOff]).toEqual(['b1']);
    expect(marks.failedNodes.has('b1')).toBe(false);
  });

  it('draws no path for a row that carries none (not checked, or an answer from before paths were sent)', () => {
    const bare = impactPath({ id: 14, after: 'unknown', checked: false, before: null, map: undefined });
    const marks = failureMarks(impact({ devices: [] }, [bare]), [LINK]);
    expect(marks.nodes.size + marks.edges.size).toBe(0);
    expect([...marks.failedEdges]).toEqual(['e13']);
  });

  it('draws the picks alone before there is a result, and nothing with no picks', () => {
    const marks = failureMarks(null, [DEVICE, LINK]);
    expect(hasMarks(marks)).toBe(true);
    expect(marks.nodes.size + marks.edges.size).toBe(0);
    expect(hasMarks(failureMarks(null, []))).toBe(false);
  });
});

describe('how old the data is, and the download', () => {
  it('says when the oldest data was collected', () => {
    expect(dataAge('2026-12-28T09:10:00Z', NOW)).toContain('was collected 2d ago');
    expect(dataAge(null, NOW)).toContain('No collection date is known');
  });

  it('downloads a file that says it is a simulation, what failed and each path', () => {
    const csv = impactCsv(impact({}, [LOST, UNDECIDED]), 'https://plexus.example.com/topology?fail=device%3A2', NOW);
    const lines = csv.trim().split('\r\n');
    expect(lines[0]).toBe('Kind,Name,Detail,Before,After,Result,Why');
    expect(lines[1]).toContain('This is a simulation');
    expect(lines[1]).toContain('2d ago');
    expect(lines[2]).toContain('fail=device%3A2');
    expect(lines[3]).toBe('Failed,Dist 01,,,,device,');
    expect(lines[4]).toContain('Saved path,Path 11,192.0.2.10 to 198.51.100.20 (tcp/443),allowed,Lost,Lost,');
    expect(lines[5]).toContain('Unknown,Undecided,');
    expect(csv).toContain('Device,Dist 01,,up,down,,It is failed.');
    expect(impactFileName(NOW)).toBe('failure-simulation-2026-12-30.csv');
  });
});
