import { useEffect, useRef } from 'react';

/**
 * True while the component is mounted. A request started from a modal keeps
 * running after the modal is closed; check this after each await so the
 * result does not close another modal or pop a dialog over another page.
 */
export function useMountedRef(): { readonly current: boolean } {
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  return mounted;
}
