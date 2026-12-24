// The "What Meraki reports" section of the alert detail page, rendered without
// a DOM; invented data only.
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import type { AlertVendorEvidenceMatch } from '@/api/monitoring';

import { VendorEvidence } from './VendorEvidence';
import { evidenceDevices } from './vendorEvidenceParts';

function match(fields: Partial<AlertVendorEvidenceMatch> = {}): AlertVendorEvidenceMatch {
  return {
    alert_key: 'meraki:1:d:Q2AP-0000-0001:device_down',
    title: 'Access point unreachable',
    message: 'Access point unreachable (lobby-ap)',
    condition: 'device_down',
    alert_type: 'unreachable',
    severity: 'warning',
    status: 'open',
    started_at: '2026-11-10 08:00:00',
    resolved_at: '',
    first_seen: '2026-11-10 08:00:00',
    last_seen: '2026-11-10 08:05:00',
    device_serial: 'Q2AP-0000-0001',
    device_name: 'lobby-ap',
    product_type: 'wireless',
    network_name: 'Branch',
    match: 'resource',
    late: false,
    seen_via: ['poll'],
    detail: {},
    ...fields,
  };
}

describe('VendorEvidence', () => {
  it('renders nothing for an alert with no vendor evidence', () => {
    expect(renderToStaticMarkup(<VendorEvidence evidence={null} />)).toBe('');
    expect(renderToStaticMarkup(<VendorEvidence evidence={undefined} />)).toBe('');
  });

  it('shows a 100 Mbps port as context with its port and read time', () => {
    const html = renderToStaticMarkup(
      <VendorEvidence
        evidence={{
          source: 'meraki',
          total: 1,
          ambiguous: false,
          matches: [
            match({
              wireless: {
                serial: 'Q2AP-0000-0001',
                ethernet_status: 'ok',
                telemetry: null,
                ethernet: {
                  observed_at: '2026-11-10 08:05:00',
                  stale: false,
                  role: 'context',
                  reduced: true,
                  power_text: 'Power: POE (PoE connected, AC not connected)',
                  power: { mode: 'poe', ac_connected: false, poe_connected: true },
                  text: 'Port 1: 100 Mbps full duplex. Context only: Meraki does not say this speed caused the problem.',
                  ports: [{ name: 'Port 1', speed_mbps: 100, duplex: 'full', reduced: true, text: 'Port 1: 100 Mbps full duplex' }],
                },
              },
            }),
          ],
        }}
      />,
    );
    expect(html).toContain('Ethernet (context)');
    expect(html).toContain('Port 1: 100 Mbps full duplex');
    expect(html).toContain('Context only');
    expect(html).toContain('Power: POE (PoE connected, AC not connected)');
    // One sentence each: the read time ends its own, the power source ends with one full stop.
    const text = html.split(/<[^>]+>/).join('');
    expect(text).toMatch(/Read \S.*?\. Power: POE \(PoE connected, AC not connected\)\.(?!\.)/);
  });

  it('says when the Ethernet status was not readable', () => {
    const html = renderToStaticMarkup(
      <VendorEvidence
        evidence={{
          source: 'meraki',
          total: 1,
          ambiguous: false,
          matches: [match({ wireless: { serial: 'Q2AP-0000-0001', ethernet_status: 'denied', ethernet: null, telemetry: null } })],
        }}
      />,
    );
    expect(html).toContain('not readable');
    expect(html).toContain('Access point unreachable');
  });

  it('shows the readings of the switch port a Meraki alert is about', () => {
    const html = renderToStaticMarkup(
      <VendorEvidence
        evidence={{
          source: 'meraki',
          total: 1,
          ambiguous: false,
          matches: [
            match({
              switch: {
                serial: 'Q2SW-0000-0001',
                status: 'ok',
                port: '1',
                port_name: 'uplink-a',
                observed_at: '2026-11-10 08:00:00',
                readings: [{ label: 'Errors', value: 'CRC align errors' }],
                text: 'Port 1 (uplink-a): Errors: CRC align errors.',
              },
            }),
          ],
        }}
      />,
    );
    expect(html).toContain('Port 1 (uplink-a): Errors: CRC align errors.');
    expect(html).toContain('At the last collection');
  });

  it('shows the readings of the WAN uplink a Meraki alert is about', () => {
    const html = renderToStaticMarkup(
      <VendorEvidence
        evidence={{
          source: 'meraki',
          total: 1,
          ambiguous: false,
          matches: [
            match({
              wan: {
                serial: 'Q2MX-0000-0001',
                status: 'ok',
                interface: 'wan1',
                peer: '',
                observed_at: '2026-11-10 08:00:00',
                readings: [{ label: 'loss', value: 'not reported' }],
                text: 'Uplink wan1: loss: not reported.',
              },
            }),
          ],
        }}
      />,
    );
    expect(html).toContain('Uplink wan1: loss: not reported.');
    expect(html).toContain('At the last collection');
  });

  it('shows the sensor, reading, threshold and time a Meraki sensor alert carries', () => {
    const html = renderToStaticMarkup(
      <VendorEvidence
        evidence={{
          source: 'meraki',
          total: 1,
          ambiguous: false,
          matches: [
            match({
              sensor: {
                serial: 'Q3MT-0000-0001',
                sensor_name: 'cold-room-1',
                status: 'ok',
                metric: 'temperature',
                reading: { value: 31.5, unit: '°C', text: '' },
                threshold: { value: 30, unit: '°C', direction: '>', duration_seconds: null },
                observed_at: '2026-11-10 08:00:00',
                stale: true,
                text: 'cold-room-1 (Q3MT-0000-0001): temperature 31.5°C; observed 2026-11-10 08:00:00 UTC; threshold > 30°C. This was the reading at that time and may be out of date.',
              },
            }),
          ],
        }}
      />,
    );
    expect(html).toContain('temperature 31.5°C; observed 2026-11-10 08:00:00 UTC; threshold &gt; 30°C');
    expect(html).toContain('may be out of date');
  });

  it('shows what a Meraki camera alert carries', () => {
    const html = renderToStaticMarkup(
      <VendorEvidence
        evidence={{
          source: 'meraki',
          total: 1,
          ambiguous: false,
          matches: [
            match({
              device: {
                serial: 'Q2MV-0000-0001',
                family: 'camera',
                status: 'ok',
                readings: [{ label: 'Model', value: 'MV12' }],
                text: 'lobby-cam (Q2MV-0000-0001) (camera): Model MV12; Zone Entrance. Only what Meraki\'s alert carries; Dashboard may show more.',
              },
            }),
          ],
        }}
      />,
    );
    expect(html).toContain('(camera): Model MV12; Zone Entrance');
    expect(html).toContain('Dashboard may show more');
  });

  it('says when Meraki reported nothing', () => {
    const html = renderToStaticMarkup(
      <VendorEvidence evidence={{ source: 'meraki', matches: [], total: 0, ambiguous: false }} />,
    );
    expect(html).toContain('Meraki reported no alert');
  });

  it('says some alerts are hidden from a limited viewer instead of none', () => {
    const html = renderToStaticMarkup(
      <VendorEvidence evidence={{ source: 'meraki', matches: [], total: 0, ambiguous: false, hidden: 2 }} />,
    );
    expect(html).toContain('2 alerts that your device access does not let you see');
    expect(html).not.toContain('Meraki reported no alert');
  });

  it('lists one match with its description, state and devices', () => {
    const html = renderToStaticMarkup(
      <VendorEvidence
        evidence={{
          source: 'meraki',
          total: 1,
          ambiguous: false,
          matches: [
            match({
              match: 'scope',
              late: true,
              status: 'resolved',
              resolved_at: '2026-11-10 09:00:00',
              detail: { resources: [{ serial: 'Q2AP-0000-0001', name: 'lobby-ap' }, { serial: 'Q2AP-0000-0002' }] },
            }),
          ],
        }}
      />,
    );
    expect(html).toContain('Access point unreachable (lobby-ap)');
    expect(html).toContain('Resolved');
    expect(html).toContain('Reported after this alert');
    expect(html).toContain('Lists this device among several');
    expect(html).toContain('Affects lobby-ap, Q2AP-0000-0002');
    expect(html).not.toContain('match equally well');
  });

  it('calls no match the cause when several match equally', () => {
    const html = renderToStaticMarkup(
      <VendorEvidence
        evidence={{
          source: 'meraki',
          total: 12,
          ambiguous: true,
          matches: [match(), match({ alert_key: 'meraki:1:d:Q2AP-0000-0001:packet_loss', title: 'Packet loss' })],
        }}
      />,
    );
    expect(html).toContain('match equally well');
    expect(html).toContain('Packet loss');
    expect(html).toContain('And 10 more.');
  });
});

describe('evidenceDevices', () => {
  it('names each listed device and skips what is not one', () => {
    expect(evidenceDevices({ resources: [{ deviceName: 'core-sw' }, { deviceSerial: 'Q2SW-1' }, 'x', null, {}] })).toEqual([
      'core-sw',
      'Q2SW-1',
    ]);
    expect(evidenceDevices({ resources: { truncated: true } })).toEqual([]);
    expect(evidenceDevices({})).toEqual([]);
  });

  it('shows the full incident: source, times, devices, hidden devices and a Dashboard link', () => {
    const html = renderToStaticMarkup(
      <VendorEvidence
        evidence={{
          source: 'meraki',
          total: 1,
          ambiguous: false,
          matches: [
            match({
              incident: {
                source: { provider: 'meraki', organization: 'Example Org', via: ['poll', 'webhook'], alert_type: 'x', category: '' },
                times: {
                  started_at: '2026-11-10 08:00:00',
                  resolved_at: '',
                  first_seen: '2026-11-10 08:00:00',
                  last_seen: '2026-11-10 08:05:00',
                  sent: [{ label: 'Updated at', value: '2026-11-10 08:04:00' }],
                },
                resources: [{ name: 'lobby-ap', serial: 'Q2AP-0000-0001', model: 'MR46', type: '', url: '' }],
                resource_count: 4,
                hidden_resources: 2,
                unlisted_resources: 1,
                readings: [{ label: 'Loss percent', value: '12.5%' }],
                dashboard_url: 'https://n1.meraki.com/Branch/n/abc/manage',
              },
            }),
          ],
        }}
      />,
    );
    expect(html).toContain('Source: Meraki organization Example Org, received by poll and webhook.');
    expect(html).toContain('Affects 4 devices: lobby-ap, 2 you cannot view, 1 not listed by Meraki.');
    expect(html).toContain('lobby-ap (Q2AP-0000-0001), MR46');
    expect(html).toContain('Loss percent: 12.5%');
    expect(html).toContain('href="https://n1.meraki.com/Branch/n/abc/manage"');
    expect(html).toContain('Updated at');
  });

  it('shows an older alert with no incident detail as before', () => {
    const html = renderToStaticMarkup(
      <VendorEvidence evidence={{ source: 'meraki', total: 1, ambiguous: false, matches: [match()] }} />,
    );
    expect(html).toContain('Access point unreachable');
    expect(html).not.toContain('Source: Meraki');
  });
});
