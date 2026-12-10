// The rows of what is wrong right now: one button per issue that names what
// is affected and goes to where the detail is. The Dashboard's Needs
// attention card and the Right now summary of Monitoring > Alerts list their
// issues (pages/Dashboard/criticalIssues.ts) with it, so a row looks and
// behaves the same on both.

import { useNavigate } from 'react-router';

import { type Issue, issueSummary } from '@/pages/Dashboard/criticalIssues';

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
  const navigate = useNavigate();
  const { target } = issue;
  return (
    <button
      type="button"
      className={`dashboard-issue dashboard-issue-${issue.severity}`}
      // The row names the first few; the tooltip lists every one it has.
      title={issue.items.join('\n') || undefined}
      onClick={() => (typeof target === 'string' ? scrollToAnchor(target) : navigate(target.to))}
    >
      <span className="dashboard-issue-dot" aria-hidden="true" />
      <span className="dashboard-issue-label">
        <strong>{issue.count}</strong> {issue.label}
      </span>
      <span className="dashboard-issue-detail text-muted">{issueSummary(issue)}</span>
      <span className="dashboard-issue-action">{issue.action} →</span>
    </button>
  );
}

/** A target that is an anchor of the page the list is on. */
function scrollToAnchor(id: string) {
  document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}
