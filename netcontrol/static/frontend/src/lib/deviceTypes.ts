/**
 * Device types an inventory host can have: the keys the backend drivers are
 * registered under, with the label the host dialogs show. Shared by the
 * Inventory host dialog and the Topology page's "Add to inventory".
 */
/** The device types whose page shows the power state card and charts: an APC
 *  UPS, and the UPSs and power strips read into the same state. */
export const POWER_UNIT_TYPES: readonly string[] = [
  'apc_ups',
  'eaton_ups',
  'vertiv_ups',
  'raritan_pdu',
  'servertech_pdu',
];

/** The device types whose page shows the NAS state card: a Synology NAS, and
 *  the storage systems read into the same state (a QNAP NAS has no storage
 *  reading yet, so no card). */
export const NAS_TYPES: readonly string[] = ['synology_dsm', 'truenas', 'netapp_ontap'];

export const DEVICE_TYPES: readonly { value: string; label: string }[] = [
  { value: 'cisco_ios', label: 'Cisco IOS' },
  { value: 'cisco_xe', label: 'Cisco IOS-XE' },
  { value: 'cisco_nxos', label: 'Cisco NX-OS' },
  { value: 'cisco_xr', label: 'Cisco IOS-XR' },
  { value: 'cisco_asa', label: 'Cisco ASA' },
  { value: 'cisco_ftd', label: 'Cisco FTD / Firepower' },
  { value: 'arista_eos', label: 'Arista EOS' },
  { value: 'juniper_junos', label: 'Juniper Junos' },
  { value: 'fortinet', label: 'Fortinet FortiOS' },
  { value: 'paloalto_panos', label: 'Palo Alto PAN-OS' },
  { value: 'aruba_aoscx', label: 'Aruba AOS-CX' },
  { value: 'aruba_osswitch', label: 'Aruba AOS-Switch / HP ProCurve' },
  { value: 'aruba_instant_on', label: 'Aruba Instant On (SNMP only, the switch has no SSH)' },
  { value: 'netgear_prosafe', label: 'Netgear managed switch (M4250, M4300, M4350, M4500)' },
  { value: 'netgear_smart', label: 'Netgear smart switch (SNMP only, the switch has no SSH)' },
  { value: 'netgear_ap', label: 'Netgear access point (SNMP only)' },
  { value: 'dell_os10', label: 'Dell SmartFabric OS10 (monitored over SNMP)' },
  { value: 'extreme_exos', label: 'ExtremeXOS (monitored over SNMP)' },
  { value: 'hp_comware', label: 'HPE Comware (monitored over SNMP)' },
  { value: 'ruckus_fastiron', label: 'Ruckus ICX / FastIron (monitored over SNMP)' },
  { value: 'huawei_vrp', label: 'Huawei S series switch (monitored over SNMP)' },
  { value: 'ubiquiti_edgeswitch', label: 'Ubiquiti EdgeSwitch (monitored over SNMP)' },
  { value: 'mikrotik_routeros', label: 'MikroTik RouterOS (monitored over SNMP)' },
  { value: 'vyos', label: 'VyOS (monitored over SNMP)' },
  { value: 'ubiquiti_edgerouter', label: 'Ubiquiti EdgeRouter / EdgeOS (monitored over SNMP)' },
  { value: 'checkpoint_gaia', label: 'Check Point Gaia (monitored over SNMP)' },
  { value: 'sonicwall_sonicos', label: 'SonicWall SonicOS (monitored over SNMP)' },
  { value: 'watchguard_firebox', label: 'WatchGuard Firebox / Fireware (monitored over SNMP)' },
  { value: 'apc_ups', label: 'APC Smart-UPS (NMC, SNMP only)' },
  { value: 'eaton_ups', label: 'Eaton UPS (network card, SNMP only)' },
  { value: 'vertiv_ups', label: 'Vertiv Liebert UPS (SNMP only)' },
  { value: 'raritan_pdu', label: 'Raritan PX power strip (SNMP only)' },
  { value: 'servertech_pdu', label: 'Server Technology PRO power strip (SNMP only)' },
  { value: 'supermicro_bmc', label: 'Supermicro server BMC (SNMP only)' },
  { value: 'synology_dsm', label: 'Synology NAS (DSM, SNMP only)' },
  { value: 'qnap_nas', label: 'QNAP NAS (SNMP only)' },
  { value: 'netapp_ontap', label: 'NetApp ONTAP storage (SNMP only)' },
  { value: 'truenas', label: 'TrueNAS storage (SNMP only)' },
  { value: 'ruckus_smartzone', label: 'Ruckus SmartZone controller (SNMP only)' },
  { value: 'extreme_wireless', label: 'Extreme wireless controller (SNMP only)' },
  { value: 'ubiquiti_unifi_ap', label: 'Ubiquiti UniFi access point (SNMP only)' },
  { value: 'printer', label: 'Printer (standard Printer MIB, SNMP only)' },
  { value: 'apc_netbotz', label: 'APC NetBotz Rack Monitor (SNMP only)' },
  { value: 'geist_watchdog', label: 'Vertiv Geist environmental monitor (SNMP only)' },
  { value: 'cato_socket', label: 'Cato Socket (SNMP only)' },
  // Read over its OPNsense source's API (backup, health) and SNMP; no SSH.
  // A source collection sets it on the inventory host it matches.
  { value: 'opnsense', label: 'OPNsense firewall (API and SNMP, no SSH)' },
  { value: 'icmp_only', label: 'ICMP-only (ping liveness, no SNMP/SSH)' },
];

/** The short name of a device type, without the label's note in brackets; an unlisted key as is. */
export function deviceTypeName(value: string): string {
  return DEVICE_TYPES.find((t) => t.value === value)?.label.split(' (')[0] ?? value;
}

/** The device type a new host gets when nothing says otherwise. */
export const DEFAULT_DEVICE_TYPE = 'cisco_ios';
