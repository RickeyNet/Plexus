import { useEffect, useState } from 'react';

/**
 * Whole seconds since `active` last turned true, ticking once a second; 0
 * while it is false. For an elapsed outage or a countdown to an action.
 */
export function useSecondsSince(active: boolean): number {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    if (!active) return;
    const start = Date.now();
    const timer = window.setInterval(() => {
      setSeconds(Math.floor((Date.now() - start) / 1000));
    }, 1000);
    return () => {
      window.clearInterval(timer);
      setSeconds(0);
    };
  }, [active]);
  return active ? seconds : 0;
}
