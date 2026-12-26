import { describe, expect, it } from 'vitest';

import { resolvedByText, suppressionStatus } from './helpers';

describe('suppressionStatus', () => {
  it('reads a repeating suppression from the server and never expires it', () => {
    const now = new Date('2026-01-05T12:00:00Z');
    const old = { starts_at: '2025-01-01 11:00:00', ends_at: '2025-01-01 13:00:00', recurrence: 'daily' };
    expect(suppressionStatus({ ...old, is_active: true }, now).label).toBe('Active');
    expect(suppressionStatus({ ...old, is_active: false }, now)).toEqual({ label: 'Repeats', tone: 'info', dim: false });
  });

  // The server stores UTC as "YYYY-MM-DD HH:MM:SS".
  const now = new Date('2026-01-05T12:00:00Z');

  it('is Active inside the window', () => {
    expect(suppressionStatus({ starts_at: '2026-01-05 11:00:00', ends_at: '2026-01-05 13:00:00' }, now)).toEqual({
      label: 'Active',
      tone: 'success',
      dim: false,
    });
  });

  it('is Scheduled before the start, and not dimmed', () => {
    expect(suppressionStatus({ starts_at: '2026-01-06 11:00:00', ends_at: '2026-01-06 13:00:00' }, now)).toEqual({
      label: 'Scheduled',
      tone: 'info',
      dim: false,
    });
  });

  it('is Expired from the end on, and dimmed', () => {
    const expired = { label: 'Expired', tone: 'neutral', dim: true };
    expect(suppressionStatus({ starts_at: '2026-01-04 11:00:00', ends_at: '2026-01-04 13:00:00' }, now)).toEqual(expired);
    expect(suppressionStatus({ starts_at: '2026-01-05 11:00:00', ends_at: '2026-01-05 12:00:00' }, now)).toEqual(expired);
  });

  it('tells Scheduled from Expired by more than the label', () => {
    const scheduled = suppressionStatus({ starts_at: '2026-01-06 11:00:00', ends_at: '2026-01-06 13:00:00' }, now);
    const expired = suppressionStatus({ starts_at: '2026-01-04 11:00:00', ends_at: '2026-01-04 13:00:00' }, now);
    expect(scheduled.tone).not.toBe(expired.tone);
    expect(scheduled.dim).not.toBe(expired.dim);
  });

  it('is not Active when a time cannot be read', () => {
    expect(suppressionStatus({ starts_at: '2026-01-05 11:00:00', ends_at: 'soon' }, now).label).toBe('Scheduled');
  });
});

describe('resolvedByText', () => {
  it('names Plexus, not the source, when Plexus closed the alert', () => {
    expect(resolvedByText('auto-resolved')).toBe('its source');
    expect(resolvedByText('auto-resolved (expired)')).toBe('Plexus (it expired)');
    expect(resolvedByText('auto-resolved (source no longer polled)')).toBe('Plexus (its source is no longer polled)');
    expect(resolvedByText('auto-resolved (not monitored)')).toBe('Plexus (a rule marks it as not monitored)');
    expect(resolvedByText('muted')).toBe('muted');
  });
});
