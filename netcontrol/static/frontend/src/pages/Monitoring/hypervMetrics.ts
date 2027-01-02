/**
 * The values measured of Microsoft Hyper-V servers and their virtual
 * machines (reported by the Windows server agents), as an alert rule or a
 * suppression names them (the backend's
 * `netcontrol/integrations/hyperv/metrics.py` `METRICS`).
 */
export const HYPERV_METRIC_OPTIONS: { value: string; label: string }[] = [
  { value: 'hyperv_cpu_pct', label: 'Hyper-V CPU used % (server or virtual machine)' },
  { value: 'hyperv_memory_pct', label: 'Hyper-V server memory used %' },
  { value: 'hyperv_memory_assigned_mb', label: 'Hyper-V memory assigned (MB, virtual machine or all on a server)' },
  { value: 'hyperv_running_machines', label: 'Hyper-V virtual machines running (server)' },
  { value: 'hyperv_storage_used_pct', label: 'Hyper-V datastore used %' },
  { value: 'hyperv_storage_used_bytes', label: 'Hyper-V datastore used space (bytes)' },
  { value: 'hyperv_storage_free_bytes', label: 'Hyper-V datastore free space (bytes)' },
  { value: 'hyperv_storage_capacity_bytes', label: 'Hyper-V datastore capacity (bytes)' },
];
