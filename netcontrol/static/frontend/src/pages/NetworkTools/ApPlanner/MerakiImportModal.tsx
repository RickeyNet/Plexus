import { type ReactNode, useId, useState } from 'react';
import { Link } from 'react-router';

import {
  type MerakiImportInput,
  type MerakiImportJob,
  type MerakiImportResult,
  useMerakiFloorNetworks,
  useMerakiImportJob,
  useStartMerakiImport,
} from '@/api/apPlanner';
import { type GeoFloor, useGeoSite, useGeoSites } from '@/api/floorPlan';
import { useAddSource } from '@/components/AddSourceProvider-context';
import { Callout } from '@/components/Callout';
import { DefinitionList } from '@/components/DefinitionList';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { ModalActions } from '@/components/ModalActions';
import { ModalForm } from '@/components/ModalForm';
import { ProgressBar } from '@/components/ProgressBar';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { countLabel } from '@/lib/formatCount';
import { SOURCES_LINK } from '@/pages/Dashboard/sourceHealth';

import { newApsNote } from './pending';
import { preferredNetwork } from './syncSource';

const UNASSIGNED_SHOWN = 20;

interface Props {
  /**
   * The site to import into; null or absent: the site of an earlier import of
   * the network, else the one named like it (created when there is none).
   */
  siteId?: number | null;
  /** Preselects this network (Sync of a floor whose network was unlinked); it wins over the name. */
  preferNetwork?: GeoFloor['vendor_source'];
  /** Preselects the network with this name (Sync of a site with no link). */
  preferNetworkName?: string;
  /** An import already started (Sync): the dialog shows its progress. */
  jobId?: string;
  onClose: () => void;
  /** Called when the user closes the dialog after the import ended with a result. */
  onImported: (result: MerakiImportResult) => void;
}

/**
 * Imports a Meraki network's floor plans and APs: choose the source and the
 * network, the site (or create one from the network's name), a floor for APs
 * without a Meraki floor plan, and whether to read each AP's radios. Then
 * follows the import job and shows what it did.
 */
export function MerakiImportModal({
  siteId: initialSiteId = null,
  preferNetwork,
  preferNetworkName,
  jobId: initialJobId,
  onClose,
  onImported,
}: Props) {
  const [jobId, setJobId] = useState<string | null>(initialJobId ?? null);
  const job = useMerakiImportJob(jobId);
  const result = job.data && job.data.status !== 'running' ? (job.data.result ?? null) : null;

  const finish = () => {
    if (result) onImported(result);
    onClose();
  };

  if (jobId === null) {
    return (
      <ImportForm
        initialSiteId={initialSiteId}
        preferNetwork={preferNetwork}
        preferNetworkName={preferNetworkName}
        onClose={onClose}
        onStarted={setJobId}
      />
    );
  }

  const settled = job.data && job.data.status !== 'running';
  return (
    <Modal
      isOpen
      onClose={finish}
      title="Import from Meraki"
      size="medium"
      footer={
        settled || (job.isError && !job.data) ? (
          <button type="button" className="btn btn-primary" onClick={finish}>
            Done
          </button>
        ) : (
          <button type="button" className="btn btn-secondary" onClick={finish}>
            Close
          </button>
        )
      }
    >
      <JobStatus job={job.data} lost={job.isError && !job.data} />
    </Modal>
  );
}

function ImportForm({
  initialSiteId,
  preferNetwork,
  preferNetworkName,
  onClose,
  onStarted,
}: {
  initialSiteId: number | null;
  preferNetwork?: GeoFloor['vendor_source'];
  preferNetworkName?: string;
  onClose: () => void;
  onStarted: (jobId: string) => void;
}) {
  const id = useId();
  const sourcesQ = useMerakiFloorNetworks(true);
  const sitesQ = useGeoSites();
  const addSource = useAddSource();
  const start = useStartMerakiImport();
  const [chosenOrg, setChosenOrg] = useState<number | null>(null);
  const [chosenNetwork, setChosenNetwork] = useState<string | null>(null);
  const [siteId, setSiteId] = useState<number | null>(initialSiteId);
  const [fallbackFloorId, setFallbackFloorId] = useState<number | null>(null);
  const [readRadios, setReadRadios] = useState(true);
  const [autoSync, setAutoSync] = useState(true);
  const [failure, setFailure] = useState<string | null>(null);
  const siteQ = useGeoSite(siteId);

  const sources = sourcesQ.data ?? [];
  const preferred = preferredNetwork(sources, preferNetwork, preferNetworkName);
  // Defaults are derived while rendering (the preferred network, else the first).
  const orgRef = chosenOrg ?? preferred?.org_ref ?? sources[0]?.org_ref ?? null;
  const source = sources.find((s) => s.org_ref === orgRef) ?? null;
  const networks = source?.networks ?? [];
  const networkId =
    (chosenNetwork && networks.some((n) => n.id === chosenNetwork) ? chosenNetwork : null) ??
    (preferred && preferred.org_ref === orgRef ? preferred.network_id : null) ??
    networks[0]?.id ??
    null;
  const floors = siteId !== null ? (siteQ.data?.floors ?? []) : [];
  const fallback = fallbackFloorId !== null && floors.some((f) => f.id === fallbackFloorId) ? fallbackFloorId : null;
  const disabled = orgRef === null || networkId === null || start.isPending;

  const submit = async () => {
    if (orgRef === null || networkId === null) return;
    setFailure(null);
    const body: MerakiImportInput = {
      org_ref: orgRef,
      network_id: networkId,
      site_id: siteId,
      fallback_floor_id: fallback,
      read_radios: readRadios,
      auto_sync: autoSync,
    };
    try {
      const { job_id } = await start.mutateAsync(body);
      onStarted(job_id);
    } catch (e) {
      setFailure(e instanceof Error ? e.message : String(e));
    }
  };

  let body;
  if (sourcesQ.isError && !sourcesQ.data) {
    body = <QueryError what="Meraki sources" query={sourcesQ} />;
  } else if (sourcesQ.isPending) {
    body = <LoadingState text="Loading Meraki sources…" />;
  } else if (sources.length === 0) {
    body = (
      <EmptyState
        message="No Meraki source yet"
        description="Add your Meraki organization as a source and collect it once; its networks then show here."
        action={
          <div className="toolbar">
            {addSource.available && (
              <button type="button" className="btn btn-primary btn-sm" onClick={addSource.open}>
                Add source
              </button>
            )}
            <Link className="btn btn-secondary btn-sm" to={SOURCES_LINK}>
              Open Sources
            </Link>
          </div>
        }
      />
    );
  } else {
    body = (
      <ModalForm id={`${id}-form`} onSubmit={() => void submit()} disabled={disabled}>
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-org`}>
            Source
          </label>
          <select
            id={`${id}-org`}
            className="form-select"
            value={orgRef ?? ''}
            onChange={(e) => {
              setChosenOrg(Number(e.target.value));
              setChosenNetwork(null);
            }}
          >
            {sources.map((s) => (
              <option key={s.org_ref} value={s.org_ref}>
                {s.org_name} ({s.snapshot_at ? `collected ${formatBackendDateTime(s.snapshot_at)}` : 'not collected yet'})
              </option>
            ))}
          </select>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-net`}>
            Network
          </label>
          <select
            id={`${id}-net`}
            className="form-select"
            value={networkId ?? ''}
            disabled={networks.length === 0}
            onChange={(e) => setChosenNetwork(e.target.value)}
          >
            {networks.length === 0 && <option value="">No networks in the last collection</option>}
            {networks.map((n) => (
              <option key={n.id} value={n.id}>
                {n.name} · {countLabel(n.ap_count, 'AP', 'APs')}
              </option>
            ))}
          </select>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-site`}>
            Site
          </label>
          <select
            id={`${id}-site`}
            className="form-select"
            value={siteId ?? ''}
            aria-describedby={`${id}-site-help`}
            onChange={(e) => {
              setSiteId(e.target.value ? Number(e.target.value) : null);
              setFallbackFloorId(null);
            }}
          >
            <option value="">Automatic</option>
            {(sitesQ.data ?? []).map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))}
          </select>
          {siteId === null && (
            <div id={`${id}-site-help`} className="form-help">
              The site this network was imported into before, else the site named like the network, created when there
              is none.
            </div>
          )}
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor={`${id}-floor`}>
            Floor for APs without a Meraki floor plan
          </label>
          <select
            id={`${id}-floor`}
            className="form-select"
            value={fallback ?? ''}
            disabled={siteId === null}
            aria-describedby={`${id}-floor-help`}
            onChange={(e) => setFallbackFloorId(e.target.value ? Number(e.target.value) : null)}
          >
            <option value="">Automatic (the site's first floor)</option>
            {floors.map((f) => (
              <option key={f.id} value={f.id}>
                {f.name}
              </option>
            ))}
          </select>
          <div id={`${id}-floor-help`} className="form-help">
            {siteId === null
              ? "They go to the site's first floor. Choose an existing site to pick one of its floors."
              : 'They are placed from their Meraki location when that floor can place them, else they wait in its Not placed tray. Only a site with no floor lists them as not assigned.'}
          </div>
        </div>
        <label className="form-check">
          <input type="checkbox" checked={readRadios} onChange={(e) => setReadRadios(e.target.checked)} />
          Read radio channel and power
        </label>
        <div className="form-help">
          Three Meraki API calls for the whole organization and up to two for the network. Each of the three that
          Meraki refuses takes a call per AP instead, so a large network takes longer.
        </div>
        <label className="form-check">
          <input type="checkbox" checked={autoSync} onChange={(e) => setAutoSync(e.target.checked)} />
          Keep in sync after each collection
        </label>
        <div className="form-help">
          Imports this network again after each collection of the source, keeping its floor images: new APs are
          marked New, APs you moved stay. Change it later under Meraki sync.
        </div>
        {failure && <Callout tone="danger">The import did not start: {failure}</Callout>}
      </ModalForm>
    );
  }

  const formShown = !!sourcesQ.data && sources.length > 0;
  return (
    <Modal
      isOpen
      onClose={onClose}
      title="Import from Meraki"
      size="medium"
      footer={
        formShown ? (
          <ModalActions
            onClose={onClose}
            primaryLabel="Start import"
            formId={`${id}-form`}
            primaryDisabled={disabled}
            primaryBusy={start.isPending}
            primaryBusyLabel="Starting…"
          />
        ) : (
          <button type="button" className="btn btn-secondary" onClick={onClose}>
            Close
          </button>
        )
      }
    >
      {body}
    </Modal>
  );
}

// What the import is doing, by the server's phase word; done/total counts the
// reads of "reading floor plans" and the items of the other phases.
const PHASE_TEXT: Record<string, string> = {
  starting: 'Starting',
  'reading floor plans': 'Reading the network, floor plans and APs from Meraki',
  'reading radios': 'Reading radios',
  floors: 'Saving floors and images',
  'access points': 'Placing access points',
};

function phaseText(phase: string): string {
  const text = phase.replace(/[_-]+/g, ' ').trim();
  if (PHASE_TEXT[text]) return PHASE_TEXT[text];
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : 'Working';
}

function JobStatus({ job, lost }: { job: MerakiImportJob | undefined; lost: boolean }) {
  if (lost) {
    return (
      <Callout tone="warning" title="Lost track of the import">
        The import may still be running on the server. Close this dialog and refresh the floor list in a minute.
      </Callout>
    );
  }
  if (!job) return <LoadingState text="Starting the import…" />;
  if (job.status === 'running') {
    const { phase, done, total } = job.progress ?? { phase: '', done: 0, total: 0 };
    return (
      <div className="stack-sm">
        <div>
          {phaseText(phase)}
          {total > 0 && (
            <span className="text-muted">
              {' '}
              · {done} of {total}
            </span>
          )}
        </div>
        <ProgressBar value={total > 0 ? (done / total) * 100 : null} label="Import progress" />
        <p className="form-help">You can close this dialog; the import keeps running on the server.</p>
      </div>
    );
  }
  if (job.status === 'failed' || !job.result) {
    return (
      <Callout tone="danger" title="The import failed">
        {job.error || 'The server reported no result.'}
      </Callout>
    );
  }
  return <ImportSummary result={job.result} partial={job.status === 'partial'} />;
}

function ImportSummary({ result, partial }: { result: MerakiImportResult; partial: boolean }) {
  const unassigned = result.aps_unassigned ?? [];
  const added = result.aps_added ?? 0;
  const warnings = result.warnings ?? [];
  return (
    <div className="stack-sm">
      <Callout tone={partial ? 'warning' : 'success'} title={partial ? 'Imported with gaps' : 'Imported'}>
        {partial ? 'Some of the network could not be read; see the warnings below.' : 'The floors and APs are on the plan.'}
      </Callout>
      <DefinitionList
        label="Import result"
        rows={[
          ...(result.site_name ? [['Site', result.site_name] as [string, string]] : []),
          [
            'Floors',
            result.floors.length === 0 ? (
              'None'
            ) : (
              <ul key="floors" className="ap-summary-list">
                {result.floors.map((f) => (
                  <li key={f.floor_id}>
                    {f.name} <span className="text-muted">({f.created ? 'created' : 'updated'}{f.image ? ', with image' : ', no image'})</span>
                  </li>
                ))}
              </ul>
            ),
          ],
          ...(added > 0
            ? [
                [
                  'New APs',
                  <span key="added">
                    {added} <span className="text-muted">({newApsNote(result.reimport === true)})</span>
                  </span>,
                ] as [string, ReactNode],
              ]
            : []),
          ['APs placed', result.aps_placed],
          ['APs not placed', result.aps_unplaced],
          ['Positions kept (moved by hand)', result.aps_kept],
          ['Radios read', result.radios_read],
        ]}
      />
      {unassigned.length > 0 && (
        <div>
          <h4 className="ap-side-subtitle">Not on any floor ({unassigned.length})</h4>
          <p className="form-help">Meraki has no floor plan for these APs and the site has no floor to put them on.</p>
          <ul className="ap-summary-list">
            {unassigned.slice(0, UNASSIGNED_SHOWN).map((name, i) => (
              <li key={`${i}-${name}`}>{name}</li>
            ))}
            {unassigned.length > UNASSIGNED_SHOWN && (
              <li className="text-muted">and {unassigned.length - UNASSIGNED_SHOWN} more</li>
            )}
          </ul>
        </div>
      )}
      {warnings.length > 0 && (
        <div>
          <h4 className="ap-side-subtitle">Warnings ({warnings.length})</h4>
          <ul className="ap-summary-list">
            {warnings.map((w, i) => (
              <li key={i}>{w}</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
