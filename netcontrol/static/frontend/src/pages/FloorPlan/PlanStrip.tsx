// The plan strip of the Floor Plans page, between the toolbar and the canvas:
// one tab per plan of the floor (the main plan marked "Main") and the actions
// on the open plan: Rename, Replace Image, Make Main, Delete Plan.
import type { GeoFloorPlan } from '@/api/floorPlan';
import { TabBar } from '@/components/TabBar';

export function PlanStrip({
  plans,
  active,
  onSelect,
  onRename,
  onReplaceImage,
  onMakeMain,
  onDelete,
}: {
  plans: readonly GeoFloorPlan[];
  active: GeoFloorPlan;
  onSelect: (planId: number) => void;
  onRename: () => void;
  onReplaceImage: () => void;
  onMakeMain: () => void;
  onDelete: () => void;
}) {
  return (
    <div className="stack" style={{ padding: '0.5rem 0.75rem', borderBottom: '1px solid var(--border)' }}>
      <TabBar
        size="sm"
        aria-label="Plans of this floor"
        tabs={plans.map((p) => ({
          key: String(p.id),
          label: (
            <span
              style={{
                display: 'inline-block',
                maxWidth: '14rem',
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                verticalAlign: 'bottom',
              }}
            >
              {p.name}
            </span>
          ),
          title: p.is_main ? `${p.name} (main plan)` : p.name,
          badge: p.is_main ? 'Main' : undefined,
        }))}
        active={String(active.id)}
        onChange={(key) => onSelect(Number(key))}
        trailing={
          <>
            <button
              type="button"
              className="btn btn-sm btn-secondary"
              aria-label={`Rename plan ${active.name}`}
              onClick={onRename}
            >
              Rename
            </button>
            <button
              type="button"
              className="btn btn-sm btn-secondary"
              aria-label={`Replace Image of plan ${active.name}`}
              onClick={onReplaceImage}
            >
              Replace Image
            </button>
            {!active.is_main && (
              <button
                type="button"
                className="btn btn-sm btn-secondary"
                aria-label={`Make Main: plan ${active.name}`}
                onClick={onMakeMain}
              >
                Make Main
              </button>
            )}
            <button
              type="button"
              className="btn btn-sm btn-danger"
              aria-label={`Delete Plan ${active.name}`}
              onClick={onDelete}
            >
              Delete Plan
            </button>
          </>
        }
      />
    </div>
  );
}
