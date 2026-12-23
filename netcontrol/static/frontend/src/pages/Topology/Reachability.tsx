import { Fragment, useMemo, useState } from 'react';

import { ApiError } from '@/api/client';
import {
  reachabilityFileUrl,
  useMerakiSubnets,
  useReachability,
  useTopologySources,
  type MerakiSubnet,
  type NetworkRow,
  type PathEnd,
  type PathVerdict,
  type ReachabilityQuery,
  type ReachabilityReport,
} from '@/api/meraki';
import { useRecordToolHistory } from '@/api/toolHistory';
import { EmptyState } from '@/components/EmptyState';
import { FieldError } from '@/components/FieldError';
import { PageHelp } from '@/components/PageHelp';
import { formatBackendDateTime } from '@/lib/datetime';
import { ShowMoreButton } from '@/components/ShowMoreButton';
import { asUserText } from '@/lib/sourceUser';
import { useShowMore } from '@/lib/useShowMore';

import {
  DETAIL_CELL_STYLE,
  FIELD_STYLE,
  HEAD_STYLE,
  NOTE_STYLE,
  providerLabel,
  SCROLL_X_STYLE,
  TEXT_CELL_STYLE,
} from './helpers';
import { PathTrace } from './PathTracePanel';
import { reachabilityHistoryLabel, restoreReachabilityForm, type ReachabilityHistoryData } from './history';
import { HistoryMenu } from './HistoryMenu';
import { HostSuggestions } from './HostSuggestions';
import { hostAddress, sourceNames, subnetChoiceLabel, subnetKey, subnetOptionLabel, suggestHosts, type HostSuggestion } from './paths';
import { portsText, reverseTraceQuery, verdictLabel } from './pathTrace';
import { FilterFields } from './SweepFilterFields';
import {
  buildListQuery,
  buildReachabilityQuery,
  cloudsToMerakiForm,
  emptyForm,
  endOwners,
  listedEndPatch,
  endPatch,
  isListQuery,
  isTraceRow,
  isTypedSource,
  LIST_TYPED_SOURCE_ERROR,
  pairRollup,
  rowNotes,
  rowsWithVerdict,
  rowTraceQuery,
  siteRollup,
  sweepProviders,
  sweepSources,
  sweepUserError,
  VERDICT_ORDER,
  namedEndError,
  pickedOwnerPatch,
  vlanTextError,
  withSingleOwners,
  type PairRollup,
  type ReachabilityForm,
  type SiteRollup,
  type SweepEnd,
  type SweepFilters,
} from './sweep';


const SUBNETS_LIST_ID = 'reachability-subnets';
const USER_ERROR_ID = 'reachability-user-error';
const NO_OWNERS: Record<SweepEnd, string> = { source: '', destination: '' };

function rowKey(row: NetworkRow): string {
  // A typed source's row has no org_ref; a listed row has no destination.
  const traced = isTraceRow(row) ? row : null;
  return [row.org_ref ?? '', row.node_id, row.cidr, traced?.dst_cidr ?? '', traced?.dst_node_id ?? ''].join('|');
}

/** The label and site of a placed end, for "(where)" after its address. */
function endWhere(end: Partial<PathEnd>): string {
  return [end.label, end.site].filter(Boolean).join(' · ');
}


/**
 * The Reachability view of the Topology page: one destination and traffic,
 * traced by the server from every source network the filters keep, or, with
 * no destination, every kept source traced to every destination network the
 * destination filters keep. The results come as verdict chips, a table (or a
 * per-site rollup) and a spreadsheet or CSV download; a row opens its full
 * hop-by-hop trace in place.
 */
export function Reachability() {
  const [form, setForm] = useState<ReachabilityForm>(emptyForm);
  const [query, setQuery] = useState<ReachabilityQuery | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  // The owner picked for each typed end (a subnet key), when several subnets hold it.
  const [picked, setPicked] = useState<Record<SweepEnd, string>>(NO_OWNERS);
  const [verdict, setVerdict] = useState<PathVerdict | null>(null);
  const [bySite, setBySite] = useState(false);
  const [open, setOpen] = useState<string | null>(null);

  const subnetsQuery = useMerakiSubnets(true);
  const sourcesQuery = useTopologySources();
  const sweep = useReachability(query);
  const { mutate: recordHistory } = useRecordToolHistory<ReachabilityHistoryData>('reachability');

  const subnets = useMemo(() => subnetsQuery.data?.subnets ?? [], [subnetsQuery.data]);
  const sources = useMemo(() => sweepSources(sourcesQuery.data?.sources ?? [], subnets), [sourcesQuery.data, subnets]);
  const providers = useMemo(() => sweepProviders(subnets), [subnets]);
  const ownerSources = useMemo(() => sourceNames(sourcesQuery.data?.sources ?? []), [sourcesQuery.data]);
  const owners = useMemo<Record<SweepEnd, MerakiSubnet[]>>(
    () => ({ source: endOwners(form.source, subnets), destination: endOwners(form.destination, subnets) }),
    [form.source, form.destination, subnets],
  );
  const matrixForm = !form.destination.trim();
  const typedSource = isTypedSource(form);

  function update(patch: Partial<ReachabilityForm>) {
    setForm((f) => ({ ...f, ...patch }));
  }

  function updateTo(patch: Partial<SweepFilters>) {
    setForm((f) => ({ ...f, to: { ...f.to, ...patch } }));
  }

  function resetTo(next: ReachabilityForm) {
    setForm(next);
    setPicked(NO_OWNERS);
    setFormError(null);
  }

  function setEnd(side: SweepEnd, value: string) {
    // A picked suggestion stands for its whole subnet, at its owner; look-alikes are chosen among in "is at".
    const end = listedEndPatch(side, value, subnets);
    update(end.patch);
    setPicked((p) => ({ ...p, [side]: end.picked }));
  }

  // A host picked from those offered for the name being typed: its address, at its owner.
  function pickHost(side: SweepEnd, host: MerakiSubnet) {
    update(endPatch(side, hostAddress(host), host));
    setPicked((p) => ({ ...p, [side]: subnetKey(host) }));
  }

  function pickOwner(side: SweepEnd, key: string) {
    setPicked((p) => ({ ...p, [side]: key }));
    update(pickedOwnerPatch(side, form[side], owners[side].find((s) => subnetKey(s) === key)));
  }

  function run(current: ReachabilityForm = form, owned: Record<SweepEnd, string> = picked) {
    // A User name that cannot be sent is named under its box: nothing runs until it is fixed.
    if (sweepUserError(current)) return;
    // A typed address one subnet holds is placed at that subnet's owner, as in Path Mode.
    const placed = withSingleOwners(current, subnets);
    const error = namedEndError(placed, subnets);
    const built = error ? { error } : buildReachabilityQuery(placed);
    submit(built);
    // The form as typed is kept, so it opens again as the user left it.
    if (!('error' in built)) recordHistory({ data: { form: current, picked: owned } });
  }

  // A sweep from the history: its form as it was, run again.
  function openHistory(data: ReachabilityHistoryData) {
    const restored = restoreReachabilityForm(data);
    const owned = { ...NO_OWNERS, ...(data.picked ?? {}) };
    setForm(restored);
    setPicked(owned);
    run(restored, owned);
  }

  function listNetworks() {
    submit(buildListQuery(form));
  }

  function submit(built: { query: ReachabilityQuery } | { error: string }) {
    if ('error' in built) {
      setFormError(built.error);
      return;
    }
    setFormError(null);
    setVerdict(null);
    setOpen(null);
    setQuery(built.query);
  }

  const report = sweep.data;
  const matrix = report?.mode === 'matrix';
  const traced = useMemo(
    () => (report && report.mode !== 'list' ? rowsWithVerdict(report.rows, verdict) : []),
    [report, verdict],
  );
  // A list has no verdicts: every listed network is shown.
  const shown = useMemo<NetworkRow[]>(() => (report?.mode === 'list' ? report.rows : traced), [report, traced]);
  const rollup = useMemo(() => (matrix ? [] : siteRollup(shown)), [matrix, shown]);
  const pairs = useMemo(() => (matrix ? pairRollup(traced) : []), [matrix, traced]);
  // A block that is ignored (the source block with a typed source, the
  // destination block with a typed destination) does not have its VLAN text checked.
  const vlanError =
    (typedSource ? null : vlanTextError(form.vlans)) ?? (matrixForm ? vlanTextError(form.to.vlans) : null);
  const userError = sweepUserError(form);

  return (
    <div>
      <PageHelp
        guide="Path-Trace#reachability-sweep"
        pageKey="topology.reachability"
        title="Reachability sweep"
        text="Check which networks can reach a destination with the same traffic, for example which user VLANs cannot reach a file server on tcp/445. Every source network the filters keep is traced hop by hop, as in Path Mode. Leave Destination empty to trace every source network to every destination network. Enter a User name to trace every flow as that user. Click a verdict to filter the results; open a row for its full trace."
      />

      <div className="stack stack-sm">
        <div className="card card-sm">
          <div className="toolbar" style={{ alignItems: 'flex-end', marginBottom: 0 }}>
            <datalist id={SUBNETS_LIST_ID}>
              {subnets.map((s) => (
                <option key={subnetKey(s)} value={subnetOptionLabel(s)} />
              ))}
            </datalist>
            {(['source', 'destination'] as const).map((side) => (
              <EndField
                key={side}
                label={side === 'source' ? 'Source' : 'Destination'}
                placeholder={
                  side === 'source'
                    ? 'IP address, network, subnet or part of a DNS name; empty: use the filters'
                    : 'IP address, network, subnet or part of a DNS name; empty: many'
                }
                title={
                  side === 'source'
                    ? 'A typed source replaces the Source networks filters and is traced alone'
                    : 'Empty: every source network is traced to every network the Destination networks filters keep'
                }
                value={form[side]}
                onChange={(value) => setEnd(side, value)}
                onEnter={() => run()}
                owners={owners[side]}
                sourceNames={ownerSources}
                picked={picked[side]}
                onPick={(key) => pickOwner(side, key)}
                suggestions={suggestHosts(form[side], subnets)}
                onSuggestion={(host) => pickHost(side, host)}
              />
            ))}
            <label style={FIELD_STYLE}>
              <span className="form-label">Traffic</span>
              <input
                className="form-input form-input-sm"
                placeholder="tcp/445, udp 53, icmp; empty: any"
                value={form.traffic}
                onChange={(e) => update({ traffic: e.target.value })}
                onKeyDown={(e) => { if (e.key === 'Enter') run(); }}
                title="Empty: any traffic, and each row lists the ports allowed end to end"
              />
            </label>
            <label style={FIELD_STYLE}>
              <span className="form-label">User name</span>
              <input
                className="form-input form-input-sm"
                placeholder="Name or email; empty: none"
                value={form.sourceUser ?? ''}
                // Cleared, the field is dropped, so a sweep with no user is kept in the history as before.
                onChange={(e) => update({ sourceUser: e.target.value || undefined })}
                onKeyDown={(e) => { if (e.key === 'Enter') run(); }}
                title="The user every traced flow is from, a name or an email (a Cato user, or a Panorama User-ID name such as example\alice): rules that name users or user groups are decided for that user. The replies, and Reverse in a row's trace, are traced with no user. Empty decides them by address only."
                autoComplete="off"
                spellCheck={false}
                aria-invalid={userError !== null}
                aria-describedby={userError ? USER_ERROR_ID : undefined}
              />
            </label>
            <button type="button" className="btn btn-sm btn-primary" onClick={() => run()} disabled={sweep.isFetching}>
              {sweep.isFetching ? 'Running…' : 'Run'}
            </button>
            <HistoryMenu<ReachabilityHistoryData>
              kind="reachability"
              noun={{ one: 'sweep', many: 'sweeps' }}
              label={reachabilityHistoryLabel}
              onOpen={openHistory}
            />
            <button
              type="button"
              className="btn btn-sm btn-secondary"
              onClick={listNetworks}
              disabled={sweep.isFetching || typedSource}
              title={
                typedSource
                  ? LIST_TYPED_SOURCE_ERROR
                  : 'List the networks the Source networks filters keep, without tracing them'
              }
            >
              List networks
            </button>
            <button type="button" className="btn btn-sm btn-secondary" onClick={() => resetTo(emptyForm())}>
              Reset
            </button>
            <button
              type="button"
              className="btn btn-sm btn-secondary"
              onClick={() => resetTo(cloudsToMerakiForm())}
              title="Every AWS, Azure and GCP subnet and Cato site range to every Meraki network, any traffic (lists the ports allowed). Press Run to start."
            >
              Clouds &amp; Cato → Meraki
            </button>
          </div>
          <FieldError id={USER_ERROR_ID}>{userError}</FieldError>

          <FilterFields
            title="Source networks"
            idPrefix="reachability-from"
            filters={form}
            onChange={update}
            sources={sources}
            providers={providers}
            disabled={typedSource}
            note={typedSource ? 'Used when Source is empty.' : 'Every network these filters keep is traced.'}
            collapsible
          />
          <FilterFields
            title="Destination networks"
            idPrefix="reachability-to"
            filters={form.to}
            onChange={updateTo}
            sources={sources}
            providers={providers}
            disabled={!matrixForm}
            note={
              matrixForm
                ? 'Every source network is traced to every network these filters keep.'
                : 'Used when Destination is empty.'
            }
            collapsible
          />

          <div className="text-muted" style={{ ...NOTE_STYLE, marginTop: '0.5rem' }}>
            Lists are comma-separated and any term matches; a term in /slashes/ is a regular expression. Names and sites
            match without regard to case. The destination's own network is never swept.
          </div>
          {(formError || vlanError) && (
            <div style={{ color: 'var(--danger)', marginTop: '0.5rem' }}>{formError ?? vlanError}</div>
          )}
        </div>

        {query && sweep.isPending && (
          <div className="text-muted">
            {isListQuery(query)
              ? 'Listing the networks…'
              : 'Tracing every network… a few hundred traces take seconds, a few thousand about a minute; a matrix runs at most 20,000.'}
          </div>
        )}
        {query && sweep.error && <SweepError error={sweep.error} />}
        {report && query && (
          <Results
            report={report}
            query={query}
            rows={shown}
            rollup={rollup}
            pairs={pairs}
            verdict={verdict}
            onVerdict={(v) => { setVerdict((current) => (current === v ? null : v)); setOpen(null); }}
            bySite={bySite}
            onBySite={setBySite}
            open={open}
            onOpen={(key) => setOpen((current) => (current === key ? null : key))}
          />
        )}
      </div>
    </div>
  );
}

interface EndFieldProps {
  label: string;
  placeholder: string;
  title: string;
  value: string;
  onChange: (value: string) => void;
  onEnter: () => void;
  /** The subnets that hold the typed text; a picker is shown when there are several. */
  owners: MerakiSubnet[];
  /** Name of each snapshot source by org_ref, shown with every owner. */
  sourceNames: ReadonlyMap<number, string>;
  /** Key of the owner picked among several. */
  picked: string;
  onPick: (key: string) => void;
  /** The hosts offered for the name being typed. */
  suggestions: HostSuggestion[];
  onSuggestion: (host: MerakiSubnet) => void;
}

/** One typed end of a sweep (Source or Destination), with the subnet suggestions and its "is at" owner picker. */
function EndField({
  label,
  placeholder,
  title,
  value,
  onChange,
  onEnter,
  owners,
  sourceNames: names,
  picked,
  onPick,
  suggestions,
  onSuggestion,
}: EndFieldProps) {
  // The offered hosts show only while the field is being typed in.
  const [focused, setFocused] = useState(false);
  const offered = focused ? suggestions : [];
  return (
    <>
      <label style={{ ...FIELD_STYLE, minWidth: 280, position: 'relative' }}>
        <span className="form-label">{label}</span>
        <input
          className="form-input form-input-sm"
          // The hosts found for a typed name take the place of the subnet list.
          list={offered.length ? undefined : SUBNETS_LIST_ID}
          onFocus={() => setFocused(true)}
          onBlur={() => setFocused(false)}
          placeholder={placeholder}
          title={title}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter') onEnter(); }}
        />
        <HostSuggestions suggestions={offered} onPick={onSuggestion} />
      </label>
      {owners.length > 1 && (
        <label style={FIELD_STYLE}>
          <span className="form-label">{label} is at</span>
          <select className="form-select form-select-sm" value={picked} onChange={(e) => onPick(e.target.value)}>
            <option value="">Pick the subnet you mean</option>
            {owners.map((s) => (
              <option key={subnetKey(s)} value={subnetKey(s)}>{subnetChoiceLabel(s, names)}</option>
            ))}
          </select>
        </label>
      )}
    </>
  );
}

function SweepError({ error }: { error: Error }) {
  const body =
    error instanceof ApiError
      ? (error.body as { count?: number; limit?: number; error?: { message?: string } } | null)
      : null;
  const tooMany = body && typeof body === 'object' && typeof body.count === 'number';
  const serverMessage = body && typeof body === 'object' ? body.error?.message : undefined;
  return (
    <div className="card card-sm" style={{ borderLeft: '3px solid var(--danger)' }}>
      {tooMany && serverMessage ? (
        <>{serverMessage}</>
      ) : tooMany ? (
        <>
          <strong>{body.count} traces match</strong>; at most {body.limit} are traced at once. Narrow the filters
          (kinds, VLANs, names, sources or Within) and run again.
        </>
      ) : (
        <>Sweep failed: {error.message.replace(/^\d{3} /, '')}</>
      )}
    </div>
  );
}

interface ResultsProps {
  report: ReachabilityReport;
  query: ReachabilityQuery;
  rows: NetworkRow[];
  rollup: SiteRollup[];
  pairs: PairRollup[];
  verdict: PathVerdict | null;
  onVerdict: (verdict: PathVerdict) => void;
  bySite: boolean;
  onBySite: (value: boolean) => void;
  open: string | null;
  onOpen: (key: string) => void;
}

/** An end's address, then its label and site in parentheses when known. */
function EndText({ end }: { end: Partial<PathEnd> & { address: string } }) {
  const where = endWhere(end);
  return (
    <>
      <strong>{end.address}</strong>
      {where ? <span className="text-muted"> ({where})</span> : null}
    </>
  );
}

function ResultsHeading({ report }: { report: ReachabilityReport }) {
  if (report.mode === 'list') {
    return (
      <>
        <strong>{report.rows.length}</strong> network{report.rows.length === 1 ? '' : 's'}{' '}
        {report.rows.length === 1 ? 'matches' : 'match'} the filters
      </>
    );
  }
  const { source, destination } = report;
  const from = source ? <>from <EndText end={source} /></> : null;
  if (report.mode === 'matrix' || !destination) {
    return (
      <>
        <strong>{report.candidates}</strong> trace{report.candidates === 1 ? '' : 's'}:{' '}
        {from ?? (
          <>
            <strong>{report.source_count}</strong> source network{report.source_count === 1 ? '' : 's'}
          </>
        )}{' '}
        → <strong>{report.destination_count}</strong> destination network
        {report.destination_count === 1 ? '' : 's'} with <strong>{report.traffic}</strong>
        {asUserText(report.source_user)}
      </>
    );
  }
  return (
    <>
      {from ? (
        <>
          <strong>{report.candidates}</strong> trace{report.candidates === 1 ? '' : 's'} {from}
        </>
      ) : (
        <>
          <strong>{report.candidates}</strong> network{report.candidates === 1 ? '' : 's'} traced
        </>
      )}{' '}
      to <EndText end={destination} /> with <strong>{report.traffic}</strong>
      {asUserText(report.source_user)}
    </>
  );
}

function Results({
  report,
  query,
  rows,
  rollup,
  pairs,
  verdict,
  onVerdict,
  bySite,
  onBySite,
  open,
  onOpen,
}: ResultsProps) {
  const matrix = report.mode === 'matrix';
  const listed = report.mode === 'list';
  return (
    <div className="card card-sm">
      <div style={{ marginBottom: '0.5rem' }}>
        <ResultsHeading report={report} />
        <span className="text-muted"> · {formatBackendDateTime(report.generated_at)}</span>
      </div>

      <div className="toolbar">
        {!listed && VERDICT_ORDER.map((v) => {
          const label = verdictLabel(v);
          const active = verdict === v;
          return (
            <button
              key={v}
              type="button"
              className={`btn btn-sm btn-secondary${active ? ' active' : ''}`}
              aria-pressed={active}
              title={active ? 'Show every verdict' : `Show only ${label.label}`}
              onClick={() => onVerdict(v)}
              style={{ borderColor: label.color, opacity: verdict && !active ? 0.55 : undefined }}
            >
              {/* The active chip is filled (.btn.active), so its label takes the button's text colour. */}
              <span style={{ color: active ? undefined : label.color, fontWeight: 600 }}>{label.label}</span> {report.counts[v] ?? 0}
            </button>
          );
        })}
        <label style={{ display: 'flex', gap: '0.3rem', alignItems: 'center', marginLeft: listed ? 0 : '0.5rem' }}>
          <input type="checkbox" checked={bySite} onChange={(e) => onBySite(e.target.checked)} />
          {matrix ? 'Group by site pair' : 'Group by site'}
        </label>
        <span className="toolbar-spacer" />
        <a
          className="btn btn-sm btn-secondary"
          href={reachabilityFileUrl(query)}
          download
          title={
            listed
              ? 'Every listed network as a spreadsheet'
              : 'Every network of this sweep as a spreadsheet, whatever verdict is shown: a summary of the counts, a tab of all rows and one per verdict'
          }
        >
          Download Excel
        </a>
        {!listed && (
          <a
            className="btn btn-sm btn-secondary"
            href={reachabilityFileUrl(query, 'xlsx', verdict)}
            download
            aria-disabled={!rows.length}
            style={rows.length ? undefined : { pointerEvents: 'none', opacity: 0.6 }}
            title="Only the rows shown below, as a spreadsheet, with the summary of the whole sweep"
          >
            Download shown rows
          </a>
        )}
        <a
          className="btn btn-sm btn-secondary"
          href={reachabilityFileUrl(query, 'csv')}
          download
          title={
            listed
              ? 'Every listed network as CSV'
              : 'Every network of this sweep as CSV, with the counts by verdict after the rows'
          }
        >
          CSV
        </a>
      </div>

      {!report.rows.length ? (
        <div className="text-muted">
          {matrix
            ? 'No source and destination networks match the filters.'
            : listed
              ? 'No network matches the filters.'
              : 'No source network matches the filters.'}
        </div>
      ) : bySite && matrix ? (
        <PairTable pairs={pairs} />
      ) : bySite ? (
        <SiteTable rollup={rollup} withVerdicts={!listed} />
      ) : (
        <RowTable report={report} query={query} rows={rows} open={open} onOpen={onOpen} />
      )}
    </div>
  );
}

function CountCells({ counts }: { counts: Record<PathVerdict, number> }) {
  return (
    <>
      {VERDICT_ORDER.map((v) => (
        <td key={v} style={{ ...DETAIL_CELL_STYLE, color: counts[v] ? verdictLabel(v).color : undefined }}>
          {counts[v]}
        </td>
      ))}
    </>
  );
}

function CountHeads() {
  return (
    <>
      {VERDICT_ORDER.map((v) => (
        <th key={v} style={HEAD_STYLE}>{verdictLabel(v).label}</th>
      ))}
    </>
  );
}

/** The rollup per site; the verdict columns only for traced rows (not for a list). */
function SiteTable({ rollup, withVerdicts }: { rollup: SiteRollup[]; withVerdicts: boolean }) {
  return (
    <div style={SCROLL_X_STYLE}>
      <table className="data-table">
        <thead>
          <tr>
            <th style={HEAD_STYLE}>Site</th>
            <th style={HEAD_STYLE}>Networks checked</th>
            {withVerdicts && <CountHeads />}
          </tr>
        </thead>
        <tbody>
          {rollup.map((site) => (
            <tr key={site.site}>
              <td style={DETAIL_CELL_STYLE}>{site.site}</td>
              <td style={DETAIL_CELL_STYLE}>{site.checked}</td>
              {withVerdicts && <CountCells counts={site.counts} />}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function PairTable({ pairs }: { pairs: PairRollup[] }) {
  return (
    <div style={SCROLL_X_STYLE}>
      <table className="data-table">
        <thead>
          <tr>
            <th style={HEAD_STYLE}>Source site</th>
            <th style={HEAD_STYLE}>Destination site</th>
            <th style={HEAD_STYLE}>Networks checked</th>
            <CountHeads />
          </tr>
        </thead>
        <tbody>
          {pairs.map((pair) => (
            <tr key={JSON.stringify([pair.source, pair.destination])}>
              <td style={TEXT_CELL_STYLE}>{pair.source}</td>
              <td style={TEXT_CELL_STYLE}>{pair.destination}</td>
              <td style={DETAIL_CELL_STYLE}>{pair.checked}</td>
              <CountCells counts={pair.counts} />
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function RowTable({
  report,
  query,
  rows,
  open,
  onOpen,
}: {
  report: ReachabilityReport;
  query: ReachabilityQuery;
  rows: NetworkRow[];
  open: string | null;
  onOpen: (key: string) => void;
}) {
  const matrix = report.mode === 'matrix';
  const listed = report.mode === 'list';
  const columns = matrix ? 13 : 11;
  // A matrix sweep returns up to 20,000 rows: render a page of them at a time.
  const { visible, hiddenCount, showMore } = useShowMore(rows);
  return (
    <div style={SCROLL_X_STYLE}>
      <table className="data-table">
        <thead>
          <tr>
            <th style={HEAD_STYLE}>Site</th>
            <th style={HEAD_STYLE}>Network</th>
            <th style={HEAD_STYLE}>VLAN</th>
            <th style={HEAD_STYLE}>CIDR</th>
            {listed ? (
              <>
                <th style={HEAD_STYLE}>Provider</th>
                <th style={HEAD_STYLE}>Kind</th>
                <th style={HEAD_STYLE}>In VPN</th>
              </>
            ) : (
              <>
                {matrix && <th style={HEAD_STYLE}>Destination site</th>}
                {matrix && <th style={HEAD_STYLE}>Destination</th>}
                <th style={HEAD_STYLE}>Verdict</th>
                <th style={HEAD_STYLE}>Decided at</th>
                <th style={HEAD_STYLE}>Decided by</th>
                <th style={HEAD_STYLE}>Ports</th>
                <th style={HEAD_STYLE}>Summary</th>
                <th style={HEAD_STYLE}>Notes</th>
                <th style={HEAD_STYLE} aria-label="Trace" />
              </>
            )}
          </tr>
        </thead>
        <tbody>
          {visible.map((row) => {
            const key = rowKey(row);
            const networkCells = (
              <>
                <td style={TEXT_CELL_STYLE}>
                  {/* A typed source has no site or source of its own: the node its trace starts at. */}
                  {row.site_name || <span className="text-muted">{row.org_name || row.node_label || '-'}</span>}
                </td>
                <td style={TEXT_CELL_STYLE} title={[row.kind, row.node_label || row.node_id].filter(Boolean).join(' · ')}>
                  {row.name}
                </td>
                <td style={DETAIL_CELL_STYLE}>{row.vlan ?? ''}</td>
                <td style={{ ...DETAIL_CELL_STYLE, whiteSpace: 'nowrap' }}>{row.cidr}</td>
              </>
            );
            if (listed || !isTraceRow(row)) {
              return (
                <tr key={key}>
                  {networkCells}
                  <td style={DETAIL_CELL_STYLE}>{row.provider ? providerLabel(row.provider) : ''}</td>
                  <td style={DETAIL_CELL_STYLE}>{row.kind}</td>
                  <td style={DETAIL_CELL_STYLE}>{row.in_vpn === null ? '' : row.in_vpn ? 'Yes' : 'No'}</td>
                </tr>
              );
            }
            const label = verdictLabel(row.verdict);
            const trace = open === key ? rowTraceQuery(row, report, query) : null;
            return (
              <Fragment key={key}>
                <tr>
                  {networkCells}
                  {matrix && (
                    <td style={TEXT_CELL_STYLE}>
                      {row.dst_site_name || <span className="text-muted">{row.dst_org_name || '-'}</span>}
                    </td>
                  )}
                  {matrix && (
                    <td style={TEXT_CELL_STYLE} title={`${row.dst_kind} · ${row.dst_node_label || row.dst_node_id}`}>
                      {row.dst_name}
                      {row.dst_name ? ' ' : ''}
                      <span className="text-muted" style={{ whiteSpace: 'nowrap' }}>{row.dst_cidr}</span>
                    </td>
                  )}
                  <td style={{ ...DETAIL_CELL_STYLE, color: label.color, fontWeight: 600, whiteSpace: 'nowrap' }}>
                    {label.label}
                  </td>
                  <td style={TEXT_CELL_STYLE}>{row.decided_at}</td>
                  <td style={TEXT_CELL_STYLE}>{row.decided_by}</td>
                  <td style={{ ...TEXT_CELL_STYLE, maxWidth: 320 }} className="text-muted">{portsText(row.ports) ?? ''}</td>
                  <td style={{ ...TEXT_CELL_STYLE, maxWidth: 420 }} className="text-muted">{row.summary}</td>
                  <td style={{ ...TEXT_CELL_STYLE, maxWidth: 420 }} className="text-muted">
                    {rowNotes(row).map((note) => (
                      <div key={note}>{note}</div>
                    ))}
                  </td>
                  <td style={DETAIL_CELL_STYLE}>
                    <button
                      type="button"
                      className="btn btn-sm btn-secondary"
                      aria-expanded={open === key}
                      onClick={() => onOpen(key)}
                      title="The full hop-by-hop trace of this network, as in Path Mode"
                    >
                      {open === key ? 'Hide' : 'Trace'}
                    </button>
                  </td>
                </tr>
                {trace && (
                  <tr>
                    <td colSpan={columns} style={{ ...TEXT_CELL_STYLE, paddingLeft: '1rem' }}>
                      <PathTrace forward={trace} backward={reverseTraceQuery(trace)} />
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
      {!rows.length && <EmptyState compact message="No network has this verdict." />}
      {hiddenCount > 0 && (
        <div className="toolbar" style={{ marginTop: '0.5rem', marginBottom: 0 }}>
          <span className="text-muted">
            Showing {visible.length.toLocaleString()} of {rows.length.toLocaleString()} rows; the downloads have all of them.
          </span>
          <ShowMoreButton hiddenCount={hiddenCount} onClick={showMore} />
        </div>
      )}
    </div>
  );
}
