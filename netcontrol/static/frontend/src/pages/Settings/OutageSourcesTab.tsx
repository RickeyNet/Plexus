import { useId, useState } from 'react';

import { ApiError } from '@/api/client';
import { useOutageSources, useTestOutageSource, useUpdateOutageSource, type OutageSource } from '@/api/outageSources';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { useDialogs } from '@/components/DialogProvider-context';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';

import { SectionCard } from './SectionCard';
import { useReportUnsaved } from './unsaved-context';

/**
 * Settings > Outage sources (administrators only): one section per source the
 * server lists, with what it says about itself, on or off, the API key, a test
 * and, where the source is asked about countries, the country. A new source
 * needs nothing here.
 */
export function OutageSourcesTab() {
  const sources = useOutageSources();
  if (!sources.data) {
    if (!sources.error) return <LoadingState />;
    if (sources.error instanceof ApiError && sources.error.status === 403) {
      return <Callout tone="danger">Only administrators can see and change outage sources.</Callout>;
    }
    return <QueryError what="the outage source settings" query={sources} />;
  }
  return (
    <div className="stack">
      {sources.data.sources.map((source) => (
        <SourceSettings key={source.source} source={source} />
      ))}
    </div>
  );
}

function SourceSettings({ source }: { source: OutageSource }) {
  const id = useId();
  const { confirm } = useDialogs();
  const save = useUpdateOutageSource(source.source);
  const test = useTestOutageSource(source.source);
  const [token, setToken] = useState('');
  const [country, setCountry] = useState<string | null>(null);
  const entered = token.trim();
  useReportUnsaved(`${source.name} settings`, entered !== '' || (country !== null && country !== source.country));

  function saveFields() {
    // A test result is about what was there before this save.
    test.reset();
    save.mutate(
      { api_token: entered || undefined, country: country ?? undefined },
      {
        onSuccess: () => {
          setToken('');
          setCountry(null);
        },
      },
    );
  }

  async function removeKey() {
    const sure = await confirm({
      title: `Remove the ${source.name} API key`,
      message: `Plexus deletes the saved key and turns ${source.name} off.`,
      confirmLabel: 'Remove key',
    });
    if (!sure) return;
    test.reset();
    save.mutate({ api_token: '' }, { onSuccess: () => setToken('') });
  }

  return (
    <SectionCard title={source.name} description={source.covers}>
      <div className="stack stack-sm">
        <div>
          <Badge tone={source.paid ? 'warning' : 'success'}>{source.paid ? 'Paid' : 'Free'}</Badge>{' '}
          <span className="text-muted">{source.cost}</span>
        </div>
        <div className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
          What is sent to {source.name}, over HTTPS from the Plexus server:
          <ul style={{ margin: 'var(--space-1) 0' }}>
            {source.sends.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
          {source.asks_country
            ? `A test sends the key and one country code: the one entered below, or ${source.check_country} when there is none.`
            : 'A test sends the same request.'}
        </div>
        {save.error && <Callout tone="danger">Could not save the {source.name} settings: {save.error.message}</Callout>}
        <label style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', margin: 0 }}>
          <input
            type="checkbox"
            checked={source.enabled}
            disabled={!source.has_api_token || save.isPending}
            onChange={(e) => save.mutate({ enabled: e.target.checked })}
          />
          Use {source.name}
        </label>
        <label className="form-label" htmlFor={`${id}-token`}>{source.name} API key</label>
        <input
          id={`${id}-token`}
          className="form-input"
          type="password"
          autoComplete="off"
          aria-describedby={`${id}-token-help`}
          value={token}
          placeholder={source.has_api_token ? 'Saved; type to replace' : ''}
          onChange={(e) => {
            test.reset();
            setToken(e.target.value);
          }}
        />
        <div id={`${id}-token-help`} className="text-muted" style={{ fontSize: 'var(--text-sm)' }}>
          {source.token_help} {source.has_api_token ? 'A key is saved. It is never shown again.' : 'No key is saved.'}
        </div>
        {source.asks_country && (
          <>
            <label className="form-label" htmlFor={`${id}-country`}>Country of sites whose vendor names none</label>
            <input
              id={`${id}-country`}
              className="form-input"
              maxLength={2}
              value={country ?? source.country}
              placeholder="Two letters, e.g. US"
              onChange={(e) => {
                test.reset();
                setCountry(e.target.value);
              }}
            />
          </>
        )}
        {test.error && <Callout tone="danger">Could not test {source.name}: {test.error.message}</Callout>}
        {test.data && (
          <Callout tone={test.data.ok ? 'success' : 'danger'}>
            {test.data.message}
            {test.variables?.api_token ? ' The entered key is not saved yet.' : ''}
          </Callout>
        )}
        <div className="toolbar" style={{ margin: 0 }}>
          <BusyButton
            className="btn btn-sm btn-primary"
            busy={save.isPending}
            busyLabel="Saving…"
            disabled={!entered && country === null}
            onClick={saveFields}
          >
            Save {source.name} settings
          </BusyButton>
          <BusyButton
            className="btn btn-sm btn-secondary"
            busy={test.isPending}
            busyLabel="Testing…"
            disabled={save.isPending || (!entered && !source.has_api_token)}
            onClick={() => test.mutate({ api_token: entered || undefined, country: country ?? undefined })}
          >
            Test {source.name} key
          </BusyButton>
          {source.has_api_token && (
            <button
              type="button"
              className="btn btn-sm btn-secondary"
              disabled={save.isPending}
              onClick={() => void removeKey()}
            >
              Remove {source.name} key
            </button>
          )}
        </div>
      </div>
    </SectionCard>
  );
}
