import { useLayoutEffect, useRef, type RefObject } from 'react';
import { createPortal } from 'react-dom';

import { menuPosition } from '@/components/menuNav';

/** One row under a subnet box; one without `pick` only says something. */
export interface SuggestedRow {
  key: string;
  title: string;
  detail: string;
  pick?: () => void;
}

const MAX_HEIGHT = 300;
// Rows stay in reach when the box is close to the bottom of the window.
const MIN_HEIGHT = 120;

/**
 * The rows of a `HostInput`, listed under its input. Rendered in a portal, as
 * `Menu` is: the card of the box may scroll, and would cut the list off.
 */
export function HostSuggestions({
  id,
  label,
  rows,
  activeIndex,
  inputRef,
}: {
  id: string;
  label: string;
  rows: SuggestedRow[];
  /** The row marked with the arrow keys; -1 for none. */
  activeIndex: number;
  inputRef: RefObject<HTMLInputElement | null>;
}) {
  const listRef = useRef<HTMLDivElement>(null);

  // After every render: the rows, and the box they hang from, may have moved.
  useLayoutEffect(() => {
    const place = () => {
      const list = listRef.current;
      const box = inputRef.current?.getBoundingClientRect();
      if (!list || !box) return;
      list.style.minWidth = `${box.width}px`;
      const { top, left = 0 } = menuPosition(box, 'start', document.documentElement.clientWidth, undefined, list.offsetWidth);
      list.style.top = `${top}px`;
      list.style.left = `${left}px`;
      list.style.maxHeight = `${Math.max(MIN_HEIGHT, Math.min(MAX_HEIGHT, window.innerHeight - top - 4))}px`;
    };
    place();
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
    return () => {
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', place, true);
    };
  });

  return createPortal(
    <div
      ref={listRef}
      id={id}
      role="listbox"
      aria-label={label}
      className="menu"
      style={{ maxWidth: 'min(640px, 90vw)', overflowWrap: 'anywhere' }}
      // The input must not lose the focus, and the list close, before a row is picked or while it is scrolled.
      onMouseDown={(e) => e.preventDefault()}
    >
      {rows.map((row, index) => (
        <div
          key={row.key}
          id={`${id}-${index}`}
          role="option"
          aria-selected={index === activeIndex}
          aria-disabled={row.pick ? undefined : true}
          className="menu-item"
          // A row that only says something is there to be read, not greyed out.
          style={row.pick ? undefined : { opacity: 1, cursor: 'default' }}
          onMouseDown={row.pick}
        >
          <span className={row.pick ? 'menu-item-label' : 'text-muted'}>{row.title}</span>
          {row.detail && <span className="menu-item-description">{row.detail}</span>}
        </div>
      ))}
    </div>,
    document.body,
  );
}
