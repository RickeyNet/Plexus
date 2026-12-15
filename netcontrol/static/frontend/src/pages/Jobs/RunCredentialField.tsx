import { useJobCredentials } from '@/api/jobs';

/** The credential a command run signs in with; '' is the default credential. */
export function RunCredentialField({ id, value, onChange }: { id: string; value: string; onChange: (value: string) => void }) {
  const query = useJobCredentials();
  return (
    <div className="form-group">
      <label className="form-label" htmlFor={id}>Credential</label>
      <select
        id={id}
        className="form-select"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        disabled={query.isError}
      >
        <option value="">Default credential</option>
        {(query.data ?? []).map((c) => (
          <option key={c.id} value={c.id}>{c.name}</option>
        ))}
      </select>
      {query.isError && (
        <small className="text-muted">Credentials could not be loaded. You may not have access to Credentials.</small>
      )}
    </div>
  );
}
