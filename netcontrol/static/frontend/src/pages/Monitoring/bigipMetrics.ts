/**
 * The health values measured of an F5 BIG-IP appliance at each collection of
 * its source, as an alert rule or a suppression names them (the backend's
 * `netcontrol/integrations/bigip/metrics.py` `METRICS`).
 */
export const BIGIP_METRIC_OPTIONS: { value: string; label: string }[] = [
  { value: 'bigip_cpu_pct', label: 'BIG-IP CPU used %' },
  { value: 'bigip_memory_pct', label: 'BIG-IP memory used %' },
  { value: 'bigip_tmm_memory_pct', label: 'BIG-IP TMM memory used %' },
  { value: 'bigip_disk_pct', label: 'BIG-IP fullest logical disk %' },
  { value: 'bigip_power_supplies_down', label: 'BIG-IP power supplies down' },
  { value: 'bigip_fans_down', label: 'BIG-IP fans down' },
  { value: 'bigip_temperature_c', label: 'BIG-IP hottest temperature sensor (C)' },
  { value: 'bigip_interfaces_down', label: 'BIG-IP interfaces down' },
];
