import { useState } from 'react';

import { GuideLink } from '@/components/GuideLink';
import { isHelpDismissed, setHelpDismissed } from '@/lib/helpDismissed';

interface Props {
  pageKey: string;
  title: string;
  text: string;
  /** The Help guide that covers this page, as `Page-Name` or `Page-Name#heading`. */
  guide?: string;
  /**
   * `banner` (default) is the dismissible box above a page's content.
   * `heading` renders the title as the section's own heading with the text
   * under it, for a view that has no other title (a Settings tab); hiding
   * the help keeps the heading and the guide link.
   */
  variant?: 'banner' | 'heading';
}

export function PageHelp({ pageKey, title, text, guide, variant = 'banner' }: Props) {
  const [collapsed, setCollapsed] = useState<boolean>(() => isHelpDismissed(pageKey));

  const [prevPageKey, setPrevPageKey] = useState(pageKey);
  // Re-read the dismissed state from storage when the page key changes.
  if (pageKey !== prevPageKey) {
    setPrevPageKey(pageKey);
    setCollapsed(isHelpDismissed(pageKey));
  }

  function toggle() {
    setCollapsed((prev) => {
      const next = !prev;
      setHelpDismissed(pageKey, next);
      return next;
    });
  }

  if (variant === 'heading') {
    return (
      <div className="page-intro">
        <div className="page-intro-head">
          <h2 className="page-intro-title">{title}</h2>
          <button
            type="button"
            className="page-help-toggle"
            title={collapsed ? 'Show description' : 'Hide description'}
            aria-label={collapsed ? 'Show description' : 'Hide description'}
            aria-expanded={!collapsed}
            onClick={toggle}
          >
            ?
          </button>
          {guide && <GuideLink guide={guide} />}
        </div>
        {!collapsed && <p className="page-intro-text">{text}</p>}
      </div>
    );
  }

  return (
    <div className={`page-help${collapsed ? ' page-help-collapsed' : ''}`}>
      <div className="page-help-content">
        <svg className="page-help-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <circle cx="12" cy="12" r="10" />
          <line x1="12" y1="16" x2="12" y2="12" />
          <line x1="12" y1="8" x2="12.01" y2="8" />
        </svg>
        <div>
          <strong>{title}</strong>
          <span className="page-help-text"> &mdash; {text}</span>
          {guide && (
            <>
              {' '}
              <GuideLink guide={guide} />
            </>
          )}
        </div>
      </div>
      <button
        type="button"
        className="page-help-toggle"
        title={collapsed ? 'Show help' : 'Hide help'}
        onClick={toggle}
        aria-label={collapsed ? 'Show help' : 'Hide help'}
      >
        {collapsed ? '?' : '×'}
      </button>
    </div>
  );
}
