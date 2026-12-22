import { useSyncExternalStore } from 'react';

import { subscribeRootAttribute } from '@/lib/themeColors';

const subscribe = (onChange: () => void) => subscribeRootAttribute('data-ui', onChange);
const isOn = () => document.documentElement.getAttribute('data-ui') === 'next';

/** Whether the new interface is on (applyNewUi in lib/appearance.ts); follows the switch without a reload. */
export function useNewUi(): boolean {
  return useSyncExternalStore(subscribe, isOn, () => false);
}
