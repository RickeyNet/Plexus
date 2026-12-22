import { type ReactNode, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import { Link, useNavigate, useParams } from 'react-router';

import {
  exportDashboard,
  type DashboardPanel,
  type DashboardVariable,
  useCustomDashboard,
  useCustomDashboards,
  useDeleteCustomDashboard,
  useDeletePanel,
} from '@/api/dashboard';
import { groupLabel, type InventoryGroupFull, useInventoryGroups } from '@/api/inventory';
import { DeleteButton } from '@/components/DeleteButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { PageHeader } from '@/components/PageHeader';
import { downloadText } from '@/lib/csv';
import { useTimeRange } from '@/lib/timeRange-context';

import { dashboardFileName } from './dashboardFile';
import { DashboardSwitcher } from './DashboardSwitcher';
import { dashboardVariableValues, sharingNote } from './helpers';
import { Panel } from './Panel';
import { PanelModal } from './PanelModal';
import { ShareDashboardModal } from './ShareDashboardModal';
import { rotationLabel, useDashboardWall, WALL_ROTATIONS } from './wall';

function parseVariables(json: string | undefined): DashboardVariable[] {
  if (!json) return [];
  try {
    const parsed = JSON.parse(json);
    return Array.isArray(parsed) ? (parsed as DashboardVariable[]) : [];
  } catch {
    return [];
  }
}

interface WallFrameProps {
  title: string;
  wall: ReturnType<typeof useDashboardWall>;
  children: ReactNode;
}

// The wall covers the whole window, sidebar and top bar included. The page sits
// in a stacking context of its own (.main-content), so it is drawn through a
// portal on <body>, as Modal and Menu are.
function WallFrame({ title, wall, children }: WallFrameProps) {
  return createPortal(
    <div className="dashboard-wall" role="region" aria-label={`${title} wall`}>
      <div className="dashboard-wall-bar">
        <h1 className="dashboard-wall-title">{title}</h1>
        <select
          className="form-select"
          aria-label="Rotate dashboards"
          value={wall.seconds}
          onChange={(e) => wall.setSeconds(Number(e.target.value))}
        >
          {WALL_ROTATIONS.map((sec) => (
            <option key={sec} value={sec}>
              {rotationLabel(sec)}
            </option>
          ))}
        </select>
        <button type="button" className="btn btn-secondary" onClick={wall.exit}>
          Exit wall
        </button>
      </div>
      {children}
    </div>,
    document.body,
  );
}

export function DashboardViewer() {
  const { confirm, alert } = useDialogs();
  const { range } = useTimeRange();
  const { id } = useParams<{ id: string }>();
  const dashboardId =
    id != null && Number.isFinite(Number(id)) ? Number(id) : null;
  const navigate = useNavigate();

  const dashQuery = useCustomDashboard(dashboardId);
  const listQuery = useCustomDashboards();
  const wall = useDashboardWall({
    ids: (listQuery.data ?? []).map((d) => d.id),
    current: dashboardId,
    goTo: (next) => void navigate(`/dashboards/${next}`),
  });
  const deleteDashboard = useDeleteCustomDashboard();
  const deletePanel = useDeletePanel(dashboardId ?? 0);

  const [editMode, setEditMode] = useState(false);
  const [showShare, setShowShare] = useState(false);
  const [showAddPanel, setShowAddPanel] = useState(false);
  const [editPanel, setEditPanel] = useState<DashboardPanel | null>(null);
  // The values picked in the variables bar; an unpicked variable takes its default.
  const [picked, setPicked] = useState<Record<string, string>>({});

  const variables = useMemo(
    () => parseVariables(dashQuery.data?.variables_json),
    [dashQuery.data?.variables_json],
  );
  const variableValues = useMemo(() => dashboardVariableValues(variables, picked), [variables, picked]);
  // A host variable needs the full listing; a group variable alone only the
  // groups-only one; no variable, neither.
  const needsHosts = variables.some((v) => v.type === 'host');
  const groupsQuery = useInventoryGroups(needsHosts, needsHosts || variables.some((v) => v.type === 'group'));

  // Loading and failing states stay inside the wall, so a rotation to a dashboard
  // not yet loaded never drops out of it, and Exit wall stays reachable.
  if (dashQuery.isPending) {
    if (wall.active) {
      return (
        <WallFrame title="Dashboard" wall={wall}>
          <div className="skeleton skeleton-card" style={{ height: 288 }} />
        </WallFrame>
      );
    }
    return (
      <>
        <PageHeader title="Dashboard" />
        <div className="skeleton skeleton-card" style={{ height: 288 }} />
      </>
    );
  }

  if (dashQuery.error || !dashQuery.data) {
    if (wall.active) {
      return (
        <WallFrame title="Dashboard" wall={wall}>
          <div className="glass-card card" style={{ borderColor: 'var(--danger)' }}>
            <strong>Failed to load dashboard:</strong>{' '}
            {dashQuery.error ? (dashQuery.error as Error).message : 'Not found'}
          </div>
        </WallFrame>
      );
    }
    return (
      <>
        <PageHeader title="Dashboard" />
        <div className="stack">
          <div className="glass-card card" style={{ borderColor: 'var(--danger)' }}>
            <strong>Failed to load dashboard:</strong>{' '}
            {dashQuery.error ? (dashQuery.error as Error).message : 'Not found'}
          </div>
          <div>
            <Link to="/dashboards" className="btn btn-secondary">
              ← Back to Dashboards
            </Link>
          </div>
        </div>
      </>
    );
  }

  const dashboard = dashQuery.data;
  const panels = dashboard.panels ?? [];
  // A dashboard shared with the caller is view only. Edit mode outlives a
  // switch to another dashboard, so it counts only where the caller may edit.
  const canEdit = dashboard.can_edit !== false;
  const editing = canEdit && editMode;
  const note = sharingNote(dashboard);

  const handleDeleteDashboard = async () => {
    if (!dashboardId) return;
    if (
      !(await confirm({
        title: 'Delete dashboard',
        message: `Delete dashboard "${dashboard.name}"? All panels will be removed. This action cannot be undone.`,
        confirmLabel: 'Delete',
      }))
    )
      return;
    deleteDashboard.mutate(dashboardId, {
      onSuccess: () => navigate('/dashboards'),
      onError: (e) => {
        void alert({ message: (e as Error).message, variant: 'error' });
      },
    });
  };

  const handleDeletePanel = async (panel: DashboardPanel) => {
    if (
      !(await confirm({
        title: 'Delete panel',
        message: `Delete panel "${panel.title || 'Untitled'}"?`,
        confirmLabel: 'Delete',
      }))
    )
      return;
    deletePanel.mutate(panel.id, {
      onError: (e) => {
        void alert({ message: (e as Error).message, variant: 'error' });
      },
    });
  };

  const handleExport = () => {
    exportDashboard(dashboard.id).then(
      (file) => downloadText(dashboardFileName(dashboard.name), JSON.stringify(file, null, 2), 'application/json'),
      (e: Error) => void alert({ message: e.message, variant: 'error' }),
    );
  };

  const grid = panels.length === 0 ? null : (
    <div className="dashboard-grid">
      {panels.map((p) => (
        <Panel
          key={p.id}
          panel={p}
          variables={variableValues}
          range={range}
          editing={editing && !wall.active}
          onEdit={(panel) => setEditPanel(panel)}
          onDelete={handleDeletePanel}
        />
      ))}
    </div>
  );

  if (wall.active) {
    return (
      <WallFrame title={dashboard.name} wall={wall}>
        {grid ?? <p className="text-muted">This dashboard has no panels.</p>}
      </WallFrame>
    );
  }

  return (
    <>
      <PageHeader title={dashboard.name}>
        <DashboardSwitcher current={dashboardId} />
        <VariablesBar
          variables={variables}
          values={variableValues}
          onChange={setPicked}
          groups={groupsQuery.data ?? []}
        />
        {editing && (
          <>
            <button type="button" className="btn btn-primary" onClick={() => setShowAddPanel(true)}>
              + Add Panel
            </button>
            <DeleteButton size="md" label="Delete Dashboard" onClick={handleDeleteDashboard} />
          </>
        )}
        <button type="button" className="btn btn-secondary" onClick={wall.enter}>
          Wall
        </button>
        <button type="button" className="btn btn-secondary" onClick={handleExport}>
          Export
        </button>
        {canEdit && (
          <>
            <button type="button" className="btn btn-secondary" onClick={() => setShowShare(true)}>
              Share
            </button>
            <button
              type="button"
              className={editing ? 'btn btn-primary' : 'btn btn-secondary'}
              onClick={() => setEditMode((v) => !v)}
            >
              {editing ? 'Done' : 'Edit'}
            </button>
          </>
        )}
      </PageHeader>
      {note && <p className="text-muted">{note}</p>}

      {panels.length === 0 ? (
        <div className="empty-state" style={{ padding: '3rem 1rem' }}>
          <svg
            width="64"
            height="64"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth={1}
            strokeLinecap="round"
            strokeLinejoin="round"
            style={{ opacity: 0.3 }}
          >
            <rect x="3" y="3" width="18" height="18" rx="2" ry="2" />
            <line x1="3" y1="9" x2="21" y2="9" />
            <line x1="9" y1="21" x2="9" y2="9" />
          </svg>
          <h3>No Panels Yet</h3>
          <p style={{ color: 'var(--text-muted)', marginBottom: '1rem' }}>
            {canEdit ? (
              <>
                Click <strong>Edit</strong> then <strong>+ Add Panel</strong> to get started.
              </>
            ) : (
              'Its owner has not added a panel.'
            )}
          </p>
        </div>
      ) : (
        grid
      )}

      {dashboardId != null && canEdit && (
        <>
          {/* Mounted only while open, so each opening starts from the saved sharing. */}
          {showShare && <ShareDashboardModal dashboard={dashboard} onClose={() => setShowShare(false)} />}
          <PanelModal
            isOpen={showAddPanel}
            onClose={() => setShowAddPanel(false)}
            dashboardId={dashboardId}
          />
          <PanelModal
            isOpen={editPanel != null}
            onClose={() => setEditPanel(null)}
            dashboardId={dashboardId}
            panel={editPanel}
          />
        </>
      )}
    </>
  );
}

interface VariablesBarProps {
  variables: DashboardVariable[];
  values: Record<string, string>;
  onChange: (values: Record<string, string>) => void;
  groups: InventoryGroupFull[];
}

function VariablesBar({ variables, values, onChange, groups }: VariablesBarProps) {
  if (!variables.length) return null;

  return (
    <div className="dashboard-variables">
      {variables.map((v) => {
        const value = values[v.name] ?? '*';
        const set = (next: string) => onChange({ ...values, [v.name]: next });

        if (v.type === 'group') {
          return (
            <select
              key={v.name}
              className="form-select"
              aria-label="Filter by group"
              value={value}
              onChange={(e) => set(e.target.value)}
            >
              <option value="*">All Groups</option>
              {groups.map((g) => (
                <option key={g.id} value={String(g.id)}>
                  {groupLabel(g)}
                </option>
              ))}
            </select>
          );
        }
        if (v.type === 'host') {
          return (
            <select
              key={v.name}
              className="form-select"
              aria-label="Filter by host"
              value={value}
              onChange={(e) => set(e.target.value)}
            >
              <option value="*">All Hosts</option>
              {groups.flatMap((g) =>
                (g.hosts ?? []).map((h) => (
                  <option key={`${g.id}-${h.id}`} value={String(h.id)}>
                    {h.hostname} ({groupLabel(g)})
                  </option>
                )),
              )}
            </select>
          );
        }
        return null;
      })}
    </div>
  );
}
