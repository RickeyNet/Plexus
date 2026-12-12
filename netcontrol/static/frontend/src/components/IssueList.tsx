// The rows of what is wrong right now: one row per issue that says what is
// wrong, names what is affected (each a link to its detail: the device page,
// the alert, the integration entity) and why, and goes to where the list is.
// The Dashboard's Needs attention card and the Right now summary of
// Monitoring > Alerts list their issues (pages/Dashboard/criticalIssues.ts)
// with it, so a row looks and behaves the same on both.

import { Fragment, type ReactNode } from 'react';
import { Link } from 'react-router';

import { type Issue, issueReason, issueShown, issueTooltip } from '@/pages/Dashboard/criticalIssues';

export function IssueList({ issues }: { issues: readonly Issue[] }) {
  return (
    <ul className="dashboard-issues-list">
      {issues.map((issue) => (
        <li key={issue.key}>
          <IssueRow issue={issue} />
        </li>
      ))}
    </ul>
  );
}

function IssueRow({ issue }: { issue: Issue }) {
  const { items, more } = issueShown(issue);
  const why = issueReason(issue);
  return (
    // The row lists every item it has, with why, in its tooltip.
    <div className={`dashboard-issue dashboard-issue-${issue.severity}`} title={issueTooltip(issue) || undefined}>
      <span className="dashboard-issue-dot" aria-hidden="true" />
      {/* The count opens what it counts (rule 5). */}
      <IssueTarget issue={issue} className="dashboard-issue-count">
        <span className="dashboard-issue-label">
          <strong>{issue.count}</strong> {issue.label}
        </span>
      </IssueTarget>
      <span className="dashboard-issue-detail text-muted">
        {items.map((item, i) => (
          <Fragment key={`${i}:${item.text}`}>
            {i > 0 && ', '}
            {item.to ? (
              <Link to={item.to} className="dashboard-issue-item">
                {item.text}
              </Link>
            ) : (
              item.text
            )}
          </Fragment>
        ))}
        {more > 0 && ` and ${more} more`}
        {why && <span className="dashboard-issue-why">{why}</span>}
      </span>
      <IssueTarget issue={issue} className="dashboard-issue-action">
        {issue.action} →
      </IssueTarget>
    </div>
  );
}

/** The row's target: a link, or a button that scrolls to a panel of this page. */
function IssueTarget({ issue, className, children }: { issue: Issue; className: string; children: ReactNode }) {
  const { target } = issue;
  if (typeof target === 'string') {
    return (
      <button type="button" className={`btn-link ${className}`} onClick={() => scrollToAnchor(target)}>
        {children}
      </button>
    );
  }
  return (
    <Link to={target.to} className={className}>
      {children}
    </Link>
  );
}

/** A target that is an anchor of the page the list is on. */
function scrollToAnchor(id: string) {
  document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}
