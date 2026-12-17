import { createContext, useContext } from 'react';

export const TIME_RANGE_PRESETS = ['1h', '6h', '24h', '7d', '30d', '90d', '365d'] as const;

export type TimeRangePreset = (typeof TIME_RANGE_PRESETS)[number];

/** Custom dates, both ends included: `2026-10-01..2026-10-31` (local days). */
export type CustomRange = `${string}..${string}`;

export type TimeRange = TimeRangePreset | CustomRange;

export interface TimeRangeContextValue {
  range: TimeRange;
  setRange: (range: TimeRange) => void;
  /** Line charts that can also draw the period before the range. */
  compare: boolean;
  setCompare: (compare: boolean) => void;
}

export const TimeRangeContext = createContext<TimeRangeContextValue | null>(null);

export function useTimeRange(): TimeRangeContextValue {
  const ctx = useContext(TimeRangeContext);
  if (!ctx) throw new Error('useTimeRange must be used inside <TimeRangeProvider>');
  return ctx;
}
