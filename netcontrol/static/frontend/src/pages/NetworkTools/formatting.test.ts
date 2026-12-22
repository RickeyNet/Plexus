import { describe, expect, it } from 'vitest';

import type { FlowApplication } from '@/api/networkTools';
import { alertSubjectLink, FLOW_ALERT_RULES_PATH } from '@/pages/Monitoring/helpers';

import { flowApplicationLabel, flowApplicationPort, flowInterfaceLabel, formatBytes } from './formatting';

describe('flowInterfaceLabel', () => {
  it('names the interface with its device when they differ', () => {
    expect(flowInterfaceLabel({ if_index: 2, if_name: 'LAN', if_device: 'igb1' })).toBe('LAN (igb1)');
  });

  it('shows one name when name and device are the same', () => {
    expect(flowInterfaceLabel({ if_index: 3, if_name: 'Gi0/1', if_device: 'Gi0/1' })).toBe('Gi0/1');
  });

  it('falls back to the index when the host has no names', () => {
    expect(flowInterfaceLabel({ if_index: 7, if_name: null, if_device: null })).toBe('ifIndex 7');
    expect(flowInterfaceLabel({ if_index: 0 })).toBe('None (index 0)');
  });
});

describe('formatBytes', () => {
  it('scales to the largest unit', () => {
    expect(formatBytes(0)).toBe('0 B');
    expect(formatBytes(2048)).toBe('2.0 KB');
  });
});

function app(fields: Partial<FlowApplication>): FlowApplication {
  return {
    app_key: 'p:443/6',
    application_id: '',
    definition_id: null,
    application_source: 'port',
    service_name: 'HTTPS',
    description: '',
    port: 443,
    protocol: 6,
    protocol_name: 'TCP',
    total_bytes: 1,
    flow_count: 1,
    ...fields,
  };
}

describe('flow application rows', () => {
  it('names a port row with its protocol', () => {
    expect(flowApplicationLabel(app({}))).toBe('HTTPS (TCP)');
    expect(flowApplicationPort(app({}))).toBe('443/TCP');
  });

  it('names an exporter application alone, with no port', () => {
    const row = app({ app_key: 'a:13:453', application_source: 'exporter', service_name: 'secure-web', port: 0 });
    expect(flowApplicationLabel(row)).toBe('secure-web');
    expect(flowApplicationPort(row)).toBe('-');
  });

  it('shows a custom definition by its port range', () => {
    const row = app({ app_key: 'd:2', application_source: 'custom', service_name: 'Build cache', description: 'ports 8000-8100' });
    expect(flowApplicationLabel(row)).toBe('Build cache');
    expect(flowApplicationPort(row)).toBe('ports 8000-8100');
  });
});

describe('flow alert links', () => {
  it('opens the flow alert rules for a flow alert with no host', () => {
    expect(alertSubjectLink({ host_id: null, subject_kind: 'flow', subject_ref: '3' })).toBe(FLOW_ALERT_RULES_PATH);
  });
});
