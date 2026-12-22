import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { PublicUrlSection } from './PublicUrlSection';

const state = vi.hoisted(() => ({ query: null as unknown, update: null as unknown }));

vi.mock('@/api/settings', () => ({
  usePublicUrl: () => state.query,
  useUpdatePublicUrl: () => state.update,
}));

const idle = { isPending: false, isError: false, error: null, mutate: () => {}, reset: () => {} };

const render = () =>
  renderToStaticMarkup(
    <MemoryRouter>
      <PublicUrlSection />
    </MemoryRouter>,
  );

describe('PublicUrlSection', () => {
  beforeEach(() => {
    state.query = { data: { base_url: 'https://plexus.example.com' }, isError: false };
    state.update = idle;
  });

  it('shows the stored address with its help line and guide link', () => {
    const html = render();
    expect(html).toContain('Links in alerts');
    expect(html).toContain('value="https://plexus.example.com"');
    expect(html).toContain('Used to build links in alert emails and chat messages. Leave empty to send in-app paths.');
    expect(html).toContain('href="/help/Alert-Notification-Channels#public-base-url"');
    expect(html).not.toContain('aria-invalid');
    // Nothing changed yet: Save is disabled.
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Save<\/button>/);
  });

  it('shows an empty field with an example when unset', () => {
    state.query = { data: { base_url: '' }, isError: false };
    const html = render();
    expect(html).toContain('value=""');
    expect(html).toContain('placeholder="https://plexus.example.com"');
  });

  it("shows the server's refusal under the field", () => {
    state.update = {
      ...idle,
      isError: true,
      error: new Error('The public base URL must not contain a user name or password'),
    };
    const html = render();
    expect(html).toContain('aria-invalid="true"');
    expect(html).toMatch(
      /class="form-error" role="alert">The public base URL must not contain a user name or password<\/div>/,
    );
  });

  it('shows a load error, then loading', () => {
    state.query = { data: undefined, isError: true, error: new Error('403 Admin access required'), refetch: () => {} };
    expect(render()).toContain('public base URL');
    state.query = { data: undefined, isError: false };
    expect(render()).toContain('Loading');
  });
});
