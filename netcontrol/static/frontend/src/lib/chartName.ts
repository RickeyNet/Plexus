/**
 * File name stem of a saved chart. A caller's `downloadName` (metric and
 * device or interface) wins; without one the axis name and the first series
 * ("bps eth0"), and "chart" when there is neither.
 */
export function chartDownloadName(
  downloadName: string | undefined,
  series: readonly { name: string }[],
  yAxisName?: string,
): string {
  if (downloadName && downloadName.trim() !== '') return downloadName;
  const parts = [yAxisName, series[0]?.name].filter((p): p is string => !!p && p.trim() !== '');
  return parts.length ? parts.join(' ') : 'chart';
}
