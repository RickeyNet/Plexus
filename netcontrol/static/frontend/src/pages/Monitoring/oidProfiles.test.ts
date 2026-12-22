import { describe, expect, it } from 'vitest';

import {
  assignmentText,
  customMetricOptions,
  customValueText,
  oidMappingsError,
  parseOidEntries,
  withMibEntry,
} from './oidProfiles';

const tcp = { oid: '1.3.6.1.2.1.6.9.0', metric_name: 'tcp_estab', label: 'TCP connections', type: 'gauge' };
const udp = { oid: '1.3.6.1.2.1.7.1.0', metric_name: 'udp_in', label: '', type: 'counter' };

describe('parseOidEntries', () => {
  it('reads the entries and skips what is not one', () => {
    const json = JSON.stringify([tcp, 'x', null, { oid: '1.3.6.1.2.1.1.3.0' }, { metric_name: 'm' }]);
    expect(parseOidEntries(json)).toEqual([tcp, { oid: '', metric_name: 'm', label: '', type: 'gauge' }]);
  });

  it('is empty for invalid JSON or a non-list', () => {
    expect(parseOidEntries('not json')).toEqual([]);
    expect(parseOidEntries('{"a": 1}')).toEqual([]);
    expect(parseOidEntries(undefined)).toEqual([]);
  });
});

describe('oidMappingsError', () => {
  it('accepts a list of entries that name an oid and a metric, and an empty list', () => {
    expect(oidMappingsError(JSON.stringify([tcp, udp]))).toBe('');
    expect(oidMappingsError('[]')).toBe('');
    expect(oidMappingsError('')).toBe('');
  });

  it('refuses text that is no JSON list', () => {
    expect(oidMappingsError('[{')).toBe('OID mappings must be valid JSON');
    expect(oidMappingsError(JSON.stringify(tcp))).toBe('OID mappings must be a JSON list');
  });

  it('names the first entry that is no mapping', () => {
    expect(oidMappingsError(JSON.stringify([tcp, 'x']))).toBe('OID mapping 2 must be an object');
    expect(oidMappingsError(JSON.stringify([tcp, [udp]]))).toBe('OID mapping 2 must be an object');
    expect(oidMappingsError(JSON.stringify([{ ...tcp, oid: ' ' }]))).toBe('OID mapping 1 needs "oid"');
    expect(oidMappingsError(JSON.stringify([tcp, { oid: udp.oid }]))).toBe('OID mapping 2 needs "metric_name"');
  });

  it('leaves the rules for the values to the server', () => {
    expect(oidMappingsError(JSON.stringify([{ ...tcp, metric_name: 'TCP', type: 'rate' }]))).toBe('');
  });
});

describe('customMetricOptions', () => {
  it('offers each custom metric once, the first profile by id naming it', () => {
    const profiles = [
      { id: 2, name: 'b', oids_json: JSON.stringify([{ ...tcp, label: 'Later label' }]) },
      { id: 1, name: 'a', oids_json: JSON.stringify([tcp, udp]) },
      { id: 3, name: 'broken', oids_json: 'not json' },
    ];
    expect(customMetricOptions(profiles)).toEqual([
      { value: 'custom_tcp_estab', label: 'TCP connections (custom OID)' },
      { value: 'custom_udp_in', label: 'udp_in per second (custom OID)' },
    ]);
  });
});

describe('custom pollers', () => {
  it('offers tables with the row a rule compares and leaves text entries out', () => {
    const profiles = [
      {
        id: 1,
        name: 'a',
        oids_json: JSON.stringify([
          { ...tcp, metric_name: 'fan', label: 'Fan speed', table: true, aggregate: 'min' },
          { ...tcp, metric_name: 'name', label: 'Name', type: 'text' },
          { ...tcp, metric_name: 'state', label: 'State', type: 'enum', table: true },
        ]),
      },
    ];
    expect(customMetricOptions(profiles)).toEqual([
      { value: 'custom_fan', label: 'Fan speed (custom OID, lowest row)' },
      { value: 'custom_state', label: 'State (custom OID, highest row)' },
    ]);
    expect(parseOidEntries(profiles[0].oids_json)[0]).toEqual({
      oid: tcp.oid, metric_name: 'fan', label: 'Fan speed', type: 'gauge', table: true, aggregate: 'min',
    });
  });

  it('adds a MIB object as an entry, replacing the empty placeholder', () => {
    const placeholder = '[{"oid": "", "metric_name": "", "label": "", "type": "gauge"}]';
    const column = { name: 'fanState', oid: '1.3.6.1.4.1.64999.1.1.3', kind: 'column', enums: { 1: 'ok' } };
    expect(JSON.parse(withMibEntry(placeholder, column))).toEqual([
      { oid: column.oid, metric_name: 'fan_state', label: 'fanState', type: 'enum', table: true, enum: { 1: 'ok' } },
    ]);
    const scalar = { name: 'sysUpTime', oid: '1.3.6.1.2.1.1.3', kind: 'scalar', enums: {} };
    const two = JSON.parse(withMibEntry(JSON.stringify([tcp]), scalar));
    expect(two[1]).toEqual({ oid: '1.3.6.1.2.1.1.3.0', metric_name: 'sys_up_time', label: 'sysUpTime', type: 'gauge' });
    expect(withMibEntry('not json', scalar)).toBe('not json');
    const name = { name: 'ifDescr', oid: '1.3.6.1.2.1.2.2.1.2', kind: 'column', syntax: 'DisplayString', enums: {} };
    expect(JSON.parse(withMibEntry('[]', name))[0]).toMatchObject({ type: 'text', table: true });
    const index = { name: 'ifIndex', oid: '1.3.6.1.2.1.2.2.1.1', kind: 'column', syntax: 'InterfaceIndex', enums: {} };
    expect(JSON.parse(withMibEntry('[]', index))[0]).toMatchObject({ type: 'gauge', table: true });
  });

  it('shows a value and an assignment in words', () => {
    expect(customValueText({ num_value: 2, text_value: 'down' })).toBe('down (2)');
    expect(customValueText({ num_value: 7, text_value: '7' })).toBe('7');
    expect(customValueText({ num_value: null, text_value: 'edge-a' })).toBe('edge-a');
    expect(customValueText({ num_value: 12.345, text_value: null })).toBe('12.35');
    expect(assignmentText(2, 1)).toBe('2 groups and 1 device');
    expect(assignmentText(0, 3)).toBe('3 devices');
  });
});
