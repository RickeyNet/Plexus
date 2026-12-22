import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import { PageHeader } from './PageHeader';

describe('PageHeader', () => {
  it('puts the help between the title and the actions', () => {
    const html = renderToStaticMarkup(
      <PageHeader title="Dashboard" help={<div id="help">?</div>}>
        <button type="button">Refresh</button>
      </PageHeader>,
    );
    const title = html.indexOf('page-title');
    const help = html.indexOf('id="help"');
    const actions = html.indexOf('page-header-actions');
    expect(title).toBeGreaterThan(-1);
    expect(help).toBeGreaterThan(title);
    expect(actions).toBeGreaterThan(help);
  });

  it('draws no help when none is given', () => {
    expect(renderToStaticMarkup(<PageHeader title="Dashboard" />)).not.toContain('help');
  });
});
