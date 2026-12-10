import { type ReactNode, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router';

import {
  type ApBand,
  type ApPlacement,
  type MerakiImportResult,
  useAutoPlaceAps,
  useDeleteAp,
  useFloorAps,
  usePendingAps,
  useSyncApSource,
  useUpdateAp,
} from '@/api/apPlanner';
import { useAuthStatus } from '@/api/auth';
import {
  type GeoApSource,
  type GeoFloor,
  useGeoFloor,
  useGeoSite,
  useGeoSites,
  useUpdateGeoFloor,
} from '@/api/floorPlan';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { PageHelp } from '@/components/PageHelp';
import { QueryError } from '@/components/QueryError';
import { SegmentedControl } from '@/components/SegmentedControl';
import { useConfirmDelete } from '@/components/useConfirmDelete';
import { downloadText, safeFileName, toCsv } from '@/lib/csv';
import { countLabel } from '@/lib/formatCount';
import { canUseFeature, canWriteFeature } from '@/lib/tabGating';
import { SERIES_COLORS } from '@/lib/themeColors';
import { useFlashMessage } from '@/lib/useFlashMessage';
import { useSetParams } from '@/lib/useLinkedParam';
import { apPlannerLink } from '@/pages/Dashboard/dashboardLinks';
import { AddFloorModal, AddSiteModal, UploadImageModal } from '@/pages/FloorPlan/modals';

import { ApCanvas } from './ApCanvas';
import { AddApModal, SetScaleModal } from './ApDialogs';
import { ApEditor } from './ApEditor';
import { ApExportModal } from './ApExportModal';
import { ApList, ChannelLegend, ConflictList, CoverageLegend, UnplacedTray } from './ApLists';
import { ApSourcesModal } from './ApSourcesModal';
import { defaultScope, scopeChoices } from './exportRunner';
import { MerakiImportModal } from './MerakiImportModal';
import { otherFloorsPending, splitPending } from './pending';
import {
  BAND_OPTIONS,
  IDLE,
  modeHint,
  parseId,
  pickFloorId,
  type PlannerMode,
  type PlannerView,
  VIEW_OPTIONS,
} from './plannerState';
import {
  bandEmitters,
  channelColors,
  ENVIRONMENTS,
  type EnvironmentKey,
  findConflicts,
  floorScale,
  type ImageSize,
  metersPerPixel,
  type Point,
} from './planning';
import { apCsvRows } from './radios';
import { linkForFloor } from './syncSource';

type ModalState =
  | { kind: 'add-site' }
  | { kind: 'add-floor' }
  | { kind: 'upload-image' }
  | { kind: 'import'; siteId?: number | null; preferNetwork?: GeoFloor['vendor_source']; preferNetworkName?: string; jobId?: string }
  | { kind: 'links'; pick?: boolean }
  | { kind: 'add-ap'; position: Point | null }
  | { kind: 'scale'; points: [Point, Point] }
  | { kind: 'export' }
  | null;

const NO_APS: ApPlacement[] = [];
const NO_LINKS: GeoApSource[] = [];

function errorText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

/**
 * Network Tools > AP Planner: Wi-Fi access points on the Floor Plans sites
 * and floors. Import floors, AP positions and radio settings from Meraki,
 * drag an AP whose position is wrong, plan channels and power per band, and
 * check the estimated coverage and channel conflicts. Export CSV saves the
 * floor's APs; Export map saves the drawn map of a floor, the site or every
 * site as PNG or PDF. Site, floor and the open AP are in the URL
 * (`?site=&floor=&ap=`).
 */
export function ApPlanner() {
  const auth = useAuthStatus().data;
  const canWrite = canWriteFeature('floor-plan', auth);
  // The Meraki routes also need `topology`.
  const canImport = canWrite && canUseFeature('topology', auth);
  const [params] = useSearchParams();
  const setParams = useSetParams();

  const sitesQ = useGeoSites();
  const sites = sitesQ.data;
  const chosenSite = parseId(params.get('site'));
  const siteId =
    chosenSite !== null && sites?.some((s) => s.id === chosenSite) ? chosenSite : (sites?.[0]?.id ?? null);
  const siteQ = useGeoSite(siteId);
  const siteName = sites?.find((s) => s.id === siteId)?.name ?? siteQ.data?.name ?? '';
  const floors = siteQ.data?.floors;
  // The site's Meraki network links ([] without the topology feature).
  const links = siteQ.data?.ap_sources ?? NO_LINKS;
  const floorId = pickFloorId(parseId(params.get('floor')), floors);
  const floorQ = useGeoFloor(floorId);
  const floor = floorQ.data ?? null;
  const apsQ = useFloorAps(floorId);
  const aps = apsQ.data ?? NO_APS;
  const selectedId = parseId(params.get('ap'));
  const selected = aps.find((ap) => ap.id === selectedId) ?? null;

  const [band, setBand] = useState<ApBand>('5');
  const [view, setView] = useState<PlannerView>('pins');
  const [env, setEnv] = useState<EnvironmentKey>('office');
  const [modal, setModal] = useState<ModalState>(null);
  // A pick mode belongs to the floor it was started on.
  const [mode, setMode] = useState<PlannerMode>(IDLE);
  const [modeFloor, setModeFloor] = useState(floorId);
  if (modeFloor !== floorId) {
    setModeFloor(floorId);
    setMode(IDLE);
  }
  // The image's natural size, for the image it was measured on.
  const [natural, setNatural] = useState<(ImageSize & { key: string }) | null>(null);
  const imageKey = floor ? `${floor.id}:${floor.image_filename ?? ''}` : '';
  const nat = natural && natural.key === imageKey ? natural : null;
  // Natural sizes already sent per image, so a refused or ignored PUT is not repeated.
  const sizeSentRef = useRef(new Set<string>());
  const { message, flash } = useFlashMessage();

  const updateAp = useUpdateAp();
  const deleteAp = useDeleteAp();
  const autoPlace = useAutoPlaceAps();
  const syncLink = useSyncApSource();
  const pendingQ = usePendingAps();
  const updateFloor = useUpdateGeoFloor();
  const confirmDelete = useConfirmDelete();

  const scale = useMemo(() => floorScale(floor, nat), [floor, nat]);
  const n = ENVIRONMENTS[env].n;
  const emitters = useMemo(() => bandEmitters(aps, band), [aps, band]);
  const conflicts = useMemo(
    () => (view === 'channels' ? findConflicts(aps, band, { scale, n }) : []),
    [aps, band, view, scale, n],
  );
  const channelFill = useMemo(() => channelColors(aps, band, SERIES_COLORS), [aps, band]);
  const unplaced = aps.filter((ap) => ap.x_pct == null || ap.y_pct == null);
  const pendingHere = useMemo(() => splitPending(aps).pending.length, [aps]);
  const elsewhere = otherFloorsPending(pendingQ.data, siteId, floorId, apsQ.data ? pendingHere : 0);
  const hasImage = !!floor?.image_filename;

  const select = (apId: number | null) => setParams({ ap: apId === null ? null : String(apId) });

  const moveAp = async (ap: ApPlacement, pos: Point) => {
    if (!floor) return;
    try {
      await updateAp.mutateAsync({ floorId: floor.id, apId: ap.id, body: { x_pct: pos.x, y_pct: pos.y } });
    } catch (e) {
      flash('error', `${ap.name} was not moved: ${errorText(e)}`);
    }
  };

  const removeAp = async (ap: ApPlacement) => {
    if (!floor) return;
    const onFloor = floor.id;
    const deleted = await confirmDelete('AP', ap.name, () => deleteAp.mutateAsync({ floorId: onFloor, apId: ap.id }));
    if (deleted && selectedId === ap.id) select(null);
  };

  const pick = (pos: Point) => {
    if (mode.kind === 'add') {
      setMode(IDLE);
      setModal({ kind: 'add-ap', position: pos });
    } else if (mode.kind === 'place') {
      const ap = aps.find((a) => a.id === mode.apId);
      setMode(IDLE);
      if (ap) void moveAp(ap, pos);
    } else if (mode.kind === 'scale') {
      const points = [...mode.points, pos];
      setMode({ kind: 'scale', points });
      if (points.length >= 2) setModal({ kind: 'scale', points: [points[0], points[1]] });
    }
  };

  const onImageLoad = (size: ImageSize) => {
    if (!floor) return;
    setNatural({ ...size, key: imageKey });
    if (!canWrite || (floor.image_width === size.width && floor.image_height === size.height)) return;
    const sent = `${imageKey}:${size.width}x${size.height}`;
    if (sizeSentRef.current.has(sent)) return;
    sizeSentRef.current.add(sent);
    updateFloor.mutate({ floorId: floor.id, body: { image_width: size.width, image_height: size.height } });
  };

  const sync = async () => {
    if (siteId === null) return;
    const link = linkForFloor(links, floor?.vendor_source);
    if (!link) {
      // Several networks and none is this floor's: the user picks one. None
      // (the network was unlinked): the import dialog, on the floor's own
      // network, else the one named like the site.
      setModal(
        links.length > 1
          ? { kind: 'links', pick: true }
          : { kind: 'import', siteId, preferNetwork: floor?.vendor_source, preferNetworkName: siteName },
      );
      return;
    }
    try {
      const { job_id } = await syncLink.mutateAsync(link.id);
      setModal({ kind: 'import', jobId: job_id });
    } catch (e) {
      flash('error', `Sync did not start: ${errorText(e)}`);
    }
  };

  const onImported = (result: MerakiImportResult) => {
    const keep = result.floors.find((f) => f.floor_id === floorId) ?? result.floors[0];
    setParams({ site: String(result.site_id), floor: keep ? String(keep.floor_id) : null, ap: null });
  };

  const runAutoPlace = async () => {
    if (!floor) return;
    try {
      const r = await autoPlace.mutateAsync(floor.id);
      flash(r.placed > 0 ? 'success' : 'error', r.message || `${countLabel(r.placed, 'AP', 'APs')} placed.`);
    } catch (e) {
      flash('error', `Auto-place failed: ${errorText(e)}`);
    }
  };

  const exportCsv = () => {
    if (!floor) return;
    downloadText(safeFileName([siteName, floor.name, 'aps'], 'csv'), toCsv(apCsvRows(aps)));
  };
  // Export map is off only when no floor anywhere can have an image to draw.
  const nothingToExport =
    !!floor &&
    defaultScope(scopeChoices({ floor, siteName, siteFloors: floors ?? [], siteCount: sites?.length ?? 0 })) === null;

  const importButton = canImport && (
    <button type="button" className="btn btn-primary btn-sm" onClick={() => setModal({ kind: 'import' })}>
      Import from Meraki
    </button>
  );
  const addApButton = (label = 'Add AP') =>
    canWrite &&
    floor && (
      <button
        type="button"
        className="btn btn-secondary btn-sm"
        aria-pressed={mode.kind === 'add'}
        // Without an image there is nothing to click on: the AP goes to the tray.
        onClick={() => (hasImage ? setMode({ kind: 'add' }) : setModal({ kind: 'add-ap', position: null }))}
      >
        {label}
      </button>
    );
  const setScaleButton = canWrite && hasImage && (
    <button
      type="button"
      className="btn btn-secondary btn-sm"
      aria-pressed={mode.kind === 'scale'}
      title="Click two points on the plan and enter the real distance between them"
      onClick={() => setMode({ kind: 'scale', points: [] })}
    >
      Set scale
    </button>
  );

  let main: ReactNode;
  if (sitesQ.isError && !sitesQ.data) {
    main = <QueryError what="sites" query={sitesQ} />;
  } else if (sitesQ.isPending) {
    main = <LoadingState text="Loading sites…" />;
  } else if (!sites?.length) {
    main = (
      <EmptyState
        message="No sites or floors yet"
        description="Import from Meraki or add a floor."
        action={
          <div className="toolbar ap-empty-actions">
            {importButton}
            {canWrite && (
              <button type="button" className="btn btn-secondary btn-sm" onClick={() => setModal({ kind: 'add-site' })}>
                Add site
              </button>
            )}
          </div>
        }
      />
    );
  } else if (siteQ.isError && !siteQ.data) {
    main = <QueryError what="floors" query={siteQ} />;
  } else if (siteQ.isPending) {
    main = <LoadingState text="Loading floors…" />;
  } else if (!floors?.length) {
    main = (
      <EmptyState
        message={`${siteName || 'This site'} has no floors`}
        description="Import from Meraki or add a floor."
        action={
          <div className="toolbar ap-empty-actions">
            {importButton}
            {canWrite && (
              <button type="button" className="btn btn-secondary btn-sm" onClick={() => setModal({ kind: 'add-floor' })}>
                Add floor
              </button>
            )}
          </div>
        }
      />
    );
  } else if (floorQ.isError && !floorQ.data) {
    main = <QueryError what="floor" query={floorQ} />;
  } else if (!floor) {
    main = <LoadingState text="Loading floor…" />;
  } else {
    main = (
      <div className="ap-planner-body">
        <div className="ap-planner-main">
          {apsQ.isError && !apsQ.data && <QueryError what="access points" query={apsQ} />}
          {!hasImage ? (
            <div className="ap-planner-stage">
              <EmptyState
                message="No floor plan image"
                description="Upload a drawing of this floor to place APs on it."
                action={
                  canWrite && (
                    <button type="button" className="btn btn-primary btn-sm" onClick={() => setModal({ kind: 'upload-image' })}>
                      Upload floor image
                    </button>
                  )
                }
              />
            </div>
          ) : (
            <div className="ap-planner-stage">
              {apsQ.isPending && <LoadingState variant="inline" text="Loading APs…" />}
              <ApCanvas
                floor={floor}
                aps={aps}
                band={band}
                view={view}
                scale={scale}
                n={n}
                emitters={emitters}
                conflicts={conflicts}
                channelFill={channelFill}
                selectedId={selectedId}
                canWrite={canWrite}
                picking={mode.kind !== 'idle'}
                scalePoints={mode.kind === 'scale' ? mode.points : []}
                onSelect={select}
                onMove={moveAp}
                onPick={pick}
                onDropAp={(apId, pos) => {
                  const ap = aps.find((a) => a.id === apId);
                  if (ap) void moveAp(ap, pos);
                }}
                onDelete={(ap) => void removeAp(ap)}
                onImageLoad={onImageLoad}
              />
            </div>
          )}
          {hasImage && view === 'coverage' &&
            (scale ? (
              <CoverageLegend environment={ENVIRONMENTS[env].label} n={n} />
            ) : (
              <EmptyState
                compact
                message="Coverage needs the floor's scale"
                description="Use Set scale: click two points on the plan and enter the distance between them."
                action={setScaleButton}
              />
            ))}
          {hasImage && view === 'channels' && <ChannelLegend colors={channelFill} />}
          <UnplacedTray aps={unplaced} canPlace={canWrite && hasImage} onSelect={select} />
        </div>

        <aside className="card ap-planner-side" aria-label={selected ? 'AP editor' : 'Floor APs'}>
          {selected ? (
            <ApEditor
              key={selected.id}
              floorId={floor.id}
              ap={selected}
              canWrite={canWrite}
              canPlace={hasImage}
              floors={floors}
              onClose={() => select(null)}
              onPlace={(apId) => setMode({ kind: 'place', apId })}
              onDelete={(ap) => void removeAp(ap)}
              onMoved={(ap) => setParams({ floor: String(ap.floor_id), ap: String(ap.id) })}
            />
          ) : (
            <div className="stack">
              {view === 'channels' && (
                <ConflictList conflicts={conflicts} band={band} hasScale={!!scale} onSelect={select} />
              )}
              <ApList
                aps={aps}
                band={band}
                onSelect={select}
                empty={
                  apsQ.isPending ? (
                    <LoadingState text="Loading APs…" />
                  ) : (
                    <EmptyState
                      compact
                      message="No APs on this floor"
                      description="Import from Meraki or add an AP."
                      action={
                        (importButton || addApButton()) && (
                          <div className="toolbar ap-empty-actions">
                            {importButton}
                            {addApButton()}
                          </div>
                        )
                      }
                    />
                  )
                }
              />
            </div>
          )}
        </aside>
      </div>
    );
  }

  const placingName = mode.kind === 'place' ? aps.find((a) => a.id === mode.apId)?.name : undefined;
  const mpp = scale && nat ? metersPerPixel(scale.widthM, nat.width) : null;

  return (
    <div className="stack ap-planner">
      <PageHelp
        pageKey="ap-planner"
        title="Plan Wi-Fi access points on floor plans"
        text="Import floor plans, AP positions and radio settings from Meraki, or add floors and planned APs by hand. Drag an AP whose position is wrong (it stays where you put it), set each band's channel and power, and check the estimated coverage and channel conflicts."
        guide="AP-Planner#using-the-planner"
      />

      <div className="toolbar ap-planner-toolbar">
        <select
          className="form-select form-select-sm"
          aria-label="Site"
          value={siteId ?? ''}
          disabled={!sites?.length}
          onChange={(e) => setParams({ site: e.target.value || null, floor: null, ap: null })}
        >
          {!sites?.length && <option value="">No sites</option>}
          {sites?.map((s) => (
            <option key={s.id} value={s.id}>
              {s.name}
            </option>
          ))}
        </select>
        <select
          className="form-select form-select-sm"
          aria-label="Floor"
          value={floorId ?? ''}
          disabled={!floors?.length}
          onChange={(e) => setParams({ floor: e.target.value || null, ap: null })}
        >
          {!floors?.length && <option value="">No floors</option>}
          {floors?.map((f) => (
            <option key={f.id} value={f.id}>
              {floorOptionLabel(f)}
            </option>
          ))}
        </select>
        {canWrite && siteId !== null && (
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => setModal({ kind: 'add-floor' })}>
            Add floor
          </button>
        )}
        {canWrite && floor && (
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => setModal({ kind: 'upload-image' })}>
            Upload floor image
          </button>
        )}
        {importButton}
        {canImport && (links.length > 0 || floor?.vendor === 'meraki') && (
          <BusyButton
            className="btn btn-secondary btn-sm"
            busy={syncLink.isPending}
            busyLabel="Starting…"
            title="Import this floor's Meraki network again: new APs, positions not moved by hand, radio readings"
            onClick={() => void sync()}
          >
            Sync
          </BusyButton>
        )}
        {links.length > 0 && (
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            title="The Meraki networks of this site: auto-sync, last sync, Sync now, Unlink"
            onClick={() => setModal({ kind: 'links' })}
          >
            Meraki sync
          </button>
        )}
        <span className="toolbar-spacer" />
        {floor && (
          <button type="button" className="btn btn-secondary btn-sm" disabled={aps.length === 0} onClick={exportCsv}>
            Export CSV
          </button>
        )}
        {floor && (
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            disabled={nothingToExport}
            title={
              nothingToExport
                ? 'No floor has a floor plan image to draw'
                : 'Save the map of this floor, the site or every site as PNG or PDF'
            }
            onClick={() => setModal({ kind: 'export' })}
          >
            Export map
          </button>
        )}
      </div>

      {floor && (
        <div className="toolbar ap-planner-toolbar">
          {addApButton()}
          {setScaleButton}
          {canWrite && hasImage && (
            <BusyButton
              className="btn btn-secondary btn-sm"
              busy={autoPlace.isPending}
              busyLabel="Placing…"
              title="Place every AP not moved by hand from its Meraki location (GPS), through the floor's corners or the locked APs"
              onClick={() => void runAutoPlace()}
            >
              Auto-place
            </BusyButton>
          )}
          <SegmentedControl options={BAND_OPTIONS} value={band} onChange={setBand} aria-label="Band" />
          <SegmentedControl options={VIEW_OPTIONS} value={view} onChange={setView} aria-label="View" />
          {view !== 'pins' && (
            <select
              className="form-select form-select-sm"
              aria-label="Environment"
              title="How fast the signal fades: open space, an office, dense walls"
              value={env}
              onChange={(e) => setEnv(e.target.value as EnvironmentKey)}
            >
              {(Object.keys(ENVIRONMENTS) as EnvironmentKey[]).map((k) => (
                <option key={k} value={k}>
                  {ENVIRONMENTS[k].label}
                </option>
              ))}
            </select>
          )}
          <span className="toolbar-spacer" />
          <span className="text-muted ap-scale-readout">
            {scale
              ? `Scale: ${scale.widthM.toFixed(1)} × ${scale.heightM.toFixed(1)} m${mpp ? ` · ${mpp.toFixed(3)} m/px` : ''}`
              : 'No scale set'}
          </span>
        </div>
      )}

      {mode.kind !== 'idle' && (
        <Callout
          tone="info"
          role="status"
          action={
            <div className="toolbar ap-empty-actions">
              {mode.kind !== 'scale' && (
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  title="For the keyboard: put it in the middle, then move it with the arrow keys"
                  onClick={() => pick({ x: 0.5, y: 0.5 })}
                >
                  Use the center
                </button>
              )}
              <button type="button" className="btn btn-secondary btn-sm" onClick={() => setMode(IDLE)}>
                Cancel
              </button>
            </div>
          }
        >
          {modeHint(mode, placingName)}
        </Callout>
      )}
      {message && <Callout tone={message.kind === 'success' ? 'success' : 'danger'}>{message.text}</Callout>}
      {elsewhere && siteId !== null && (
        <Callout tone="warning" role="status">
          {countLabel(elsewhere.count, 'access point', 'access points')} on other floors{' '}
          {elsewhere.count === 1 ? 'needs' : 'need'} a location
          {elsewhere.floors.length > 0 && ': '}
          {elsewhere.floors.map((f, i) => (
            <span key={f.floor_id}>
              {i > 0 && ', '}
              <Link to={apPlannerLink(siteId, f.floor_id)}>{f.floor_name}</Link>
            </span>
          ))}
          .
        </Callout>
      )}

      {main}

      {modal?.kind === 'add-site' && <AddSiteModal onClose={() => setModal(null)} />}
      {modal?.kind === 'add-floor' && siteId !== null && (
        <AddFloorModal
          siteId={siteId}
          onClose={() => setModal(null)}
          onCreated={(created) => setParams({ site: String(siteId), floor: String(created.id), ap: null })}
        />
      )}
      {modal?.kind === 'upload-image' && floorId !== null && (
        <UploadImageModal floorId={floorId} onClose={() => setModal(null)} />
      )}
      {modal?.kind === 'import' && (
        <MerakiImportModal
          // A new job (Sync now from the links dialog) is a new dialog.
          key={modal.jobId ?? 'form'}
          siteId={modal.siteId}
          preferNetwork={modal.preferNetwork}
          preferNetworkName={modal.preferNetworkName}
          jobId={modal.jobId}
          onClose={() => setModal(null)}
          onImported={onImported}
        />
      )}
      {modal?.kind === 'links' && (
        <ApSourcesModal
          links={links}
          floors={floors ?? []}
          canWrite={canImport}
          pick={modal.pick}
          onClose={() => setModal(null)}
          onSyncStarted={(jobId) => setModal({ kind: 'import', jobId })}
        />
      )}
      {modal?.kind === 'add-ap' && floor && (
        <AddApModal
          floorId={floor.id}
          position={modal.position}
          onClose={() => setModal(null)}
          onCreated={(ap) => select(ap.id)}
        />
      )}
      {modal?.kind === 'export' && floor && siteId !== null && (
        <ApExportModal
          site={{ id: siteId, name: siteName }}
          floor={floor}
          siteFloors={floors ?? []}
          siteCount={sites?.length ?? 0}
          band={band}
          view={view}
          environment={env}
          onClose={() => setModal(null)}
        />
      )}
      {modal?.kind === 'scale' && floor && nat && (
        <SetScaleModal
          floorId={floor.id}
          points={modal.points}
          natural={nat}
          onClose={() => {
            setModal(null);
            setMode(IDLE);
          }}
        />
      )}
    </div>
  );
}

function floorOptionLabel(f: GeoFloor): string {
  return typeof f.ap_count === 'number' ? `${f.name} (${countLabel(f.ap_count, 'AP', 'APs')})` : f.name;
}
