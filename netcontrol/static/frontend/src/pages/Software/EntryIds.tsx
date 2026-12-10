import { cveUrl } from '@/lib/cve';

import { bugSearchUrl, idsToShow, listedCves } from './helpers';

interface IdLinksProps {
  /** Before the IDs: the word for one of them, and for several. */
  label?: readonly [one: string, several: string];
  ids: readonly string[] | null | undefined;
  max: number;
  /** The page's search: the IDs it names come first. */
  search: string;
  /** Where an ID links to, '' for no link. */
  href: (id: string) => string;
  linkTitle: string;
}

/** IDs of a row on one line, each a link: the first `max`, then `+N`. */
function IdLinks({ label, ids, max, search, href, linkTitle }: IdLinksProps) {
  const { shown, rest } = idsToShow(ids, max, search);
  if (shown.length === 0) return null;
  const several = shown.length + rest.length > 1;
  return (
    <div className="text-muted" style={{ fontSize: '0.82em', marginTop: '0.2rem', wordBreak: 'break-word' }}>
      {label ? `${label[several ? 1 : 0]} ` : ''}
      {shown.map((id, i) => (
        <span key={id}>
          {i > 0 ? ', ' : ''}
          {href(id) ? (
            <a href={href(id)} target="_blank" rel="noreferrer" title={linkTitle}>
              {id}
            </a>
          ) : (
            id
          )}
        </span>
      ))}
      {rest.length > 0 && <span title={rest.join(', ')}>{` +${rest.length}`}</span>}
    </div>
  );
}

interface BugIdLinksProps {
  ids: readonly string[] | undefined;
  max: number;
  search: string;
}

/** A row's Cisco bug IDs, each a link to the Bug Search Tool. */
export function BugIdLinks({ ids, max, search }: BugIdLinksProps) {
  return (
    <IdLinks
      label={['Bug', 'Bugs']}
      ids={ids}
      max={max}
      search={search}
      href={bugSearchUrl}
      linkTitle="Open in the Cisco Bug Search Tool"
    />
  );
}

interface CveLinksProps {
  /** An advisory or an alert. */
  item: { advisory_id: string; cves?: readonly string[] | null };
  max: number;
  search: string;
}

/** A row's CVEs, each a link to its record; the one that is the row's own ID is left out. */
export function CveLinks({ item, max, search }: CveLinksProps) {
  return <IdLinks ids={listedCves(item)} max={max} search={search} href={cveUrl} linkTitle="Open the CVE record" />;
}
