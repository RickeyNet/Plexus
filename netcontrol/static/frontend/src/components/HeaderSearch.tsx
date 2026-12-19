import { useEffect, useId, useRef, useState } from 'react';
import { useNavigate } from 'react-router';

import { useGlobalSearch, type SearchResult } from '@/api/search';
import { nextMenuIndex } from '@/components/menuNav';
import { isSearchShortcut, searchShortcutLabel, searchTerm } from '@/lib/headerSearch';
import { useDebouncedValue } from '@/lib/useDebouncedValue';

const KIND_LABEL: Record<SearchResult['kind'], string> = {
  device: 'Device',
  interface: 'Interface',
  address: 'IP address',
  mac: 'MAC address',
  alert: 'Alert',
  site: 'Site',
  integration: 'Integration',
};

/**
 * The header search box. Ctrl+K (or "/" outside a field) focuses it, the arrow
 * keys move through the results, Enter opens one and Escape closes the list.
 * The server returns only what the signed-in user may read.
 */
export function HeaderSearch() {
  const navigate = useNavigate();
  const listId = useId();
  const inputRef = useRef<HTMLInputElement>(null);
  const boxRef = useRef<HTMLDivElement>(null);
  const [text, setText] = useState('');
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const term = searchTerm(useDebouncedValue(text, 200));
  const search = useGlobalSearch(term);
  const results = term !== null && searchTerm(text) === term ? (search.data?.results ?? []) : [];

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!isSearchShortcut(e)) return;
      e.preventDefault();
      inputRef.current?.focus();
      inputRef.current?.select();
      setOpen(true);
    };
    const onPointer = (e: MouseEvent) => {
      if (boxRef.current && !boxRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('keydown', onKey);
    document.addEventListener('mousedown', onPointer);
    return () => {
      document.removeEventListener('keydown', onKey);
      document.removeEventListener('mousedown', onPointer);
    };
  }, []);

  const pick = (r: SearchResult) => {
    setOpen(false);
    setText('');
    setActive(-1);
    inputRef.current?.blur();
    navigate(r.path);
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Escape') {
      if (open) e.preventDefault();
      setOpen(false);
      setActive(-1);
      return;
    }
    if (e.key === 'Enter') {
      const r = results[active >= 0 ? active : 0];
      if (open && r) {
        e.preventDefault();
        pick(r);
      }
      return;
    }
    const next = nextMenuIndex(active, results.length, e.key);
    if (next !== null && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
      e.preventDefault();
      setOpen(true);
      setActive(next);
    }
  };

  const showList = open && term !== null && searchTerm(text) === term;
  const optionId = (i: number) => `${listId}-${i}`;

  return (
    <div className="header-search" ref={boxRef}>
      <input
        ref={inputRef}
        type="search"
        className="form-input header-search-input"
        role="combobox"
        aria-label="Search devices"
        aria-expanded={showList}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={showList && active >= 0 ? optionId(active) : undefined}
        placeholder={`Search devices (${searchShortcutLabel()})`}
        autoComplete="off"
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          setActive(-1);
          setOpen(true);
        }}
        onFocus={() => setOpen(true)}
        onKeyDown={onKeyDown}
      />
      {showList && (
        <ul className="header-search-list" id={listId} role="listbox" aria-label="Search results">
          {results.map((r, i) => (
            <li
              key={`${r.kind}-${r.id}-${r.path}`}
              id={optionId(i)}
              role="option"
              aria-selected={i === active}
              className={`header-search-option${i === active ? ' active' : ''}`}
              onMouseEnter={() => setActive(i)}
              onMouseDown={(e) => {
                e.preventDefault();
                pick(r);
              }}
            >
              <span className="header-search-kind">{KIND_LABEL[r.kind]}</span>
              <span className="header-search-title">{r.title}</span>
              {r.detail && <span className="header-search-detail">{r.detail}</span>}
            </li>
          ))}
          {results.length === 0 && (
            <li className="header-search-empty" role="presentation">
              {search.isError ? 'Search failed. Try again.' : search.isFetching ? 'Searching…' : 'No devices match.'}
            </li>
          )}
        </ul>
      )}
    </div>
  );
}
