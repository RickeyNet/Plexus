import { useOidProfiles } from '@/api/monitoring';
import { useRestPollers } from '@/api/restPollers';

import { customMetricOptions } from './oidProfiles';
import { mergeMetricOptions, restMetricOptions } from './restPollers';

/** The metrics of the custom OID profiles and the REST pollers
 *  (custom_<metric_name>), for the metric pickers of alert and baseline
 *  rules, graph templates and dashboard panels. */
export function useCustomMetricOptions(enabled = true): { value: string; label: string }[] {
  const data = useOidProfiles(null, enabled).data;
  const rest = useRestPollers(enabled).data;
  return mergeMetricOptions(
    customMetricOptions(Array.isArray(data) ? data : (data?.profiles ?? [])),
    restMetricOptions(rest?.pollers ?? []),
  );
}
