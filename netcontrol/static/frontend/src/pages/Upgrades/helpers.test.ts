import { describe, expect, it } from 'vitest';

import {
  isLockedInEdit,
  bootModeDisplay,
  campaignShowsCpld,
  campaignStatusBadgeClass,
  campaignStatusLabel,
  commitNeedsOverride,
  commitWaitText,
  formatBytes,
  formatEta,
  formatScheduledTime,
  holdBeforeCommit,
  isAwaitingCommit,
  isUpsCampaign,
  isUpsFirmwareFile,
  liveStreamStatus,
  overrideReasonError,
  phaseColumnLabel,
  phaseLabel,
  phaseStatusDone,
  phaseStatusLabel,
  devicePhaseText,
  planCommit,
  stateReasons,
  upgradeStepCopy,
  campaignSupportsStep,
  deviceSupport,
  imagesForDevices,
  campaignShowsEpld,
  isEpldImage,
} from './helpers';

describe('liveStreamStatus', () => {
  it('names each socket state for the operator', () => {
    expect(liveStreamStatus('open')).toMatchObject({ label: 'Live', tone: 'success', live: true });
    expect(liveStreamStatus('connecting')).toMatchObject({ label: 'Connecting…', tone: 'info', live: false });
    expect(liveStreamStatus('closed')).toMatchObject({ label: 'Disconnected', tone: 'neutral', live: false });
    expect(liveStreamStatus('error')).toMatchObject({ label: 'Not connected', tone: 'danger', live: false });
  });

  it('never shows the raw state token', () => {
    for (const state of ['open', 'connecting', 'closed', 'error'] as const) {
      expect(liveStreamStatus(state).label.toLowerCase()).not.toBe(state);
    }
  });
});

describe('bootModeDisplay', () => {
  it('labels install, bundle and unread modes', () => {
    expect(bootModeDisplay('install')).toMatchObject({ label: 'INSTALL', badgeClass: 'badge-success' });
    expect(bootModeDisplay('bundle')).toMatchObject({ label: 'BUNDLE', badgeClass: 'badge-danger' });
    expect(bootModeDisplay('')).toMatchObject({ label: '-', badgeClass: '' });
    expect(bootModeDisplay(undefined).label).toBe('-');
  });
});

describe('formatEta', () => {
  it('renders scp-style clocks', () => {
    expect(formatEta(0)).toBe('00:00');
    expect(formatEta(54)).toBe('00:54');
    expect(formatEta(727.9)).toBe('12:07');
    expect(formatEta(3753)).toBe('1:02:33');
  });

  it('shows --:-- when unknown', () => {
    expect(formatEta(null)).toBe('--:--');
    expect(formatEta(undefined)).toBe('--:--');
    expect(formatEta(-1)).toBe('--:--');
    expect(formatEta(Infinity)).toBe('--:--');
  });
});

describe('holdBeforeCommit', () => {
  it('reads the option, or the retired verify option turned off', () => {
    expect(holdBeforeCommit({ hold_before_commit: true })).toBe(true);
    expect(holdBeforeCommit({ hold_before_commit: false, verify_upgrade: false })).toBe(false);
    expect(holdBeforeCommit({ verify_upgrade: false })).toBe(true);
    expect(holdBeforeCommit({ verify_upgrade: true })).toBe(false);
    expect(holdBeforeCommit({})).toBe(false);
  });
});

describe('formatBytes', () => {
  it('handles each scale', () => {
    expect(formatBytes(0)).toBe('0 B');
    expect(formatBytes(512)).toBe('512 B');
    expect(formatBytes(2048)).toBe('2.0 KB');
    expect(formatBytes(5 * 1024 * 1024)).toBe('5.0 MB');
    expect(formatBytes(2 * 1024 * 1024 * 1024)).toBe('2.00 GB');
  });
});

describe('phaseLabel', () => {
  it('maps known phases', () => {
    expect(phaseLabel('prestage')).toBe('Prestage');
    expect(phaseLabel('verify_prestage')).toBe('Check Status');
  });

  it('falls back to title-cased input for unknown phases', () => {
    expect(phaseLabel('do_something_else')).toBe('Do Something Else');
  });
});

describe('campaignStatusBadgeClass', () => {
  it('prefers failed over running', () => {
    expect(campaignStatusBadgeClass('prestage_failed', true)).toBe('badge-danger');
  });
  it('returns info for running campaigns', () => {
    expect(campaignStatusBadgeClass('running_prestage', true)).toBe('badge-info');
  });
  it('returns success for complete', () => {
    expect(campaignStatusBadgeClass('prestage_complete', false)).toBe(
      'badge-success',
    );
  });
  it('falls back to secondary', () => {
    expect(campaignStatusBadgeClass('created', false)).toBe('badge-secondary');
    expect(campaignStatusBadgeClass(null, false)).toBe('badge-secondary');
  });
  it('marks scheduled and missed as warning even when armed', () => {
    // A scheduled campaign keeps an armed task, so isRunning is true.
    expect(campaignStatusBadgeClass('scheduled_activate', true)).toBe(
      'badge-warning',
    );
    expect(campaignStatusBadgeClass('activate_missed', false)).toBe(
      'badge-warning',
    );
  });
});

describe('campaignStatusLabel', () => {
  it('maps known statuses to friendly text', () => {
    expect(campaignStatusLabel('scheduled_activate')).toBe('Reload scheduled');
    expect(campaignStatusLabel('running_activate')).toBe('Activating (reload)…');
    expect(campaignStatusLabel('activate_missed')).toBe(
      'Reload missed — reschedule',
    );
  });
  it('falls back generically for unknown phase statuses', () => {
    expect(campaignStatusLabel('transfer_failed')).toBe('Transfer failed');
    expect(campaignStatusLabel(null)).toBe('Created');
  });
});

describe('formatScheduledTime', () => {
  it('returns null for missing or unparseable input', () => {
    expect(formatScheduledTime(null)).toBeNull();
    expect(formatScheduledTime('not-a-date')).toBeNull();
  });
  it('derives a relative span from the parsed instant', () => {
    const iso = '2026-06-01T12:30:00+00:00';
    const now = Date.UTC(2026, 5, 1, 12, 0, 0);
    expect(formatScheduledTime(iso, now)?.relative).toBe('in 30m');
  });
});

describe('APC Smart-UPS campaigns', () => {
  it('recognises UPS firmware file names', () => {
    expect(isUpsFirmwareFile('SRT1025UPS_15-0.enc')).toBe(true);
    expect(isUpsFirmwareFile('SRTL1227UPS_01-2.enc')).toBe(true);
    expect(isUpsFirmwareFile('cat9k_iosxe.17.09.04a.SPA.bin')).toBe(false);
    expect(isUpsFirmwareFile('firmware.enc')).toBe(false);
    expect(isUpsFirmwareFile(null)).toBe(false);
  });

  it('detects a UPS campaign from its devices or its images', () => {
    expect(isUpsCampaign({}, [{ ups_id: '1025' }])).toBe(true);
    expect(isUpsCampaign({ '1025': 'SRT1025UPS_15-0.enc' }, [])).toBe(true);
    expect(isUpsCampaign({ '9300': 'cat9k_iosxe.17.09.04a.SPA.bin' }, [{ ups_id: '' }])).toBe(false);
    expect(isUpsCampaign({}, [])).toBe(false);
  });

  it('describes UPS steps without a reload', () => {
    const ups = upgradeStepCopy(true);
    expect(ups.activateNow).toBe('Install now');
    expect(ups.activate).toContain('output stays on');
    expect(upgradeStepCopy(false).activateNow).toBe('Activate now (reload)');
  });
});

describe('Firmware (CPLD) step', () => {
  it('names the phase, its column and its campaign statuses', () => {
    expect(phaseLabel('cpld')).toBe('Firmware (CPLD)');
    expect(phaseColumnLabel('cpld')).toBe('CPLD');
    expect(phaseColumnLabel('verify')).toBe('Verify');
    expect(campaignStatusLabel('running_cpld')).toBe('Upgrading supervisor CPLD…');
    expect(campaignStatusLabel('cpld_complete')).toBe('CPLD done');
    expect(campaignStatusLabel('cpld_failed')).toBe('Firmware (CPLD) failed');
  });

  it('counts a skipped device as done and names it', () => {
    expect(phaseStatusDone('skipped')).toBe(true);
    expect(phaseStatusDone('completed')).toBe(true);
    expect(phaseStatusDone('manual')).toBe(false);
    expect(phaseStatusLabel('skipped')).toBe('Not applicable');
    expect(phaseStatusLabel('manual')).toBe('Manual');
  });

  it('describes the reload in the switch step copy', () => {
    expect(upgradeStepCopy(false).cpld).toContain('standby reloads');
  });
});

describe('campaignShowsCpld', () => {
  it('hides the CPLD step when no device applies', () => {
    expect(campaignShowsCpld([{ cpld_applies: false }, { cpld_applies: false }], false)).toBe(false);
  });
  it('shows it when one device applies', () => {
    expect(campaignShowsCpld([{ cpld_applies: false }, { cpld_applies: true }], false)).toBe(true);
  });
  it('shows it while a device is not known yet', () => {
    expect(campaignShowsCpld([{ cpld_applies: false }, { cpld_applies: null }], false)).toBe(true);
  });
  it('hides it for a UPS campaign', () => {
    expect(campaignShowsCpld([{ cpld_applies: true }], true)).toBe(false);
  });
  it('keeps showing it when the server does not send the field', () => {
    expect(campaignShowsCpld([{}, {}], false)).toBe(true);
  });
});

describe('hold before commit', () => {
  const NOW = Date.parse('2026-12-21T12:40:00Z');

  it('knows a held device and what its comparison needs', () => {
    expect(isAwaitingCommit({ phase: 'awaiting_commit' })).toBe(true);
    expect(isAwaitingCommit({ phase: 'verified' })).toBe(false);
    expect(commitNeedsOverride({ state_verdict: 'passed' })).toBe(false);
    expect(commitNeedsOverride({ state_verdict: 'failed' })).toBe(true);
    expect(commitNeedsOverride({ state_verdict: '' })).toBe(true);
    expect(commitNeedsOverride({})).toBe(true);
  });

  it('reads stored reasons from text, a list, or nothing', () => {
    expect(stateReasons('["2 neighbors lost","VLAN 10 gone"]')).toEqual(['2 neighbors lost', 'VLAN 10 gone']);
    expect(stateReasons(['a', ''])).toEqual(['a']);
    expect(stateReasons('not json')).toEqual([]);
    expect(stateReasons('{"a":1}')).toEqual([]);
    expect(stateReasons(null)).toEqual([]);
  });

  it('counts the override reason trimmed, 10 to 500 characters', () => {
    expect(overrideReasonError('too short')).toMatch(/at least 10/);
    expect(overrideReasonError('   short   ')).toMatch(/at least 10/);
    expect(overrideReasonError('Neighbor was unplugged on purpose')).toBeUndefined();
    expect(overrideReasonError('x'.repeat(501))).toMatch(/500/);
    expect(overrideReasonError('x'.repeat(500))).toBeUndefined();
  });

  const devices = [
    { id: 1, phase: 'awaiting_commit', state_verdict: 'passed', state_reasons: '[]' },
    { id: 2, phase: 'awaiting_commit', state_verdict: 'failed', state_reasons: '["1 interface down"]' },
    { id: 3, phase: 'verified', state_verdict: 'failed', state_reasons: '[]' },
    { id: 4, phase: 'committing', state_verdict: 'passed' },
  ];

  it('plans Commit all waiting over only the devices that wait', () => {
    expect(planCommit(devices)).toEqual({
      ids: [1, 2],
      failed: [{ id: 2, reasons: ['1 interface down'] }],
      needsOverride: true,
      secondPeer: false,
    });
  });

  it('upgrades the second switch of a vPC pair only when it is picked, with a reason', () => {
    const pair = [
      ...devices,
      { id: 9, phase: 'awaiting_commit', pair_state: 'waiting', state_verdict: '', state_reasons: '["peer-link: down"]' },
    ];
    expect(planCommit(pair).ids).toEqual([1, 2]);
    expect(planCommit(pair, [9])).toEqual({
      ids: [9],
      failed: [{ id: 9, reasons: ['peer-link: down'] }],
      needsOverride: true,
      secondPeer: true,
    });
  });

  it('words the phases that are neither done nor failed', () => {
    const pending = { phase: 'pair_check_pending', phase_detail: 'Upgraded, pair check pending' };
    expect(devicePhaseText(pending)).toBe('Upgraded, pair check pending');
    expect(devicePhaseText({ phase: 'completed', phase_detail: 'Upgraded, pair check pending' })).toBe('completed');
    expect(devicePhaseText({})).toBe('pending');
  });

  it('plans one device without asking for an override when it passed', () => {
    expect(planCommit(devices, [1])).toEqual({ ids: [1], failed: [], needsOverride: false, secondPeer: false });
  });

  it('drops a device that no longer waits', () => {
    expect(planCommit(devices, [3, 4])).toEqual({ ids: [], failed: [], needsOverride: false, secondPeer: false });
  });

  it('counts the time left to the auto-abort and warns under 30 minutes', () => {
    const ok = commitWaitText('2026-12-21T14:32:00Z', '2026-12-21T12:40:00Z', '', NOW);
    expect(ok.tone).toBe('neutral');
    expect(ok.text).toMatch(/^Rolls back at .+ \(in 1 h 52 min\), read at /);
    const soon = commitWaitText('2026-12-21T13:05:00Z', null, '', NOW);
    expect(soon.tone).toBe('warning');
    expect(soon.text).toMatch(/\(in 25 min\)$/);
    expect(commitWaitText('2026-12-21T12:40:30Z', null, '', NOW).text).toMatch(/under 1 min/);
  });

  it('says the time has passed, and that Verify reads the switch', () => {
    const gone = commitWaitText('2026-12-21T12:00:00Z', null, '', NOW);
    expect(gone.tone).toBe('danger');
    expect(gone.text).toMatch(/probably rolled back.*Verify/);
  });

  it('shows the stored timer text when there is no deadline', () => {
    expect(commitWaitText(null, null, 'Auto-abort timer is inactive.', NOW)).toEqual({
      text: 'Auto-abort timer is inactive.',
      tone: 'neutral',
    });
    expect(commitWaitText('', null, '', NOW).text).toMatch(/Read timer/);
  });

  it('labels the commit phase', () => {
    expect(phaseLabel('commit')).toBe('Commit');
  });
});

describe('isLockedInEdit', () => {
  it('locks a device that is running, waiting for Commit or being committed', () => {
    expect(isLockedInEdit({ phase: 'awaiting_commit' })).toBe(true);
    expect(isLockedInEdit({ phase: 'committing' })).toBe(true);
    expect(isLockedInEdit({ phase: 'transfer', transfer_status: 'running' })).toBe(true);
    expect(isLockedInEdit({ phase: 'verified', activate_status: 'completed' })).toBe(false);
  });
});

describe('Upgrade EPLD', () => {
  it('shows the step only when a device has it', () => {
    expect(campaignShowsEpld([{ upgrade_steps: ['activate'] }, {}])).toBe(false);
    expect(campaignShowsEpld([{ upgrade_steps: ['activate'] }, { upgrade_steps: ['activate', 'epld'] }])).toBe(true);
  });

  it('names the step, its results and a device that is done', () => {
    expect(phaseLabel('epld')).toBe('Upgrade EPLD');
    expect(campaignStatusLabel('epld_partial')).toBe('EPLDs partly done');
    expect(campaignStatusLabel('epld_failed')).toBe('Upgrade EPLD failed');
    expect(devicePhaseText({ phase: 'epld_done' })).toBe('EPLDs up to date');
    expect(upgradeStepCopy(false).epld).toContain('reloads');
  });

  it('does not count a waiting device as done, and keeps a running one in the campaign', () => {
    expect(phaseStatusDone('held')).toBe(false);
    expect(isLockedInEdit({ phase: 'epld', epld_status: 'running' })).toBe(true);
  });

  it('tells an EPLD image from a software image', () => {
    expect(isEpldImage({ platform: 'nxos_epld' })).toBe(true);
    expect(isEpldImage({ platform: 'nxos' })).toBe(false);
  });
});

describe('device type support', () => {
  const support = {
    default_device_type: 'xe',
    device_types: {
      xe: { steps: ['activate', 'issu'], image_platform: 'iosxe', refusal: '' },
      ups: { steps: ['activate'], image_platform: 'ups', refusal: '' },
    },
  };

  it('treats a host with no type as the default, and an unlisted type as unsupported', () => {
    expect(deviceSupport('', support)?.steps).toContain('issu');
    expect(deviceSupport('other', support)?.steps).toEqual([]);
    expect(deviceSupport('other', undefined)).toBeNull();
  });

  it('offers the images that fit the chosen devices', () => {
    const images = [{ platform: 'iosxe' }, { platform: 'ups' }];
    expect(imagesForDevices(images, ['ups'], support)).toEqual([{ platform: 'ups' }]);
    expect(imagesForDevices(images, [], support)).toEqual(images);
  });

  it('keeps a step button only when some device supports it', () => {
    expect(campaignSupportsStep([{ upgrade_steps: [] }], 'activate')).toBe(false);
    expect(campaignSupportsStep([{ upgrade_steps: [] }, { upgrade_steps: ['activate'] }], 'activate')).toBe(true);
    expect(campaignSupportsStep([{}], 'activate')).toBe(true);
  });
});
