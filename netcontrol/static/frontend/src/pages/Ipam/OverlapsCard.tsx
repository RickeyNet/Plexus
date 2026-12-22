import type { IpamCloudRange, IpamOverlap, IpamOverlapSide, IpamRangeGroup } from '@/api/ipam';
import { Disclosure } from '@/components/Disclosure';
import { cloudProviderTerms } from '@/lib/cloudProviderTerms';
import { formatCount } from '@/lib/formatCount';

import {
  cloudRangesOfSubnet,
  cloudRangeText,
  cloudSubnetUse,
  OVERLAP_KIND_LABELS,
  overlapKindBadge,
  overlapsOfSubnet,
  pairExplanation,
  pairKind,
  providerLabel,
  rangeGroupExplanation,
  rangeGroupsOfSubnet,
  reachSplit,
  sideReachText,
} from './helpers';

interface OverlapsCardProps {
  overlaps: IpamOverlap[];
  groups: IpamRangeGroup[];
  /** Site ranges inside a VPC or VNet that are not findings (the overview's `cloud_ranges`). */
  cloudRanges?: IpamCloudRange[];
  /** Findings: range groups that are not shared local, and nested pairs. */
  total: number;
  vpnTotal: number;
  shadowedTotal: number;
  includeTopology: boolean;
  /** Only the range group, pairs and cloud ranges of this subnet (its overlap or reach badge was clicked). */
  subnet: string | null;
  onShowAll: () => void;
}

const OVERLAP_KIND_TITLES: Record<IpamRangeGroup['kind'], string> = {
  vpn_conflict: 'Advertised into the VPN at two or more sites: traffic for it reaches only one of them',
  shadowed: 'Advertised into the VPN at one site and kept local at another',
  overlap: 'Two owners hold these addresses and whether one advertises them into the VPN is not known',
  shared_local: 'Kept local at every site that holds it: template reuse, not a finding',
};

const FINDING_ROW_STYLE = { padding: '0.8rem 0', borderBottom: '1px solid var(--border)' } as const;
const FINDING_HEAD_STYLE = {
  display: 'flex',
  justifyContent: 'space-between',
  gap: '0.75rem',
  alignItems: 'flex-start',
} as const;

/** One holder of a range: its name, site or network, vendor and reach. */
function OverlapSide({ side, showSubnet = true }: { side: IpamOverlapSide; showSubnet?: boolean }) {
  const cloudNetwork = side.provider ? cloudProviderTerms(side.provider).network : 'cloud network';
  const where = side.source === 'cloud' ? cloudNetwork : 'site';
  const reach = sideReachText(side);
  return (
    <div style={{ lineHeight: 1.45 }}>
      {showSubnet && <strong style={{ color: 'var(--text)' }}>{side.subnet} </strong>}
      <span className="text-muted">
        {side.name ? `${side.name} at ` : `${where} `}
        {side.owner || 'unknown'}
        {side.provider ? ` (${providerLabel(side.provider)})` : ''}
        {reach ? ` · ${reach}` : ''}
      </span>
    </div>
  );
}

/** A range several sites or VPCs hold: its kind, reach split and holders. */
function RangeGroupRow({ group, open }: { group: IpamRangeGroup; open: boolean }) {
  const used = cloudSubnetUse(
    group.cloud_subnet,
    group.owners.find((side) => side.source === 'cloud'),
  );
  return (
    <div style={FINDING_ROW_STYLE}>
      <div style={FINDING_HEAD_STYLE}>
        <div style={{ display: 'grid', gap: '0.3rem', minWidth: 0 }}>
          <div>
            <strong style={{ color: 'var(--text)' }}>{group.subnet}</strong>
            <span className="text-muted">
              {' '}
              held by {formatCount(group.owner_count)} · {reachSplit(group.reach_counts)}
            </span>
          </div>
          <div className="text-muted" style={{ fontSize: '0.85em' }}>
            {rangeGroupExplanation(group)}
          </div>
          {used && (
            <div className="text-muted" style={{ fontSize: '0.85em' }}>
              {used}
            </div>
          )}
          <details open={open}>
            <summary style={{ cursor: 'pointer', color: 'var(--text-muted)', fontSize: '0.9em' }}>
              Holders ({formatCount(group.owner_count)})
            </summary>
            <div style={{ display: 'grid', gap: '0.2rem', marginTop: '0.3rem' }}>
              {group.owners.map((side) => (
                <OverlapSide key={side.owner_key || side.owner} side={side} showSubnet={false} />
              ))}
              {group.owners_truncated > 0 && (
                <div className="text-muted">and {formatCount(group.owners_truncated)} more</div>
              )}
            </div>
          </details>
        </div>
        <span className={`badge ${overlapKindBadge(group.kind)}`} title={OVERLAP_KIND_TITLES[group.kind]}>
          {OVERLAP_KIND_LABELS[group.kind]}
        </span>
      </div>
    </div>
  );
}

/** A range inside another owner's range. */
function OverlapPairRow({ pair }: { pair: IpamOverlap }) {
  const kind = pairKind(pair);
  const used = cloudSubnetUse(pair.cloud_subnet, pair.a.source === 'cloud' ? pair.a : undefined);
  return (
    <div style={FINDING_ROW_STYLE}>
      <div style={FINDING_HEAD_STYLE}>
        <div style={{ display: 'grid', gap: '0.3rem', minWidth: 0 }}>
          <OverlapSide side={pair.a} />
          <div className="text-muted" style={{ fontSize: '0.85em' }}>
            {pair.relation === 'same' ? 'is the same range as' : 'contains'}
          </div>
          <OverlapSide side={pair.b} />
          <div className="text-muted" style={{ fontSize: '0.85em' }}>
            {pairExplanation(pair)}
          </div>
          {used && (
            <div className="text-muted" style={{ fontSize: '0.85em' }}>
              {used}
            </div>
          )}
        </div>
        <span className={`badge ${overlapKindBadge(kind)}`} title={OVERLAP_KIND_TITLES[kind]}>
          {OVERLAP_KIND_LABELS[kind]}
        </span>
      </div>
    </div>
  );
}

/** A site's range inside a VPC or VNet that is not a finding, on one line. */
function CloudRangeRow({ entry }: { entry: IpamCloudRange }) {
  return (
    <div style={{ lineHeight: 1.45 }}>
      <strong style={{ color: 'var(--text)' }}>{entry.site.subnet}</strong>{' '}
      <span className="text-muted">{cloudRangeText(entry)}</span>
    </div>
  );
}

/** The Overlapping Ranges panel of the IPAM page: range groups, nested ranges, shared local ranges and the site ranges inside cloud networks. */
export function OverlapsCard({
  overlaps,
  groups,
  cloudRanges = [],
  total,
  vpnTotal,
  shadowedTotal,
  includeTopology,
  subnet,
  onShowAll,
}: OverlapsCardProps) {
  const shownGroups = rangeGroupsOfSubnet(groups, subnet);
  const findingGroups = shownGroups.filter((group) => group.kind !== 'shared_local');
  const sharedGroups = shownGroups.filter((group) => group.kind === 'shared_local');
  const sharedTotal = groups.filter((group) => group.kind === 'shared_local').length;
  const shownPairs = overlapsOfSubnet(overlaps, subnet);
  const shownCloud = cloudRangesOfSubnet(cloudRanges, subnet);
  const shownFindings = findingGroups.length + shownPairs.length;
  // The range groups are all listed; only the nested pairs are capped.
  const pairTotal = total - groups.filter((group) => group.kind !== 'shared_local').length;
  return (
    <div className="card">
      <h3 style={{ margin: '0 0 0.75rem' }}>Overlapping Ranges</h3>
      {subnet && (
        <div className="text-muted" style={{ fontSize: '0.9em', marginBottom: '0.5rem' }}>
          {shownFindings} finding{shownFindings === 1 ? '' : 's'} with{' '}
          <strong style={{ color: 'var(--text)' }}>{subnet}</strong>{' '}
          <button type="button" className="btn-link" onClick={onShowAll}>
            Show all
          </button>
        </div>
      )}
      {groups.length === 0 && overlaps.length === 0 && cloudRanges.length === 0 ? (
        <p className="text-muted" style={{ margin: 0 }}>
          {includeTopology
            ? 'No range is held by two sites or cloud networks.'
            : 'Topology subnets are excluded; include them to check sites against each other.'}
        </p>
      ) : (
        <>
          {!subnet && (
            <div className="text-muted" style={{ fontSize: '0.9em', marginBottom: '0.5rem' }}>
              {total === 0
                ? sharedTotal > 0
                  ? 'No range conflicts: every range several sites hold stays local at each.'
                  : 'No range conflicts.'
                : `${formatCount(total)} finding${total === 1 ? '' : 's'}`}
              {vpnTotal > 0 ? `, ${formatCount(vpnTotal)} VPN conflict${vpnTotal === 1 ? '' : 's'}` : ''}
              {shadowedTotal > 0 ? `, ${formatCount(shadowedTotal)} shadowed` : ''}
              {pairTotal > overlaps.length ? ` (first ${formatCount(overlaps.length)} nested ranges shown)` : ''}
            </div>
          )}
          {findingGroups.map((group) => (
            <RangeGroupRow key={`${group.subnet}|${subnet ?? ''}`} group={group} open={subnet !== null} />
          ))}
          {shownPairs.map((pair, i) => (
            <OverlapPairRow
              key={`${pair.a.subnet}-${pair.a.owner_key ?? pair.a.owner}-${pair.b.subnet}-${pair.b.owner_key ?? pair.b.owner}-${i}`}
              pair={pair}
            />
          ))}
          {sharedGroups.length > 0 && (
            <div style={{ marginTop: '0.75rem' }}>
              <Disclosure
                key={subnet ?? ''}
                defaultOpen={subnet !== null}
                title={`Shared local ranges (${formatCount(subnet ? sharedGroups.length : sharedTotal)})`}
                badge={<span className="badge badge-secondary">Not a finding</span>}
                summary="The same range kept local at each site that holds it: the expected reuse of a site template."
              >
                {sharedGroups.map((group) => (
                  <RangeGroupRow key={`${group.subnet}|${subnet ?? ''}`} group={group} open={subnet !== null} />
                ))}
              </Disclosure>
            </div>
          )}
          {shownCloud.length > 0 && (
            <div style={{ marginTop: '0.75rem' }}>
              <Disclosure
                key={subnet ?? ''}
                defaultOpen={subnet !== null}
                title={`Ranges inside cloud networks (${formatCount(shownCloud.length)})`}
                badge={<span className="badge badge-secondary">Not a finding</span>}
                summary="A site's range inside a VPC or VNet: the site sits in the network, or no subnet of it uses these addresses."
              >
                <div style={{ display: 'grid', gap: '0.3rem' }}>
                  {shownCloud.map((entry) => (
                    <CloudRangeRow
                      key={`${entry.site.owner_key ?? entry.site.owner}|${entry.site.subnet}|${entry.network.owner_key ?? entry.network.owner}|${entry.network.subnet}`}
                      entry={entry}
                    />
                  ))}
                </div>
              </Disclosure>
            </div>
          )}
        </>
      )}
    </div>
  );
}
