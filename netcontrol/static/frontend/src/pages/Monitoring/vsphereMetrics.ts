/**
 * The values a VMware vSphere collection measures of its hosts, virtual
 * machines and datastores, as an alert rule or a suppression names them
 * (the backend's `netcontrol/integrations/vsphere/metrics.py` `METRICS`).
 */
export const VSPHERE_METRIC_OPTIONS: { value: string; label: string }[] = [
  { value: 'vsphere_cpu_pct', label: 'vSphere host CPU used %' },
  { value: 'vsphere_cpu_mhz', label: 'vSphere CPU used (MHz, host or virtual machine)' },
  { value: 'vsphere_memory_pct', label: 'vSphere host memory used %' },
  { value: 'vsphere_memory_mb', label: 'vSphere memory used (MB, host or virtual machine)' },
  { value: 'vsphere_guest_memory_mb', label: 'vSphere memory the guest is using (MB, virtual machine)' },
  { value: 'vsphere_storage_used_pct', label: 'vSphere storage used % (datastore or host)' },
  { value: 'vsphere_storage_used_bytes', label: 'vSphere storage used (bytes)' },
  { value: 'vsphere_storage_free_bytes', label: 'vSphere datastore free space (bytes)' },
  { value: 'vsphere_storage_capacity_bytes', label: 'vSphere datastore capacity (bytes)' },
  { value: 'vsphere_disk_latency_ms', label: 'vSphere disk latency (ms, host or virtual machine)' },
  { value: 'vsphere_net_in_bps', label: 'vSphere network traffic in (bps, host or virtual machine)' },
  { value: 'vsphere_net_out_bps', label: 'vSphere network traffic out (bps, host or virtual machine)' },
  { value: 'vsphere_snapshot_age_days', label: 'vSphere age of the oldest snapshot (days, virtual machine)' },
];
