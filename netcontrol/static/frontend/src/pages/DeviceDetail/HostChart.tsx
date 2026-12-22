import { type ComponentProps, useMemo } from 'react';

import { useHostAlertMarks, useHostConfigChangeMarks, useHostDeploymentMarks } from '@/api/dashboard';
import { alertMarks, configChangeMarks, deploymentMarks, marksWithin } from '@/lib/alertMarks';
import { TimeSeriesChart } from '@/lib/echart';
import { useTimeRange } from '@/lib/timeRange-context';
import { useDeviceName } from './useDeviceName';

/**
 * A device chart that marks the alerts raised or cleared, the config changes
 * detected and the deployments started on this device within the plotted time range (the page's range, custom dates included).
 */
export function HostChart({ hostId, ...props }: { hostId: number | null | undefined } & ComponentProps<typeof TimeSeriesChart>) {
  const { range } = useTimeRange();
  const deviceName = useDeviceName(hostId ?? 0);
  const alerts = useHostAlertMarks(hostId, range);
  const changes = useHostConfigChangeMarks(hostId, range);
  const deployments = useHostDeploymentMarks(hostId, range);
  const marks = useMemo(
    () =>
      marksWithin(
        [...alertMarks(alerts.data), ...configChangeMarks(changes.data), ...deploymentMarks(deployments.data)],
        props.series,
      ),
    [alerts.data, changes.data, deployments.data, props.series],
  );
  // downloadName is the metric; the saved file adds the device.
  const downloadName = props.downloadName ? `${props.downloadName} ${deviceName}` : undefined;
  return <TimeSeriesChart {...props} downloadName={downloadName} annotations={marks} />;
}
