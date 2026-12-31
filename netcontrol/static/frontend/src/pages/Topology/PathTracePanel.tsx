import { useEffect, useMemo, useRef, useState } from 'react';

import { usePathTrace, type PathDirection, type PathEnd, type PathHop, type PathItem, type PathLookup, type PathTrace as PathTraceResult, type PathTraceQuery } from '@/api/meraki';
import type { PathLogEvidence } from '@/api/opnsenseRules';
import { formatBackendDateTime } from '@/lib/datetime';
import { asUserText } from '@/lib/sourceUser';

import { hopEvidenceLines } from './filterlogEvidence';
import {
  destinationAppText,
  hopTitle,
  interfaceLines,
  itemRuleText,
  itemWhere,
  portsText,
  stageLabel,
  statusMark,
  traceDestination,
  traceEnds,
  traceHighlight,
  traceRoute,
  traceWay,
  verdictLabel,
  type TraceHighlight,
} from './pathTrace';

const MUTED = 'var(--text-muted)';
const WARNING = 'var(--warning)';
/** The longest ports line an item shows without being opened. */
const SHORT_PORTS = 60;

type TraceQuery = ReturnType<typeof usePathTrace>;

/** One word for where the other direction's trace stands. */
function verdictWord(trace: TraceQuery): string {
  if (trace.isPending) return 'tracing…';
  if (trace.error) return 'trace failed.';
  if (!trace.data?.applies) return 'no trace.';
  return `${verdictLabel(trace.data.verdict).label}.`;
}

/**
 * One direction of a trace; its summary and its ports are left out when they
 * repeat `overall` and `overallPorts`, the trace's own.
 */
function Direction({
  title,
  direction,
  overall,
  overallPorts,
}: {
  title: string;
  direction: PathDirection | undefined;
  overall: string;
  overallPorts: string | null;
}) {
  if (!direction) return null;
  const verdict = verdictLabel(direction.verdict);
  const ports = portsText(direction.ports);
  return (
    <div style={{ margin: '0.3rem 0 0 0' }}>
      <div>
        <strong>{title}</strong>: <span style={{ color: verdict.color }}>{verdict.label}</span>
        {direction.summary && direction.summary !== overall ? <span className="text-muted"> · {direction.summary}</span> : null}
        {ports && ports !== overallPorts ? <span className="text-muted"> · Ports: {ports}.</span> : null}
      </div>
      <HopList hops={direction.hops} />
      {(direction.paths ?? []).map((path, index) => {
        const other = verdictLabel(path.verdict);
        return (
          <details key={`${index}|${path.label}`} style={{ margin: '0.2rem 0 0 1.4rem' }}>
            <summary>
              Equal-cost path, {path.label}: <span style={{ color: other.color }}>{other.label}</span>
            </summary>
            <div className="text-muted">{path.summary}</div>
            <HopList hops={path.hops} />
          </details>
        );
      })}
    </div>
  );
}

/**
 * One step of a hop: the sentence naming the deciding rule, and, closed until
 * opened, the other matching rules and a ports line too long to show beside it.
 */
function HopItem({ item }: { item: PathItem }) {
  const mark = statusMark(item.status);
  const ports = portsText(item.ports);
  const longPorts = !!ports && ports.length > SHORT_PORTS;
  const rules = item.rules ?? [];
  return (
    <div style={{ display: 'flex', gap: '0.4rem', marginLeft: '1.4rem' }}>
      <span aria-label={item.status} style={{ color: mark.color, minWidth: '1em', textAlign: 'center' }}>
        {mark.mark}
      </span>
      <div>
        <span className="text-muted">{stageLabel(item.stage)} · </span>
        <strong>{itemWhere(item)}:</strong> {item.text}
        {ports && !longPorts ? <span className="text-muted"> Ports: {ports}.</span> : null}
        {rules.length || longPorts ? (
          <details>
            <summary className="text-muted" style={{ cursor: 'pointer' }}>
              {rules.length ? `Other matching rules (${rules.length})` : 'All ports'}
            </summary>
            {rules.length ? (
              <ul style={{ margin: 0, paddingLeft: '1.2rem' }}>
                {rules.map((rule, index) => (
                  <li key={index}>{itemRuleText(rule)}</li>
                ))}
              </ul>
            ) : null}
            {longPorts ? <div className="text-muted">Ports: {ports}.</div> : null}
          </details>
        ) : null}
      </div>
    </div>
  );
}

/** The hops of a path, numbered, each with what it applies and the state of its interfaces. */
function HopList({ hops }: { hops: PathHop[] }) {
  if (!hops.length) return null;
  return (
    <ol style={{ listStyle: 'none', margin: '0.15rem 0 0 0', padding: 0 }}>
      {hops.map((hop, index) => {
        const hopMark = statusMark(hop.status);
        return (
          <li key={`${index}|${hop.node ?? 'internet'}`} style={{ marginTop: '0.2rem' }}>
            <div style={{ display: 'flex', gap: '0.4rem' }}>
              <span aria-label={hop.status} style={{ color: hopMark.color, minWidth: '1em', textAlign: 'center' }}>
                {hopMark.mark}
              </span>
              <span style={{ fontWeight: 600 }}>{hopTitle(hop, index)}</span>
            </div>
            {hop.items.map((item, itemIndex) => (
              <HopItem key={itemIndex} item={item} />
            ))}
            {interfaceLines(hop.interfaces).map((line) => (
              <div
                key={line.text}
                style={{ display: 'flex', gap: '0.4rem', marginLeft: '1.4rem', color: line.warn ? WARNING : MUTED }}
              >
                <span aria-hidden="true" style={{ minWidth: '1em', textAlign: 'center' }}>
                  {line.warn ? '⚠' : '≡'}
                </span>
                <span>Interface · {line.text}</span>
              </div>
            ))}
            {hop.log_evidence && <HopLogEvidence evidence={hop.log_evidence} />}
          </li>
        );
      })}
    </ol>
  );
}

const TONE_COLOR: Partial<Record<string, string>> = { danger: 'var(--danger)', warning: WARNING };

/**
 * The firewall log evidence of a hop through an OPNsense firewall: what its
 * log shows of the rules the trace names and of the traced flow itself, and
 * plainly when the log contradicts the trace.
 */
function HopLogEvidence({ evidence }: { evidence: PathLogEvidence }) {
  const lines = hopEvidenceLines(evidence);
  if (!lines.length) return null;
  return (
    <div style={{ marginLeft: '1.4rem' }}>
      {lines.map((line) => (
        <div key={line.text} style={{ display: 'flex', gap: '0.4rem', color: TONE_COLOR[line.tone] ?? MUTED }}>
          <span style={{ minWidth: '1em', textAlign: 'center' }}>{line.tone === 'danger' ? '⚠' : '≡'}</span>
          <span>
            <span className="text-muted">Firewall log · </span>
            {line.text}
          </span>
        </div>
      ))}
    </div>
  );
}

/**
 * The comparison of the two directions above it: whether the replies pass the
 * same devices as the request. When they do not, the two ways are spelled out
 * before the server's sentence on where they part and what that means.
 */
function Asymmetry({ result }: { result: PathTraceResult }) {
  const asymmetric = result.asymmetric;
  if (!asymmetric) return null;
  const word = asymmetric.status === 'yes' ? 'yes' : asymmetric.status === 'no' ? 'no' : 'unknown';
  const request = traceWay(result.request);
  const replies = traceWay(result.reply);
  const ways = asymmetric.status === 'yes' && request && replies ? `The request passed ${request}; the replies pass ${replies}.` : '';
  return (
    <div style={{ color: asymmetric.status === 'yes' ? WARNING : MUTED, marginTop: '0.3rem' }}>
      <strong>Asymmetric routing</strong>: {word}.{ways ? ` ${ways}` : ''}
      {asymmetric.text ? ` ${asymmetric.text}` : ''}
    </div>
  );
}

/** The switch and port one end of the flow is plugged into, or why it is not known. */
function AccessPort({ title, end }: { title: string; end: PathEnd | undefined }) {
  if (!end?.access) return null;
  return (
    <div>
      <strong>{title}</strong>: {end.address} · {end.access.text}
    </div>
  );
}

/** The virtual machine one end of the flow is, and the host it runs on. */
function VirtualMachineEnd({ title, end }: { title: string; end: PathEnd | undefined }) {
  if (!end?.virtual_machine) return null;
  return (
    <div>
      <strong>{title}</strong>: {end.address} · {end.virtual_machine.text}
    </div>
  );
}

/** The most ports of a service offered as buttons. */
const MAX_PORT_OFFERS = 6;

/**
 * The known ports of the service a trace of any traffic goes to, each a button
 * that asks about that port alone. Nothing changes until one is selected.
 */
export function PortOffers({ ports, onTraffic }: { ports: string[]; onTraffic: (traffic: string) => void }) {
  if (!ports.length) return null;
  const more = ports.length - MAX_PORT_OFFERS;
  return (
    <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '0.4rem', margin: '0.3rem 0' }}>
      {ports.slice(0, MAX_PORT_OFFERS).map((port) => (
        <button
          key={port}
          type="button"
          className="btn btn-sm btn-secondary"
          title={`Put ${port}, a port the destination is known to take, in the Traffic box. It applies to every traced leg.`}
          onClick={() => onTraffic(port)}
        >
          Trace {port} only
        </button>
      ))}
      {more > 0 && <span className="text-muted">and {more} more known {more === 1 ? 'port' : 'ports'}</span>}
    </div>
  );
}

/** What the typed name resolved to and which collected resources own the address traced. */
function NameLookup({ lookup }: { lookup: PathLookup }) {
  const { owners } = lookup;
  return (
    <>
      {lookup.addresses.length > 0 && (
        <div>
          <strong>{lookup.name} resolves to</strong>: {lookup.addresses.join(', ')}
          {lookup.addresses.length > 1 ? ` (traced ${lookup.address})` : ''}
          {lookup.canonical_name ? `; canonical name ${lookup.canonical_name}` : ''}.
        </div>
      )}
      {owners.map((owner, index) => {
        const account = [owner.account, owner.account_id && `(${owner.account_id})`].filter(Boolean).join(' ');
        return (
          <div key={index}>
            <strong>
              {lookup.address} belongs to{owners.length > 1 ? ` (${index + 1} of ${owners.length})` : ''}
            </strong>
            : {owner.kind} {owner.name}
            {owner.network ? `, network ${owner.network}` : ''}
            {account ? `, ${owner.account_term} ${account}` : ''}.
          </div>
        );
      })}
      {lookup.note && <div className="text-muted">ⓘ {lookup.note}</div>}
      {lookup.dns?.records.map((r, index) => (
        <div key={index}>
          <strong>{r.name} is set by</strong>: {r.type} record {r.record} in Azure{' '}
          {r.private ? 'private' : 'public'} DNS zone {r.zone}, subscription{' '}
          {r.subscription ? `${r.subscription} (${r.subscription_id})` : r.subscription_id}
          {r.values.length ? `, ${r.alias ? 'alias of' : 'pointing at'} ${r.values.join(', ')}` : ''}.
        </div>
      ))}
      {lookup.dns?.warnings.map((warning) => <div key={warning}>⚠ {warning}</div>)}
      {lookup.dns?.notes.map((note) => <div key={note} className="text-muted">ⓘ {note}</div>)}
    </>
  );
}

/** A trace under its verdict: the ports, the hops each way, the asymmetry and the notes. */
export function TraceResult({ result, query }: { result: PathTraceResult; query: PathTraceQuery }) {
  const source = result.source?.address || query.source;
  const destination = result.destination?.address || result.destination_app?.address || traceDestination(query);
  const ports = portsText(result.ports);
  return (
    <>
      {result.lookup && <NameLookup lookup={result.lookup} />}
      {result.destination_app && (
        <div>
          <strong>Internet application</strong>: {destinationAppText(result.destination_app)}.
        </div>
      )}
      <VirtualMachineEnd title="Source" end={result.source} />
      <VirtualMachineEnd title="Destination" end={result.destination} />
      <AccessPort title="Source switch port" end={result.source} />
      <AccessPort title="Destination switch port" end={result.destination} />
      {ports && (
        <div>
          <strong>Ports end to end</strong>: {ports}.
        </div>
      )}
      <Direction
        title={`Request, ${source} → ${destination}${asUserText(result.source_user)}`}
        direction={result.request}
        overall={result.summary}
        overallPorts={ports}
      />
      <Direction
        title={`Replies, ${destination} → ${source}`}
        direction={result.reply}
        overall={result.summary}
        overallPorts={ports}
      />
      <Asymmetry result={result} />
      <TraceNotes notes={result.notes} />
    </>
  );
}

/** What a trace, or a sweep of them, says beside its result. */
export function TraceNotes({ notes = [] }: { notes?: readonly string[] }) {
  return notes.map((note) => <div key={note} className="text-muted">ⓘ {note}</div>);
}

/**
 * Why a leg with an end off the map draws no path, for a trace with no hops.
 * A typed name (`app`) is said to go out to the internet only once its trace
 * (`query`) answers that it is an internet application: before that, or for a
 * server's name, it may be on the map.
 */
export function OffMapLegNote({ app, query }: { app: boolean; query: PathTraceQuery | null }) {
  const trace = usePathTrace(app ? query : null);
  if (app && !trace.data?.destination_app) return null;
  return (
    <span className="text-muted">
      {app ? 'out to the internet; an application is not on the map.' : 'no path drawn; an end is in no collected subnet.'}
    </span>
  );
}

/**
 * The flow of one Path Mode leg traced hop by hop by the server: the verdict,
 * the same traffic the other way round as a new connection (Reverse), then at
 * every device the policies, ACLs, security groups, NAT rules and routes it
 * hits, for the request and the replies, and last whether routing is
 * asymmetric, which compares the two lists above it. A trace to an internet
 * application has no reverse (`backward` null) and names the application,
 * the address it was traced to and its categories.
 */
export function PathTrace({
  forward,
  backward,
  onHighlight,
  onTraffic,
}: {
  forward: PathTraceQuery;
  /** The same traffic the other way round; null when it cannot be (a trace to an internet application). */
  backward: PathTraceQuery | null;
  /** Called with the request hops of the direction shown, null when there are none. */
  onHighlight?: (highlight: TraceHighlight | null) => void;
  /** Fills the Traffic box with one port of the destination; left out while the box holds something. */
  onTraffic?: (traffic: string) => void;
}) {
  const [reversedPicked, setReversed] = useState(false);
  const reversed = reversedPicked && backward !== null;
  const forwardTrace = usePathTrace(forward);
  const backwardTrace = usePathTrace(backward);
  const shown = reversed ? backwardTrace : forwardTrace;
  const other = reversed ? forwardTrace : backwardTrace;
  const shownQuery = reversed && backward ? backward : forward;
  const otherQuery = reversed ? forward : backward;

  const data = shown.data;
  const highlight = useMemo(() => (data?.applies ? traceHighlight(data.request) : null), [data]);
  // The hops the request takes, in place of the path drawn over the links.
  const route = data?.applies ? traceRoute(data.request) : null;
  const onHighlightRef = useRef(onHighlight);
  useEffect(() => {
    onHighlightRef.current = onHighlight;
  });
  useEffect(() => {
    onHighlightRef.current?.(highlight);
  }, [highlight]);
  useEffect(() => () => onHighlightRef.current?.(null), []);

  const reverseButton = otherQuery && (
    <button
      type="button"
      className="btn btn-sm btn-secondary"
      aria-pressed={reversed}
      onClick={() => setReversed((r) => !r)}
      style={{ marginLeft: '0.4rem' }}
    >
      {reversed ? `Reverse: back to ${traceEnds(otherQuery)}` : `Reverse: trace ${traceEnds(otherQuery)} as a new connection`}
    </button>
  );

  let head;
  if (shown.isPending) {
    head = <span className="text-muted">Tracing {traceEnds(shownQuery)}…</span>;
  } else if (shown.error) {
    head = <span style={{ color: 'var(--danger)' }}>Trace of {traceEnds(shownQuery)} failed: {(shown.error as Error).message}</span>;
  } else if (!data?.applies) {
    head = <span className="text-muted">ⓘ No trace: {data?.summary ?? 'the server returned nothing.'}</span>;
  } else {
    const verdict = verdictLabel(data.verdict);
    head = (
      <span>
        <strong style={{ color: verdict.color }}>{verdict.label}</strong>
        {data.traffic ? <span className="text-muted"> ({data.traffic})</span> : null}
        {data.as_of ? <span className="text-muted"> as of {formatBackendDateTime(data.as_of)}</span> : null}: {data.summary}
      </span>
    );
  }

  return (
    <div style={{ margin: '0.2rem 0 0.35rem 0' }}>
      {route && <div>{route}</div>}
      <div>
        {head}
        {reverseButton}
      </div>
      {otherQuery && (
        <div className="text-muted">
          {reversed ? `Original direction (${traceEnds(otherQuery)})` : `Reverse direction (${traceEnds(otherQuery)}, new connection)`}:{' '}
          {verdictWord(other)}
        </div>
      )}
      {onTraffic && data?.applies && <PortOffers ports={data.destination?.service_ports ?? []} onTraffic={onTraffic} />}
      {data?.applies ? <TraceResult result={data} query={shownQuery} /> : data?.lookup && <NameLookup lookup={data.lookup} />}
    </div>
  );
}
