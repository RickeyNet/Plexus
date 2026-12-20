// Keyboard navigation for <Menu>, kept apart from Menu.tsx so it can be unit
// tested (component files may only export components).

/**
 * The index of the item to focus after `key` is pressed, or null when the key
 * does not move focus. `current` is -1 when no item has focus yet. Arrow keys
 * wrap around; Home/End jump to the ends.
 */
export function nextMenuIndex(current: number, count: number, key: string): number | null {
  if (count <= 0) return null;
  switch (key) {
    case 'ArrowDown':
      return current < 0 ? 0 : (current + 1) % count;
    case 'ArrowUp':
      return current < 0 ? count - 1 : (current - 1 + count) % count;
    case 'Home':
      return 0;
    case 'End':
      return count - 1;
    default:
      return null;
  }
}

export interface MenuPosition {
  top: number;
  left?: number;
  right?: number;
}

/**
 * Fixed-position coordinates that put the menu just below its trigger, its
 * left edge on the trigger's left (`start`) or its right edge on the trigger's
 * right (`end`). A `start` menu of known width that would run past the right edge
 * of the viewport slides left to fit.
 */
export function menuPosition(
  trigger: { bottom: number; left: number; right: number },
  align: 'start' | 'end',
  viewportWidth: number,
  gap = 4,
  menuWidth = 0,
): MenuPosition {
  const top = trigger.bottom + gap;
  if (align === 'end') {
    // Keep the left edge of a menu of known width on screen when its trigger is near the left edge.
    const right = Math.min(viewportWidth - trigger.right, viewportWidth - menuWidth - gap);
    return { top, right: Math.max(0, right) };
  }
  return { top, left: Math.max(0, Math.min(trigger.left, viewportWidth - menuWidth - gap)) };
}

/**
 * Left coordinate that moves a menu occupying [left, left + width] back inside
 * [gap, viewportWidth - gap], or null when it already fits. Used with the
 * menu's measured width, which can exceed the declared one.
 */
export function fitMenuLeft(left: number, width: number, viewportWidth: number, gap = 4): number | null {
  const fitted = Math.max(gap, Math.min(left, viewportWidth - width - gap));
  return fitted === left ? null : fitted;
}
