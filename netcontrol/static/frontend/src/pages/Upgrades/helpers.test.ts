import { describe, expect, it } from 'vitest';

import {
  bootModeDisplay,
  campaignShowsCpld,
  campaignStatusBadgeClass,
  campaignStatusLabel,
  formatBytes,
  formatEta,
  formatScheduledTime,
  holdBeforeCommit,
  isUpsCampaign,
  isUpsFirmwareFile,
  liveStreamStatus,
  phaseColumnLabel,
  phaseLabel,
  phaseStatusDone,
  phaseStatusLabel,
  upgradeStepCopy,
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
  it('hides it for a UPS campaign', () => {
    expect(campaignShowsCpld([{ cpld_applies: true }], true)).toBe(false);
  });
  it('keeps showing it when the server does not send the field', () => {
    expect(campaignShowsCpld([{}, {}], false)).toBe(true);
  });
});
