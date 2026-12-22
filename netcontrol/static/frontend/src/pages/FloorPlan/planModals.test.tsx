// The plan dialogs of the Floor Plans page: several images at once, the list
// of files that failed, rename and replace image.
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import type { GeoFloorPlan } from '@/api/floorPlan';
import { buttonAttrs, expectFormWiring } from '@/components/modalFormTesting';

import { RenamePlanModal, ReplacePlanImageModal, UploadFailures, UploadFloorPlansModal } from './planModals';

// The real Modal portals into document.body; render it in place.
vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children, footer }: { title: string; children: ReactNode; footer?: ReactNode }) => (
    <div role="dialog">
      <h2>{title}</h2>
      {children}
      <div className="modal-footer">{footer}</div>
    </div>
  ),
}));

function render(node: ReactNode): string {
  return renderToStaticMarkup(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>);
}

const DOCK: GeoFloorPlan = {
  id: 8,
  floor_id: 3,
  name: 'Dock',
  image_filename: 'plan_8.png',
  sort_order: 1,
  is_main: false,
  created_at: '2026-12-01T10:00:00',
  updated_at: '2026-12-01T10:00:00',
};

describe('UploadFloorPlansModal', () => {
  it('takes several images under a visible label and says what each becomes', () => {
    const html = render(<UploadFloorPlansModal floorId={3} onClose={() => {}} onUploaded={() => {}} />);
    expect(html).toContain('<h2>Upload Floor Plans</h2>');
    const input = /<input ([^>]*type="file"[^>]*)>/.exec(html)?.[1] ?? '';
    expect(input).toContain('multiple=""');
    expect(input).toContain('accept="image/jpeg,image/png,image/gif,image/webp,image/svg+xml"');
    const inputId = /id="([^"]+)"/.exec(input)?.[1];
    expect(html).toContain(`<label class="form-label" for="${inputId}">Image files</label>`);
    expect(html).toContain('Each image becomes a plan of this floor');
    expect(html).toContain('JPEG, PNG, GIF, WebP or SVG, 20 MB each.');
  });

  it('keeps Upload off until a file is chosen', () => {
    const html = render(<UploadFloorPlansModal floorId={3} onClose={() => {}} onUploaded={() => {}} />);
    expect(buttonAttrs(html, 'Upload')).toContain('disabled=""');
    expect(buttonAttrs(html, 'Cancel')).not.toContain('disabled');
  });
});

describe('UploadFailures', () => {
  it('lists each failed file with its message and counts the files kept', () => {
    const html = renderToStaticMarkup(
      <UploadFailures
        added={2}
        failed={[
          { name: 'notes.txt', message: 'Unsupported image type.' },
          { name: 'scan.png', message: 'Image is larger than 20 MB.' },
        ]}
      />,
    );
    expect(html).toContain('2 files were not uploaded');
    expect(html).toContain('<li><strong>notes.txt</strong>: Unsupported image type.</li>');
    expect(html).toContain('<li><strong>scan.png</strong>: Image is larger than 20 MB.</li>');
    expect(html).toContain('2 other files were added as plans of this floor.');
  });

  it('says nothing was kept when every file failed', () => {
    const html = renderToStaticMarkup(<UploadFailures added={0} failed={[{ name: 'scan.png', message: 'Too large.' }]} />);
    expect(html).toContain('1 file was not uploaded');
    expect(html).not.toContain('added as plans');
  });
});

describe('RenamePlanModal', () => {
  it('edits the name under a visible label and submits through a form', () => {
    const html = render(<RenamePlanModal floorId={3} plan={DOCK} onClose={() => {}} />);
    expectFormWiring(html, 'Rename');
    expect(html).toContain('>Plan name</label>');
    expect(html).toContain('value="Dock"');
  });
});

describe('ReplacePlanImageModal', () => {
  it('replaces one image and says the pins stay', () => {
    const html = render(<ReplacePlanImageModal floorId={3} plan={DOCK} onClose={() => {}} />);
    expect(html).toContain('<h2>Replace Image of Dock</h2>');
    expect(html).toContain('device pins stay where they are');
    const input = /<input ([^>]*type="file"[^>]*)>/.exec(html)?.[1] ?? '';
    expect(input).not.toContain('multiple');
    expect(buttonAttrs(html, 'Replace Image')).toContain('disabled=""');
  });
});
