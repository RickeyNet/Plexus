/** Shown above configuration text the server returned with `secrets_masked`. */
export function SecretsMaskedNote() {
  return (
    <div style={{ fontSize: '0.85em', marginBottom: '0.75rem', color: 'var(--text-muted)' }}>
      Secrets (passwords, keys, SNMP communities) are shown masked.
    </div>
  );
}
