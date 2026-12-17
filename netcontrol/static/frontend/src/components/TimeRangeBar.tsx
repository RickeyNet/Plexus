import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useState, type FormEvent } from 'react';
import { useLocation, useNavigate } from 'react-router';

import { invalidateMetricQueries } from '@/lib/invalidateMetricQueries';
import { TIME_RANGE_PRESETS, useTimeRange, type TimeRange, type TimeRangePreset } from '@/lib/timeRange-context';
import { comparesOn, isCustomRange, isTimeRangePreset } from '@/lib/timeRangeMap';

export function TimeRangeBar() {
  const { range, setRange, compare, setCompare } = useTimeRange();
  const qc = useQueryClient();
  const location = useLocation();
  const navigate = useNavigate();
  const custom = !isTimeRangePreset(range);
  const [open, setOpen] = useState(false);

  // The bar is only on pages the range applies to: keep it in their URL, so a
  // reload, a copied link and Back all show it, and drop an invalid one.
  useEffect(() => {
    const params = new URLSearchParams(location.search);
    if (params.get('range') === range && (!compare || params.get('compare') === 'previous')) return;
    params.set('range', range);
    if (compare) params.set('compare', 'previous');
    navigate({ search: `?${params}`, hash: location.hash }, { replace: true, state: location.state });
  }, [location, navigate, range, compare]);

  return (
    <div className="time-range-bar">
      <div className="time-range-presets" role="group" aria-label="Time range">
        {TIME_RANGE_PRESETS.map((p) => (
          <button
            key={p}
            type="button"
            className={`time-range-btn${range === p ? ' active' : ''}`}
            aria-pressed={range === p}
            onClick={() => {
              setOpen(false);
              setRange(p);
            }}
          >
            {p}
          </button>
        ))}
        <button
          type="button"
          className={`time-range-btn${custom ? ' active' : ''}`}
          aria-pressed={custom}
          aria-expanded={custom || open}
          onClick={() => setOpen((v) => !v)}
        >
          Custom
        </button>
      </div>
      {(custom || open) && <CustomDates key={range} range={range} onApply={setRange} />}
      {comparesOn(location.pathname) && (
        <button
          type="button"
          className={`time-range-btn${compare ? ' active' : ''}`}
          aria-pressed={compare}
          title="Also draw the period before, of the same length, on the line charts"
          onClick={() => setCompare(!compare)}
        >
          Compare with previous
        </button>
      )}
      <button
        type="button"
        className="btn btn-sm btn-secondary time-range-refresh"
        onClick={() => invalidateMetricQueries(qc)}
        title="Refresh"
        aria-label="Refresh"
      >
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <polyline points="23 4 23 10 17 10" />
          <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10" />
        </svg>
      </button>
    </div>
  );
}

const pad = (n: number) => String(n).padStart(2, '0');

function today(): string {
  const d = new Date();
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** First and last day of a custom range; applied together, when both are good. */
function CustomDates({ range, onApply }: { range: TimeRange; onApply: (range: TimeRange) => void }) {
  const [shownFrom = '', shownTo = ''] = isTimeRangePreset(range) ? [] : range.split('..');
  const [from, setFrom] = useState(shownFrom);
  const [to, setTo] = useState(shownTo);
  const [error, setError] = useState('');

  function apply(e: FormEvent) {
    e.preventDefault();
    const next = `${from}..${to}`;
    if (!from || !to) setError('Enter both dates.');
    else if (from > to) setError('The first date must not be after the last.');
    else if (from > today()) setError('The first date must not be in the future.');
    else if (!isCustomRange(next)) setError('Enter dates from 2000 on.');
    else {
      setError('');
      onApply(next);
    }
  }

  return (
    <form className="time-range-custom" onSubmit={apply} noValidate>
      <label>
        From
        <input type="date" className="form-input" value={from} max={today()} onChange={(e) => setFrom(e.target.value)} />
      </label>
      <label>
        To
        <input type="date" className="form-input" value={to} max={today()} onChange={(e) => setTo(e.target.value)} />
      </label>
      <button type="submit" className="btn btn-sm btn-secondary">
        Apply
      </button>
      {error && (
        <span className="time-range-error" role="alert">
          {error}
        </span>
      )}
    </form>
  );
}

/** Muted note shown when a panel can't honor the global range and clamps it. */
export function ClampedRangeHint({ requested, shown }: { requested: TimeRange; shown: TimeRangePreset }) {
  if (requested === shown) return null;
  return (
    <span
      className="text-muted"
      style={{ fontSize: '0.8rem', whiteSpace: 'nowrap' }}
      title={
        isTimeRangePreset(requested)
          ? `This view supports up to ${shown}`
          : 'This view always ends now, so it cannot show custom dates'
      }
    >
      (showing {shown})
    </span>
  );
}
