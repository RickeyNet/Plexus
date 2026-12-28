import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { expect, it, vi } from 'vitest';

import { NewImageModal } from './NewImageModal';

vi.mock('@/api/upgrades', () => ({ useUploadUpgradeImage: () => ({ reset: vi.fn(), isPending: false }) }));
vi.mock('@/components/Modal', () => ({ Modal: ({ children }: { children: ReactNode }) => <div>{children}</div> }));

it('lets every image kind the server takes be picked, IOS-XR .iso and Cisco IOS stack .tar included', () => {
  const html = renderToStaticMarkup(<NewImageModal isOpen onClose={() => {}} />);
  const accept = /accept="([^"]*)"/.exec(html)?.[1].split(',');
  expect(accept).toEqual(expect.arrayContaining(['.bin', '.iso', '.tar', '.swi', '.enc', '.zip']));
});
