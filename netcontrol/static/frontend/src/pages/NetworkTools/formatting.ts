/** Shared display helpers for the Network Tools pages. */

import type { FlowApplication, FlowTalker } from '@/api/networkTools';

export function flowAsnLabel(row: FlowTalker): string | undefined {
  if (row.asn == null) return undefined;
  return row.asn_organization ? `${row.asn_organization} (AS${row.asn})` : `AS${row.asn}`;
}

export function formatBytes(bytes: number | null | undefined): string {
  if (!bytes || bytes <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  const i = Math.floor(Math.log(bytes) / Math.log(1024));
  const idx = Math.min(i, units.length - 1);
  return `${(bytes / Math.pow(1024, idx)).toFixed(1)} ${units[idx]}`;
}


/**
 * The label of an interface index a flow record carries: its name, with
 * the device when that differs (`LAN (igb1)`), else the index alone
 * (`ifIndex 3`). Index 0 is no interface: traffic the exporter itself
 * sent, or a flow without a route.
 */
export function flowInterfaceLabel(row: {
  if_index: number;
  if_name?: string | null;
  if_device?: string | null;
}): string {
  const name = (row.if_name ?? '').trim();
  const device = (row.if_device ?? '').trim();
  if (name && device && device !== name) return `${name} (${device})`;
  if (name || device) return name || device;
  return row.if_index === 0 ? 'None (index 0)' : `ifIndex ${row.if_index}`;
}

/** Who named an application row. */
export const FLOW_APPLICATION_SOURCES: Record<FlowApplication['application_source'], string> = {
  exporter: 'Exporter',
  custom: 'Custom',
  port: 'Port',
};

/** The port and protocol an application row stands for ('-' when the exporter named it). */
export function flowApplicationPort(r: FlowApplication): string {
  if (r.application_source === 'exporter') return '-';
  if (r.application_source === 'custom') return r.description || '-';
  return `${r.port}/${r.protocol_name || r.protocol}`;
}

/** The chart label of an application row: its name, with the port it is known by. */
export function flowApplicationLabel(r: FlowApplication): string {
  const name = r.service_name || `port-${r.port}`;
  return r.application_source === 'port' ? `${name} (${r.protocol_name || r.protocol})` : name;
}
