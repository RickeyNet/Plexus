import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import type { AuthStatus } from '@/api/auth';

import { FeatureGate } from './RequireFeature';

const auth = (over: Partial<AuthStatus>) => ({ authenticated: true, role: 'user', feature_access: [], ...over }) as AuthStatus;
const render = (a: AuthStatus | undefined) =>
  renderToStaticMarkup(
    <FeatureGate feature="dashboard" title="Top lists" auth={a}>
      <p>page body</p>
    </FeatureGate>,
  );

describe('FeatureGate', () => {
  it('shows a no-access message, not the page, without the feature', () => {
    const html = render(auth({}));
    expect(html).toContain('You do not have access to this page');
    expect(html).not.toContain('page body');
  });
  it('shows the page to a user holding the feature', () => {
    expect(render(auth({ feature_access: ['dashboard'] }))).toContain('page body');
  });
  it('shows the page to an admin', () => {
    expect(render(auth({ role: 'admin' }))).toContain('page body');
  });
  it('hides the page when the feature is hidden globally', () => {
    expect(render(auth({ role: 'admin', feature_visibility_hidden: ['dashboard'] }))).toContain('You do not have access');
  });
});
