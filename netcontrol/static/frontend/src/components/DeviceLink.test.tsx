// The one link to a device page, rendered without a DOM; invented names.
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';

import { DeviceLink } from './DeviceLink';

const html = (node: ReactNode) => renderToStaticMarkup(<MemoryRouter>{node}</MemoryRouter>);

describe('DeviceLink', () => {
  it("links the device's name to its page", () => {
    const out = html(<DeviceLink hostId={7} name="edge-rtr-02" address="198.51.100.2" />);
    expect(out).toBe('<a href="/devices/7" data-discover="true">edge-rtr-02</a>');
  });

  it('opens a tab and falls back to the address, never "Host #"', () => {
    const out = html(<DeviceLink hostId={7} address="198.51.100.2" tab="timeline" />);
    expect(out).toBe('<a href="/devices/7/timeline" data-discover="true">198.51.100.2</a>');
    expect(html(<DeviceLink hostId={7} />)).not.toContain('Host #');
  });

  it('renders the name unlinked without a host id', () => {
    expect(html(<DeviceLink hostId={null} name="gone-sw" />)).toBe('<span>gone-sw</span>');
  });

  it('keeps button text and names its target', () => {
    const out = html(
      <DeviceLink hostId={4} className="btn" title="Open edge-rtr-02">
        Open device page
      </DeviceLink>,
    );
    expect(out).toContain('href="/devices/4"');
    expect(out).toContain('class="btn"');
    expect(out).toContain('aria-label="Open edge-rtr-02"');
    expect(out).toContain('>Open device page</a>');
  });
});
