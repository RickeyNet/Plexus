import type { ReactNode } from 'react';

interface SectionCardProps {
  title: ReactNode;
  /** One or two muted lines under the title: what the section is for. */
  description?: ReactNode;
  /** Buttons for the section ("New role"), on the title line. */
  actions?: ReactNode;
  children: ReactNode;
}

/**
 * Titled group. Inside the Settings card it is a flat section set apart by a
 * hairline; anywhere else it is an inset panel. Never a nested card.
 */
export function SectionCard({ title, description, actions, children }: SectionCardProps) {
  return (
    <section className="card-inset settings-section">
      <div className="section-head">
        <div className="section-head-text">
          <h3 className="section-title">{title}</h3>
          {description && <p className="section-desc">{description}</p>}
        </div>
        {actions && <div className="section-actions">{actions}</div>}
      </div>
      {children}
    </section>
  );
}
