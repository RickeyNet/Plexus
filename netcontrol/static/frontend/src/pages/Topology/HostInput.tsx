import { useId, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent } from 'react';

import { usePathAppSuggestions, usePathUserSuggestions, type MerakiSubnet } from '@/api/meraki';
import { nextMenuIndex } from '@/components/menuNav';
import { useDebouncedValue } from '@/lib/useDebouncedValue';

import { HostSuggestions, type SuggestedRow } from './HostSuggestions';
import {
  appCandidate,
  appOptions,
  isAddressBeingTyped,
  offlineUsers,
  subnetKey,
  suggestHosts,
  suggestionTexts,
  USER_LOOKUP_LIMIT,
  type HostSuggestion,
} from './paths';

/** What the list holds, for its accessible name. */
function listLabel(suggestions: HostSuggestion[], users: boolean, apps: boolean): string {
  const kinds = new Set(suggestions.map(({ host }) => (host.kind === 'host' || host.kind === 'user' ? host.kind : 'subnet')));
  if (users) kinds.add('user');
  const parts = [
    kinds.has('host') && 'hosts',
    kinds.has('user') && 'remote users',
    kinds.has('subnet') && 'subnets',
    apps && 'internet applications',
  ].filter(Boolean) as string[];
  const text = parts.length > 1 ? `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}` : parts[0];
  return `${text[0].toUpperCase()}${text.slice(1)} matching the typed ${apps || kinds.has('subnet') ? 'text' : 'name'}`;
}

/**
 * The box a subnet, an address, a host or a remote user is typed in, with what
 * is found for a name listed under it: each host with the DNS name that
 * matched, each user with their email and device, its address and its network,
 * so the right one of several is picked; then the other subnets the text is
 * in, the known users who are not connected (listed so that their absence is
 * explained, not to be picked), and, with `onPickApp`, the internet
 * applications or domains the text can be traced to as a destination. While
 * nothing is found by name, the box offers the subnets of `datalistId`.
 *
 * A row is picked with the mouse, or with the arrow keys and Enter; Escape
 * closes the list. Enter with no row marked is the typed text (`onEnter`).
 */
export function HostInput({
  value,
  onChange,
  onEnter,
  subnets,
  sourceNames,
  datalistId,
  onPick,
  onPickApp,
  label,
  title,
  placeholder,
  style,
}: {
  value: string;
  onChange: (text: string) => void;
  onEnter: (text: string) => void;
  /** What is searched by name. */
  subnets: MerakiSubnet[];
  /** The names of their sources (`sourceNames` of paths.ts), for rows that read alike. */
  sourceNames: ReadonlyMap<number, string>;
  datalistId: string;
  onPick: (host: MerakiSubnet) => void;
  onPickApp?: (name: string) => void;
  /** The accessible name, for a box with no `<label>` around it. */
  label?: string;
  title?: string;
  placeholder?: string;
  style?: CSSProperties;
}) {
  const listId = useId();
  const inputRef = useRef<HTMLInputElement>(null);
  const [focused, setFocused] = useState(false);
  // The text the list was closed for with Escape: typing opens it again.
  const [closedFor, setClosedFor] = useState<string | null>(null);
  const [activeKey, setActiveKey] = useState('');

  // The rows are there only while the box is being typed in.
  const typed = focused ? value.trim() : '';
  // Known users by the text in the box, to say who is not connected: a
  // connected one is found in the subnets. An address being typed is not
  // looked up: a device name holding its digits would take the subnet list's place.
  const userText = isAddressBeingTyped(typed) ? '' : typed;
  const userLookup = useDebouncedValue(userText);
  const userQuery = usePathUserSuggestions(userLookup, USER_LOOKUP_LIMIT);
  // An answer for older text is not shown under the newer one.
  const users = userLookup === userText ? userQuery.data?.items : undefined;
  const offline = useMemo(() => offlineUsers(users ?? [], subnets), [users, subnets]);
  const found = useMemo(() => suggestHosts(typed, subnets, offline.length > 0), [typed, subnets, offline]);
  // The internet application or domain the text can be traced to, when it is
  // none of the subnets, addresses, hosts or users, with the server's matching names.
  const withApps = onPickApp !== undefined;
  const candidate = useMemo(() => (withApps ? appCandidate(typed, subnets) : null), [withApps, typed, subnets]);
  const appItems = usePathAppSuggestions(useDebouncedValue(candidate ?? '')).data?.items;
  const apps = useMemo(() => appOptions(candidate, appItems ?? []), [candidate, appItems]);

  const texts = suggestionTexts(found.rows, sourceNames);
  const rows: SuggestedRow[] = [
    ...found.rows.map(({ host }, index) => ({ key: subnetKey(host), ...texts[index], pick: () => onPick(host) })),
    ...(found.more > 0 ? [{ key: 'more', title: `${found.more} more`, detail: 'Type more of the name to narrow the list' }] : []),
    ...offline.map((user, index) => ({
      key: `offline|${user.org_ref}|${user.name}|${user.email}|${index}`,
      title: `${user.name} · not connected`,
      detail: ['No address to trace from: a user has one only while connected', user.org_name].filter(Boolean).join(' · '),
    })),
    ...apps.map(({ name, title: appTitle, detail }) => ({
      key: `app|${name}`,
      title: appTitle,
      detail,
      pick: () => onPickApp?.(name),
    })),
  ];
  const open = rows.length > 0 && closedFor !== value;
  // By key, not by position: rows are added when a lookup answers.
  const activeIndex = open ? rows.findIndex((row) => row.key === activeKey) : -1;

  function mark(key: string) {
    const picks = rows.filter((row) => row.pick);
    const next = nextMenuIndex(picks.findIndex((row) => row.key === activeKey), picks.length, key);
    if (next === null) return;
    setActiveKey(picks[next].key);
    document.getElementById(`${listId}-${rows.indexOf(picks[next])}`)?.scrollIntoView?.({ block: 'nearest' });
  }

  function onKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (e.key === 'Enter') {
      const row = rows[activeIndex];
      if (row?.pick) row.pick();
      else onEnter(e.currentTarget.value);
    } else if (!rows.length) {
      // The browser's own list answers the other keys.
    } else if (e.key === 'Escape' && open) {
      e.stopPropagation();
      setClosedFor(value);
      setActiveKey('');
    } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      setClosedFor(null);
      mark(e.key);
    }
  }

  function reset() {
    setClosedFor(null);
    setActiveKey('');
  }

  return (
    <>
      <input
        ref={inputRef}
        className="form-input form-input-sm"
        role="combobox"
        aria-label={label}
        aria-autocomplete="list"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-activedescendant={activeIndex >= 0 ? `${listId}-${activeIndex}` : undefined}
        // The rows found for a typed name take the place of the subnet list.
        list={rows.length ? undefined : datalistId}
        placeholder={placeholder}
        title={title}
        value={value}
        onFocus={() => setFocused(true)}
        onBlur={() => {
          setFocused(false);
          reset();
        }}
        onChange={(e) => {
          reset();
          onChange(e.target.value);
        }}
        onKeyDown={onKeyDown}
        style={style}
      />
      {open && (
        <HostSuggestions
          id={listId}
          label={listLabel(found.rows, offline.length > 0, apps.length > 0)}
          rows={rows}
          activeIndex={activeIndex}
          inputRef={inputRef}
        />
      )}
    </>
  );
}
