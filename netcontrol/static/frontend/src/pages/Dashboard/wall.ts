import { useCallback, useEffect, useReducer, useRef } from 'react';

/** Seconds a wall shows one dashboard before the next; 0 keeps the one shown. */
export const WALL_ROTATIONS = [0, 15, 30, 60, 120, 300] as const;

export function rotationLabel(seconds: number): string {
  if (seconds === 0) return 'No rotation';
  return seconds < 60 ? `Every ${seconds} s` : `Every ${seconds / 60} min`;
}

/**
 * The dashboard to show after `current` among the ones the account may open
 * (the list the server returned). A current one that is not in the list (deleted,
 * unshared) goes to the first; fewer than two dashboards never rotate.
 */
export function nextWallDashboard(ids: number[], current: number | null): number | null {
  if (ids.length < 2) return null;
  const at = current == null ? -1 : ids.indexOf(current);
  return ids[(at + 1) % ids.length];
}

export interface WallState {
  active: boolean;
  seconds: number;
}

export type WallAction = 'enter' | 'exit' | { rotate: number };

/** Leaving ends the wall but keeps the chosen rotation for the next entry in this visit. */
export function wallReducer(state: WallState, action: WallAction): WallState {
  if (action === 'enter') return { ...state, active: true };
  if (action === 'exit') return state.active ? { ...state, active: false } : state;
  return WALL_ROTATIONS.includes(action.rotate as (typeof WALL_ROTATIONS)[number])
    ? { ...state, seconds: action.rotate }
    : state;
}

interface WallOptions {
  /** Ids of the dashboards the account may open, in list order. */
  ids: number[];
  current: number | null;
  goTo: (id: number) => void;
}

/** Wall mode: full screen where the browser allows it, optional rotation, exit on Esc. */
export function useDashboardWall({ ids, current, goTo }: WallOptions) {
  const [{ active, seconds }, dispatch] = useReducer(wallReducer, { active: false, seconds: 0 });
  const latest = useRef({ ids, current, goTo });
  useEffect(() => {
    latest.current = { ids, current, goTo };
  });

  const enter = useCallback(() => {
    dispatch('enter');
    // Some browsers refuse (no gesture, no support); the page still fills the window.
    document.documentElement.requestFullscreen?.().catch(() => undefined);
  }, []);

  const exit = useCallback(() => {
    dispatch('exit');
    if (document.fullscreenElement) void document.exitFullscreen().catch(() => undefined);
  }, []);

  // Leaving full screen with Esc (the browser takes that key) ends the wall too.
  useEffect(() => {
    if (!active) return;
    const onChange = () => {
      if (!document.fullscreenElement) dispatch('exit');
    };
    document.addEventListener('fullscreenchange', onChange);
    return () => document.removeEventListener('fullscreenchange', onChange);
  }, [active]);

  useEffect(() => {
    if (!active) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      // Esc on the rotation select closes its list (or blurs it): a second Esc leaves.
      if (escapeBelongsToSelect(e)) {
        (e.target as HTMLElement).blur();
        return;
      }
      dispatch('exit');
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [active]);

  useEffect(() => {
    if (!active || seconds <= 0) return;
    const timer = window.setInterval(() => {
      const { ids: list, current: now, goTo: go } = latest.current;
      const next = nextWallDashboard(list, now);
      if (next != null) go(next);
    }, seconds * 1000);
    return () => window.clearInterval(timer);
  }, [active, seconds]);

  const setSeconds = useCallback((rotate: number) => dispatch({ rotate }), []);
  return { active, seconds, setSeconds, enter, exit };
}

/** True when an Esc keydown is aimed at a select (or already handled): it closes the list, not the wall. */
export function escapeBelongsToSelect(e: { target: unknown; defaultPrevented?: boolean }): boolean {
  const tag = (e.target as { tagName?: string } | null)?.tagName;
  return tag === 'SELECT' || e.defaultPrevented === true;
}
