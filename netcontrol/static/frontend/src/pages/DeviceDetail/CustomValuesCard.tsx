import { useHostCustomValues } from '@/api/monitoring';
import { customValueText } from '@/pages/Monitoring/oidProfiles';

/**
 * Device Overview: the latest value of each custom OID the poll read from
 * the device (OID profiles; a table's rows; text and enum values too).
 * Nothing when the device has none.
 */
export function CustomValuesCard({ hostId }: { hostId: number }) {
  const query = useHostCustomValues(hostId);
  const values = query.data?.values ?? [];
  if (values.length === 0) return null;
  return (
    <div className="card">
      <h4 style={{ marginTop: 0 }}>Custom OID values</h4>
      <p className="text-muted" style={{ marginTop: 0 }}>
        The latest reading of the OID profiles that apply to this device, at {values[0].read_at}.
      </p>
      <div style={{ maxHeight: '24rem', overflow: 'auto' }}>
        <table className="data-table">
          <thead><tr><th>Value</th><th>Row</th><th>Reading</th><th>Metric</th></tr></thead>
          <tbody>
            {values.map((v) => (
              <tr key={`${v.metric}|${v.row_label}`}>
                <td>{v.label || v.metric}</td>
                <td>{v.row_label || <span className="text-muted">-</span>}</td>
                <td>{customValueText(v)}</td>
                <td><code>{v.metric}</code></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
