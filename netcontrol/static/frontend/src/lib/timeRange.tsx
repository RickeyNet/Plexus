import { useCallback, useMemo, useState, type ReactNode } from 'react';
import { useLocation, useNavigate } from 'react-router';

import { TimeRangeContext, type TimeRange, type TimeRangeContextValue } from './timeRange-context';
import {
  DEFAULT_TIME_RANGE,
  TIME_RANGE_STORAGE_KEY,
  hasTimeRange,
  isTimeRangePreset,
  parseStoredTimeRange,
  parseTimeRange,
} from './timeRangeMap';

function readStoredRange(): TimeRange {
  try {
    return parseStoredTimeRange(localStorage.getItem(TIME_RANGE_STORAGE_KEY));
  } catch {
    return DEFAULT_TIME_RANGE;
  }
}

/**
 * The range is `?range=` in the URL of a `hasTimeRange` page. A URL without a valid one keeps the range
 * last shown (at first the remembered preset); `TimeRangeBar` then writes it
 * into the URL. Must be inside the router.
 */
export function TimeRangeProvider({ children }: { children: ReactNode }) {
  const location = useLocation();
  const navigate = useNavigate();
  const fromUrl = hasTimeRange(location.pathname)
    ? parseTimeRange(new URLSearchParams(location.search).get('range'))
    : null;
  const [held, setHeld] = useState<TimeRange>(readStoredRange);
  if (fromUrl && fromUrl !== held) setHeld(fromUrl);
  const range = fromUrl ?? held;

  const setRange = useCallback(
    (next: TimeRange) => {
      const params = new URLSearchParams(location.search);
      params.set('range', next);
      navigate({ search: `?${params}`, hash: location.hash }, { state: location.state });
      if (!isTimeRangePreset(next)) return;
      try {
        localStorage.setItem(TIME_RANGE_STORAGE_KEY, next);
      } catch {
        // Private mode / blocked storage: the choice just won't be remembered.
      }
    },
    [location, navigate],
  );

  const value = useMemo<TimeRangeContextValue>(() => ({ range, setRange }), [range, setRange]);

  return <TimeRangeContext.Provider value={value}>{children}</TimeRangeContext.Provider>;
}
