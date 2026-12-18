import { type ComponentProps, useMemo } from 'react';

import { useHostAlertMarks } from '@/api/dashboard';
import { alertMarks, marksWithin } from '@/lib/alertMarks';
import { TimeSeriesChart } from '@/lib/echart';
import { useTimeRange } from '@/lib/timeRange-context';

/**
 * A device chart that marks the alerts raised or cleared on this device
 * within the plotted time range (the page's range, custom dates included).
 */
export function HostChart({ hostId, ...props }: { hostId: number | null | undefined } & ComponentProps<typeof TimeSeriesChart>) {
  const { range } = useTimeRange();
  const alerts = useHostAlertMarks(hostId, range);
  const marks = useMemo(
    () => marksWithin(alertMarks(alerts.data), props.series),
    [alerts.data, props.series],
  );
  return <TimeSeriesChart {...props} annotations={marks} />;
}
