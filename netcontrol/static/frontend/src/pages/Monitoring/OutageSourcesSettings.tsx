import { useId, useState } from 'react';

import { useOutageSources, useUpdateOutageSource, type OutageSource } from '@/api/outageSources';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { QueryError } from '@/components/QueryError';

/**
 * The outside outage sources (administrators only): on or off, the API token
 * and the country. See docs/meraki-alerts.md, "Outside outage sources".
 */
export function OutageSourcesSettings() {
  const sources = useOutageSources();
  if (sources.error && !sources.data) return <QueryError what="the outage source settings" query={sources} />;
  return (
    <>
      {(sources.data?.sources ?? []).map((source) => (
        <SourceSettings key={source.source} source={source} />
      ))}
    </>
  );
}

function SourceSettings({ source }: { source: OutageSource }) {
  const id = useId();
  const save = useUpdateOutageSource(source.source);
  const [token, setToken] = useState('');
  const [country, setCountry] = useState<string | null>(null);

  function saveFields() {
    save.mutate(
      { api_token: token.trim() || undefined, country: country ?? undefined },
      {
        onSuccess: () => {
          setToken('');
          setCountry(null);
        },
      },
    );
  }

  return (
    <details className="card card-sm">
      <summary style={{ cursor: 'pointer' }}>
        Outage source: {source.name}{' '}
        <span className="text-muted" style={{ fontSize: '0.85em' }}>{source.enabled ? 'on' : 'off'}</span>
      </summary>
      <div className="stack stack-sm" style={{ marginTop: '0.75rem' }}>
        {save.error && <Callout tone="danger">Could not save the {source.name} settings: {save.error.message}</Callout>}
        <div className="text-muted" style={{ fontSize: '0.85em' }}>
          While on, Plexus asks {source.name} about the network number and country of links with an open outage, and
          adds a known outage to the alert&apos;s likely cause. It needs your own API token with the Radar Read
          permission.
        </div>
        <label style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', margin: 0 }}>
          <input
            type="checkbox"
            checked={source.enabled}
            disabled={!source.has_api_token || save.isPending}
            onChange={(e) => save.mutate({ enabled: e.target.checked })}
          />
          Use {source.name}
        </label>
        <label className="form-label" htmlFor={`${id}-token`}>API token</label>
        <input
          id={`${id}-token`}
          className="form-input"
          type="password"
          autoComplete="off"
          value={token}
          placeholder={source.has_api_token ? 'Stored; type to replace' : ''}
          onChange={(e) => setToken(e.target.value)}
        />
        <label className="form-label" htmlFor={`${id}-country`}>Country of sites whose vendor names none</label>
        <input
          id={`${id}-country`}
          className="form-input"
          maxLength={2}
          value={country ?? source.country}
          placeholder="Two letters, e.g. US"
          onChange={(e) => setCountry(e.target.value)}
        />
        <div className="toolbar" style={{ margin: 0 }}>
          <BusyButton
            className="btn btn-sm btn-primary"
            busy={save.isPending}
            busyLabel="Saving…"
            disabled={!token.trim() && country === null}
            onClick={saveFields}
          >
            Save {source.name} settings
          </BusyButton>
          {source.has_api_token && (
            <button
              type="button"
              className="btn btn-sm btn-secondary"
              disabled={save.isPending}
              onClick={() => save.mutate({ api_token: '' })}
            >
              Remove token
            </button>
          )}
        </div>
      </div>
    </details>
  );
}
