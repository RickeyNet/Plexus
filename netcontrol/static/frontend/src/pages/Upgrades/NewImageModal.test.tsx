import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { expect, it, vi } from 'vitest';

import { NewImageModal } from './NewImageModal';

vi.mock('@/api/upgrades', () => ({ useUploadUpgradeImage: () => ({ reset: vi.fn(), isPending: false }) }));
vi.mock('@/components/Modal', () => ({ Modal: ({ children }: { children: ReactNode }) => <div>{children}</div> }));

it('lets every image kind the server takes be picked, the .tar of a Cisco IOS stack included', () => {
  const html = renderToStaticMarkup(<NewImageModal isOpen onClose={() => {}} />);
  const accept = /accept="([^"]*)"/.exec(html)?.[1].split(',');
  expect(accept).toEqual(expect.arrayContaining(['.bin', '.tar', '.enc', '.zip']));
});
