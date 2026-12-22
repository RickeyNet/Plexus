import { Badge } from '@/components/Badge';
import { EmptyState } from '@/components/EmptyState';
import { clickableProps } from '@/lib/clickable';
import type { GeoSiteSummary } from '@/api/floorPlan';
import type { Tone } from '@/lib/severity';
import { useDetailParam } from '@/lib/useLinkedParam';

import { SiteFlaggedModal } from './SiteFlaggedModal';
import { mapView, placeSites, siteCounts, siteState } from './siteGeography';
import { WORLD_PATH } from './worldOutline';

const TONE_COLOR: Record<Tone, string> = {
  success: 'var(--success)',
  warning: 'var(--warning)',
  danger: 'var(--danger)',
  info: 'var(--info)',
  primary: 'var(--primary)',
  neutral: 'var(--text-muted)',
};

/** The site whose flagged devices are open, so Back from a device returns to them. */
const SITE_PARAM = 'site';

function parseSiteId(value: string | null): number | null {
  const id = Number(value);
  return Number.isInteger(id) && id > 0 ? id : null;
}

/**
 * Sites on a world map in the color of their health, with the same sites
 * listed below. A marker or a listed name opens the site's flagged devices.
 */
export function SiteMap({ sites }: { sites: readonly GeoSiteSummary[] }) {
  const detail = useDetailParam(SITE_PARAM, parseSiteId);
  if (sites.length === 0) {
    return <EmptyState message="No sites yet" description="Add a site with a latitude and longitude to see it on the map." />;
  }
  const { located, unlocated } = placeSites(sites);
  const view = mapView(located);
  const radius = view.width / 110;

  return (
    <div className="stack">
      {located.length === 0 ? (
        <EmptyState
          compact
          message="No site has a location yet"
          description="A site shows on the map once it has both a latitude and a longitude."
        />
      ) : (
        <svg
          viewBox={`${view.x} ${view.y} ${view.width} ${view.height}`}
          role="group"
          aria-label={`Map of ${located.length} site${located.length === 1 ? '' : 's'}`}
          style={{
            width: '100%',
            maxHeight: '65vh',
            background: 'var(--bg)',
            border: '1px solid var(--border)',
            borderRadius: '0.5rem',
          }}
        >
          <path
            d={WORLD_PATH}
            style={{ fill: 'var(--card-bg)', stroke: 'var(--text-muted)', strokeWidth: 1 }}
            vectorEffect="non-scaling-stroke"
          />
          {/* Drawn best first, so a troubled site lies over a healthy one at the same place. */}
          {[...located].reverse().map(({ site, x, y }) => {
            const state = siteState(site);
            const counts = siteCounts(site);
            return (
              <g
                key={site.id}
                data-site={site.id}
                aria-label={`Flagged devices of ${site.name}: ${state.label}`}
                style={{ cursor: 'pointer' }}
                {...clickableProps(() => detail.open(site.id))}
              >
                <title>{`${site.name}: ${state.label}${counts ? ` (${counts})` : ''}`}</title>
                <circle
                  cx={x}
                  cy={y}
                  r={radius}
                  style={{ fill: TONE_COLOR[state.tone], stroke: 'var(--card-bg)', strokeWidth: 2 }}
                  vectorEffect="non-scaling-stroke"
                />
                <text x={x + radius * 1.4} y={y + radius * 0.6} style={{ fill: 'var(--text)', fontSize: radius * 1.9 }}>
                  {site.name}
                </text>
              </g>
            );
          })}
        </svg>
      )}
      <SiteList title="On the map" sites={located.map((l) => l.site)} onOpen={detail.open} />
      <SiteList
        title="Not on the map"
        note="These sites have no latitude and longitude."
        sites={unlocated}
        onOpen={detail.open}
      />
      {detail.value != null && <SiteFlaggedModal key={detail.value} siteId={detail.value} onClose={detail.close} />}
    </div>
  );
}

function SiteList({
  title,
  note,
  sites,
  onOpen,
}: {
  title: string;
  note?: string;
  sites: readonly GeoSiteSummary[];
  onOpen: (siteId: number) => void;
}) {
  if (sites.length === 0) return null;
  return (
    <section className="card" aria-label={title}>
      <h3>{title}</h3>
      {note && <p className="text-muted">{note}</p>}
      <ul style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {sites.map((site) => {
          const state = siteState(site);
          const counts = siteCounts(site);
          return (
            <li key={site.id} style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', padding: '0.2rem 0' }}>
              <Badge tone={state.tone} size="sm">{state.label}</Badge>
              <button
                type="button"
                className="btn-link"
                aria-label={`Flagged devices of ${site.name}`}
                onClick={() => onOpen(site.id)}
              >
                {site.name}
              </button>
              {counts && <span className="text-muted">{counts}</span>}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
