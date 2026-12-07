import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { isLabImageEntry, labImageEntries, validateLabImageEntries } from './labImages';
import { LabImagesTab } from './LabImagesTab';

const state = vi.hoisted(() => ({ query: null as unknown }));

vi.mock('@/api/settings', () => ({
  useLabImageAllowlist: () => state.query,
  useUpdateLabImageAllowlist: () => ({ isPending: false, mutate: () => {} }),
}));

describe('lab image allowlist helpers', () => {
  it('trims the typed entries and drops blanks and repeats', () => {
    expect(labImageEntries([' frrouting/frr ', '', 'frrouting/frr', 'registry.example.com/lab/'])).toEqual([
      'frrouting/frr',
      'registry.example.com/lab/',
    ]);
  });

  it('accepts what the server accepts', () => {
    for (const entry of [
      'ceos',
      'frrouting/frr:9.1.0',
      'registry.example.com/lab/frr',
      'registry.example.com/',
      'ceos=registry.example.com/arista/ceos:4.30',
      'vr-csr,vr-vmx=registry.example.com/vrnetlab/',
    ]) {
      expect(isLabImageEntry(entry), entry).toBe(true);
    }
  });

  it('refuses what the server refuses', () => {
    // The server's entry pattern has no room for a registry port.
    for (const entry of [
      'registry.example.com:5000/lab/frr',
      '-frr',
      'registry.example.com//lab',
      'lab/../frr',
      'frr:',
      'frr:1:2',
      'frr@sha256:abc',
      'a b',
      '=frr',
      'ceos,=frr',
      'CEOS=frr',
      'ceos=vr-csr=frr',
    ]) {
      expect(isLabImageEntry(entry), entry).toBe(false);
    }
  });

  it('names the first invalid entry, and the entry limit', () => {
    expect(validateLabImageEntries(['frrouting/frr', 'lab/../x'])).toContain('"lab/../x" is not an image reference');
    expect(validateLabImageEntries(['frrouting/frr', ''])).toBeNull();
    const many = Array.from({ length: 201 }, (_, i) => `registry.example.com/lab/node${i}`);
    expect(validateLabImageEntries(many)).toContain('At most 200 entries');
  });
});

describe('LabImagesTab', () => {
  beforeEach(() => {
    state.query = { data: { entries: ['frrouting/frr:9.1.0', 'registry.example.com/lab/'] }, isError: false };
  });

  const render = () => renderToStaticMarkup(<MemoryRouter><LabImagesTab /></MemoryRouter>);

  it('shows the saved entries one per line', () => {
    const html = render();
    expect(html).toContain('frrouting/frr:9.1.0\nregistry.example.com/lab/</textarea>');
    expect(html).toContain('Save Allowlist');
    expect(html).not.toContain('only admins can deploy');
  });

  it('says only admins can deploy while the list is empty', () => {
    state.query = { data: { entries: [] }, isError: false };
    expect(render()).toContain('only admins can deploy live devices and topologies');
  });

  it('shows a load error', () => {
    state.query = { data: undefined, isError: true, error: new Error('500 Internal Server Error'), refetch: () => {} };
    expect(render()).toContain('lab image allowlist');
  });
});
