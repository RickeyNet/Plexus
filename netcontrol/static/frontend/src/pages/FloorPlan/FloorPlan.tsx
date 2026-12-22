import { type ReactNode, useMemo, useState } from 'react';

import { LoadingState } from '@/components/LoadingState';
import { PageHeader } from '@/components/PageHeader';
import { PageHelp } from '@/components/PageHelp';
import { QueryError } from '@/components/QueryError';
import { TabBar } from '@/components/TabBar';
import { useDialogs } from '@/components/DialogProvider-context';
import {
  FloorPlacement,
  GeoFloor,
  GeoFloorPlan,
  GeoSiteSummary,
  useFloorPlacements,
  useGeoFloor,
  useGeoOverview,
  useGeoSite,
  useGeoSites,
} from '@/api/floorPlan';
import { type HostOption, useHostOptions } from '@/api/inventory';
import { clickableProps } from '@/lib/clickable';
import { usePathTab } from '@/lib/usePathTab';

import { FloorCanvas } from './FloorCanvas';
import { AddFloorModal, AddSiteModal, EditFloorModal } from './modals';
import { RenamePlanModal, ReplacePlanImageModal, UploadFloorPlansModal } from './planModals';
import { activePlan } from './plans';
import { PlanStrip } from './PlanStrip';
import { SiteMap } from './SiteMap';
import { statusColor } from './statusColor';
import { useConfirmDeleteFloor } from './useConfirmDeleteFloor';
import { type PlanActionResult, useConfirmDeletePlan, useConfirmMakeMainPlan } from './usePlanActions';

type ModalKind =
  | 'add-site'
  | 'add-floor'
  | 'edit-floor'
  | 'upload-plans'
  | 'rename-plan'
  | 'replace-plan-image'
  | null;

const NO_HOSTS: HostOption[] = [];

const TABS = [
  { key: 'plans', label: 'Floor plans' },
  { key: 'map', label: 'Site map' },
] as const;
const TAB_KEYS = TABS.map((t) => t.key);

export function FloorPlan() {
  const { alert } = useDialogs();
  const [tab, selectTab] = usePathTab('/floor-plan', TAB_KEYS, 'plans');
  const sites = useGeoOverview();
  // Host counts per site come with the site list (GET /geo/sites).
  const siteRows = useGeoSites();
  const hostCounts = useMemo(
    () => new Map((siteRows.data ?? []).map((s) => [s.id, s.host_count])),
    [siteRows.data],
  );
  const [siteId, setSiteId] = useState<number | null>(null);
  const [floorId, setFloorId] = useState<number | null>(null);
  // The plan chosen on the strip; null shows the floor's main plan. Cleared
  // wherever the floor changes; a chosen plan that is gone falls back.
  const [planId, setPlanId] = useState<number | null>(null);
  const [placeMode, setPlaceMode] = useState(false);
  const [modal, setModal] = useState<ModalKind>(null);

  const site = useGeoSite(siteId);
  const floor = useGeoFloor(floorId);
  const plan = activePlan(floor.data?.plans, planId);
  // The pins of the open plan: UNPLACED DEVICES lists the hosts not on it.
  const placements = useFloorPlacements(floorId, plan?.id ?? null);

  // Only fetch inventory groups when the user enters place-mode, matching the
  // legacy module's lazy load.
  const inventory = useHostOptions(placeMode);
  const allHosts = inventory.data ?? NO_HOSTS;

  const placedIds = useMemo(
    () => new Set((placements.data ?? []).map((p) => p.host_id)),
    [placements.data],
  );

  const unplaced = useMemo(
    () => allHosts.filter((h) => !placedIds.has(h.id)),
    [allHosts, placedIds],
  );

  const confirmDeleteFloor = useConfirmDeleteFloor();
  const confirmDeletePlan = useConfirmDeletePlan();
  const confirmMakeMain = useConfirmMakeMainPlan();

  const reportFailure = (result: PlanActionResult, title: string) => {
    if (result.confirmed && !result.ok) {
      void alert({
        title,
        message: `${result.error}\n\nReload the page and try again.`,
        variant: 'error',
      });
    }
  };

  const sitesError = sites.isError && !sites.data && (
    <QueryError what="sites" query={sites} />
  );
  const floorsError = site.isError && !site.data && (
    <QueryError what="floors" query={site} />
  );
  const floorError = floor.isError && !floor.data && (
    <QueryError what="floor" query={floor} />
  );
  const placementsError = placements.isError && !placements.data && (
    <QueryError what="device placements" query={placements} />
  );
  const inventoryError = inventory.isError && !inventory.data && (
    <QueryError what="inventory devices" query={inventory} />
  );

  return (
    <>
      <PageHeader title="Floor Plan Mapping">
        <button
          type="button"
          className="btn btn-primary"
          onClick={() => setModal('add-site')}
        >
          + Add Site
        </button>
        <button
          type="button"
          className="btn btn-secondary"
          onClick={() => sites.refetch()}
          disabled={sites.isFetching}
        >
          Refresh
        </button>
      </PageHeader>

      <PageHelp
        guide="Floor-Plan"
        pageKey="floor-plan"
        title="Place Devices on Floor Plans"
        text="Upload one or more floor plan images per floor, then drag inventory devices onto them. Each plan has its own pins; the main plan is the one the AP Planner draws. Devices show live status colors so you can locate problems geographically - handy for closet-based switch ops and physical site reviews."
      />

      <TabBar tabs={TABS} active={tab} onChange={selectTab} aria-label="Floor plan views" />

      {tab === 'map' && (
        <>
          {sitesError}
          {sites.isPending && <LoadingState text="Loading sites…" />}
          {sites.data && <SiteMap sites={sites.data} />}
        </>
      )}

      {tab === 'plans' && (
      <div
        style={{
          display: 'flex',
          gap: '1rem',
          height: 'calc(100vh - 260px)',
          overflow: 'hidden',
        }}
      >
        <SitesPanel
          sites={sites.data}
          hostCounts={hostCounts}
          loading={sites.isPending}
          loadError={sitesError}
          activeSiteId={siteId}
          activeFloorId={floorId}
          siteFloors={site.data?.floors}
          floorsError={floorsError}
          onSelectSite={(id) => {
            setSiteId(id);
            setFloorId(null);
            setPlanId(null);
            setPlaceMode(false);
          }}
          onSelectFloor={(id) => {
            setFloorId(id);
            setPlanId(null);
            setPlaceMode(false);
          }}
        />

        <CanvasPanel
          site={site.data ?? null}
          floor={floor.data ?? null}
          plan={plan}
          floorError={floorError || placementsError}
          placements={placements.data ?? []}
          placementsLoading={plan !== null && placements.isPending}
          placeMode={placeMode}
          onTogglePlaceMode={() => setPlaceMode((v) => !v)}
          onAddFloor={() => setModal('add-floor')}
          onUploadPlans={() => setModal('upload-plans')}
          onSelectPlan={setPlanId}
          onRenamePlan={() => setModal('rename-plan')}
          onReplacePlanImage={() => setModal('replace-plan-image')}
          onMakeMainPlan={async () => {
            if (!floor.data || !plan) return;
            reportFailure(await confirmMakeMain(floor.data, plan), 'The main plan did not change');
          }}
          onDeletePlan={async () => {
            if (!floor.data || !plan) return;
            const pins = placements.data ? placements.data.length : null;
            const result = await confirmDeletePlan(floor.data, plan, pins);
            if (result.confirmed && result.ok) setPlanId(null);
            reportFailure(result, 'The plan was not deleted');
          }}
          onEditFloor={() => setModal('edit-floor')}
          onDeleteFloor={async () => {
            if (!floor.data) return;
            const result = await confirmDeleteFloor(floor.data);
            if (result.confirmed && result.ok) {
              setFloorId(null);
              setPlanId(null);
            } else if (result.confirmed && !result.ok) {
              void alert({
                message: `Failed to delete floor: ${result.error}`,
                variant: 'error',
              });
            }
          }}
          unplaced={unplaced}
          unplacedError={inventoryError}
        />
      </div>
      )}

      {modal === 'add-site' && <AddSiteModal onClose={() => setModal(null)} />}
      {modal === 'add-floor' && siteId !== null && (
        <AddFloorModal siteId={siteId} onClose={() => setModal(null)} />
      )}
      {modal === 'edit-floor' && floor.data && (
        <EditFloorModal floor={floor.data} onClose={() => setModal(null)} />
      )}
      {modal === 'upload-plans' && floorId !== null && (
        <UploadFloorPlansModal
          floorId={floorId}
          onClose={() => setModal(null)}
          onUploaded={(created) => setPlanId(created[0].id)}
        />
      )}
      {modal === 'rename-plan' && floorId !== null && plan && (
        <RenamePlanModal floorId={floorId} plan={plan} onClose={() => setModal(null)} />
      )}
      {modal === 'replace-plan-image' && floorId !== null && plan && (
        <ReplacePlanImageModal floorId={floorId} plan={plan} onClose={() => setModal(null)} />
      )}
    </>
  );
}

// ── Left panel: site + floor list ──────────────────────────────────────────

function SitesPanel({
  sites,
  hostCounts,
  loading,
  loadError,
  activeSiteId,
  activeFloorId,
  siteFloors,
  floorsError,
  onSelectSite,
  onSelectFloor,
}: {
  sites: GeoSiteSummary[] | undefined;
  /** Hosts linked to each site, by site id, when the server reports it. */
  hostCounts: Map<number, number | null | undefined>;
  loading: boolean;
  loadError: ReactNode;
  activeSiteId: number | null;
  activeFloorId: number | null;
  siteFloors: GeoFloor[] | undefined;
  floorsError: ReactNode;
  onSelectSite: (id: number) => void;
  onSelectFloor: (id: number) => void;
}) {
  return (
    <div
      style={{
        width: 240,
        minWidth: 180,
        flexShrink: 0,
        overflowY: 'auto',
        background: 'var(--card-bg)',
        border: '1px solid var(--border)',
        borderRadius: '0.5rem',
        padding: '0.5rem',
      }}
    >
      {loadError}
      {loading && <LoadingState text="Loading sites…" />}
      {sites && sites.length === 0 && (
        <div style={{ padding: '0.75rem', color: 'var(--text-muted)', fontSize: '0.82rem' }}>
          No sites yet.
          <br />
          Click <strong>+ Add Site</strong> to create one.
        </div>
      )}
      {sites?.map((s) => {
        const isActive = activeSiteId === s.id;
        const online = Number(s.online_count) || 0;
        const offline = Number(s.offline_count) || 0;
        const unknown = Number(s.unknown_count) || 0;
        const placed = Number(s.placed_device_count) || 0;
        const floors = Number(s.floor_count) || 0;
        const hosts = s.host_count ?? hostCounts.get(s.id);
        return (
          <div
            key={s.id}
            style={{
              padding: '0.5rem 0.6rem',
              borderRadius: 4,
              cursor: 'pointer',
              marginBottom: 2,
              background: isActive ? 'var(--primary-soft)' : undefined,
            }}
          >
            <div
              {...clickableProps(() => onSelectSite(s.id))}
              aria-current={isActive ? 'true' : undefined}
            >
              <div style={{ fontWeight: 600, fontSize: '0.85rem' }}>{s.name}</div>
              {s.address && (
                <div style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>
                  {s.address}
                </div>
              )}
              <div
                style={{
                  fontSize: '0.72rem',
                  color: 'var(--text-muted)',
                  marginTop: 2,
                }}
              >
                {floors} floor{floors !== 1 ? 's' : ''} · {placed} pinned
                {typeof hosts === 'number' && ` · ${hosts} host${hosts !== 1 ? 's' : ''}`}
                {online > 0 && (
                  <span style={{ color: 'var(--success)', marginLeft: 4 }}>● {online}</span>
                )}
                {offline > 0 && (
                  <span style={{ color: 'var(--danger)', marginLeft: 4 }}>● {offline}</span>
                )}
                {unknown > 0 && (
                  <span style={{ color: 'var(--text-muted)', marginLeft: 4 }}>● {unknown}</span>
                )}
              </div>
            </div>
            {isActive && (
              <FloorList
                floors={siteFloors}
                loadError={floorsError}
                activeFloorId={activeFloorId}
                onSelect={onSelectFloor}
              />
            )}
          </div>
        );
      })}
    </div>
  );
}

function FloorList({
  floors,
  loadError,
  activeFloorId,
  onSelect,
}: {
  floors: GeoFloor[] | undefined;
  loadError: ReactNode;
  activeFloorId: number | null;
  onSelect: (id: number) => void;
}) {
  return (
    <div
      style={{ display: 'block', marginTop: '0.4rem', paddingLeft: '0.6rem' }}
      onClick={(e) => e.stopPropagation()}
    >
      {loadError}
      {floors && floors.length === 0 && (
        <div style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>
          No floors - add one above
        </div>
      )}
      {floors?.map((f) => {
        const isActive = activeFloorId === f.id;
        return (
          <div
            key={f.id}
            {...clickableProps(() => onSelect(f.id))}
            aria-current={isActive ? 'true' : undefined}
            style={{
              padding: '3px 6px',
              borderRadius: 3,
              cursor: 'pointer',
              fontSize: '0.81rem',
              background: isActive ? 'var(--primary-soft)' : undefined,
              fontWeight: isActive ? 600 : undefined,
            }}
          >
            {f.name}
            {f.placed_device_count ? (
              <span style={{ color: 'var(--text-muted)' }}>
                {' '}
                ({f.placed_device_count})
              </span>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}

// ── Right panel: canvas + toolbar ──────────────────────────────────────────

function CanvasPanel({
  site,
  floor,
  plan,
  floorError,
  placements,
  placementsLoading,
  placeMode,
  onTogglePlaceMode,
  onAddFloor,
  onUploadPlans,
  onSelectPlan,
  onRenamePlan,
  onReplacePlanImage,
  onMakeMainPlan,
  onDeletePlan,
  onEditFloor,
  onDeleteFloor,
  unplaced,
  unplacedError,
}: {
  site: { name: string } | null;
  floor: GeoFloor | null;
  /** The open plan of the floor; null when it has none. */
  plan: GeoFloorPlan | null;
  floorError: ReactNode;
  placements: FloorPlacement[];
  placementsLoading: boolean;
  placeMode: boolean;
  onTogglePlaceMode: () => void;
  onAddFloor: () => void;
  onUploadPlans: () => void;
  onSelectPlan: (planId: number) => void;
  onRenamePlan: () => void;
  onReplacePlanImage: () => void;
  onMakeMainPlan: () => void;
  onDeletePlan: () => void;
  onEditFloor: () => void;
  onDeleteFloor: () => void;
  unplaced: HostOption[];
  unplacedError: ReactNode;
}) {
  const breadcrumb = floor
    ? `${site?.name ?? '-'} › ${floor.name}`
    : site
      ? site.name
      : 'Select a site and floor';

  return (
    <div
      style={{
        flex: 1,
        display: 'flex',
        flexDirection: 'column',
        overflow: 'hidden',
        background: 'var(--card-bg)',
        border: '1px solid var(--border)',
        borderRadius: '0.5rem',
      }}
    >
      <div
        style={{
          display: 'flex',
          gap: '0.5rem',
          alignItems: 'center',
          padding: '0.5rem 0.75rem',
          borderBottom: '1px solid var(--border)',
          flexWrap: 'wrap',
        }}
      >
        <span style={{ fontSize: '0.85rem', color: 'var(--text-muted)' }}>
          {breadcrumb}
        </span>
        <span style={{ flex: 1 }} />
        {site && (
          <button
            type="button"
            className="btn btn-sm btn-secondary"
            onClick={onAddFloor}
          >
            + Add Floor
          </button>
        )}
        {floor && (
          <>
            <button
              type="button"
              className="btn btn-sm btn-secondary"
              onClick={onUploadPlans}
            >
              Upload Floor Plans
            </button>
            <button
              type="button"
              className="btn btn-sm btn-secondary"
              onClick={onEditFloor}
            >
              Edit Floor
            </button>
            <button
              type="button"
              className="btn btn-sm btn-danger"
              onClick={onDeleteFloor}
            >
              Delete Floor
            </button>
            <label
              style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.82rem' }}
            >
              <input
                type="checkbox"
                checked={placeMode}
                onChange={onTogglePlaceMode}
              />
              Edit pins
            </label>
          </>
        )}
      </div>

      {floor && plan && floor.plans && (
        <PlanStrip
          plans={floor.plans}
          active={plan}
          onSelect={onSelectPlan}
          onRename={onRenamePlan}
          onReplaceImage={onReplacePlanImage}
          onMakeMain={onMakeMainPlan}
          onDelete={onDeletePlan}
        />
      )}

      <div
        style={{
          flex: 1,
          overflow: 'auto',
          position: 'relative',
          background: 'var(--bg)',
          padding: plan ? 0 : '1rem',
        }}
      >
        {floorError}
        {!floor && !floorError && (
          <div
            style={{
              display: 'flex',
              flexDirection: 'column',
              alignItems: 'center',
              justifyContent: 'center',
              height: '100%',
              color: 'var(--text-muted)',
              gap: '0.5rem',
            }}
          >
            <svg
              width={64}
              height={64}
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth={1.5}
            >
              <rect x="3" y="3" width="18" height="18" rx="2" />
              <path d="M9 9h6M9 12h6M9 15h4" />
            </svg>
            <p style={{ margin: 0 }}>Select a floor to view its map.</p>
          </div>
        )}
        {floor && placementsLoading && (
          <LoadingState text="Loading floor…" />
        )}
        {floor && !placementsLoading && !floorError && (
          <FloorCanvas
            key={plan?.id ?? 'none'}
            floor={floor}
            plan={plan}
            placements={placements}
            placeMode={placeMode}
          />
        )}
      </div>

      {placeMode && floor && plan && (
        <UnplacedDevicesSidebar hosts={unplaced} loadError={unplacedError} />
      )}
    </div>
  );
}

// ── Bottom: unplaced devices sidebar (drag source) ─────────────────────────

function UnplacedDevicesSidebar({
  hosts,
  loadError,
}: {
  hosts: HostOption[];
  loadError: ReactNode;
}) {
  return (
    <div
      style={{
        borderTop: '1px solid var(--border)',
        maxHeight: 200,
        overflowY: 'auto',
        padding: '0.5rem 0.75rem',
      }}
    >
      <div
        style={{
          fontSize: '0.8rem',
          fontWeight: 600,
          marginBottom: '0.4rem',
          color: 'var(--text-muted)',
        }}
      >
        UNPLACED DEVICES - drag onto the floor plan above
      </div>
      {loadError ? (
        loadError
      ) : hosts.length === 0 ? (
        <span style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>
          All devices placed.
        </span>
      ) : (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.4rem' }}>
          {hosts.map((h) => (
            <div
              key={h.id}
              draggable
              onDragStart={(e) => {
                e.dataTransfer.setData('text/plain', String(h.id));
                e.dataTransfer.effectAllowed = 'copy';
              }}
              style={{
                padding: '3px 8px',
                background: 'var(--card-bg)',
                border: '1px solid var(--border)',
                borderRadius: 12,
                fontSize: '0.78rem',
                cursor: 'grab',
                userSelect: 'none',
              }}
            >
              <span
                style={{
                  display: 'inline-block',
                  width: 8,
                  height: 8,
                  borderRadius: '50%',
                  background: statusColor(h.status),
                  marginRight: 4,
                }}
              />
              {h.hostname}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
