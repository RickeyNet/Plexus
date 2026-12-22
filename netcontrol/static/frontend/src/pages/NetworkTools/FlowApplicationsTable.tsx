import type { FlowApplication } from '@/api/networkTools';
import { BarChart } from '@/lib/echart';

import { FLOW_APPLICATION_SOURCES, flowApplicationLabel, flowApplicationPort, formatBytes } from './formatting';

/**
 * Top applications as a bar chart and a table: the name the exporter sent
 * (NBAR and similar), a custom definition's name, or the well-known port.
 * Traffic Analysis and the device Flow tab both show it.
 */
export function FlowApplicationsTable({ rows, height = 260 }: { rows: FlowApplication[]; height?: number }) {
  return (
    <>
      <BarChart
        categories={rows.map(flowApplicationLabel)}
        values={rows.map((r) => r.total_bytes)}
        valueFormatter={formatBytes}
        rotateLabels={45}
        height={height}
      />
      <table className="data-table table-sm" style={{ marginTop: '0.5rem' }}>
        <thead>
          <tr>
            <th>Application</th>
            <th>Named by</th>
            <th>Port / protocol</th>
            <th style={{ textAlign: 'right' }}>Traffic</th>
            <th style={{ textAlign: 'right' }}>Flows</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.app_key}>
              <td title={r.application_source === 'exporter' ? r.description : undefined}>
                {r.service_name || '-'}
              </td>
              <td>{FLOW_APPLICATION_SOURCES[r.application_source] ?? r.application_source}</td>
              <td>{flowApplicationPort(r)}</td>
              <td style={{ textAlign: 'right' }}>{formatBytes(r.total_bytes)}</td>
              <td style={{ textAlign: 'right' }}>{r.flow_count}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}
