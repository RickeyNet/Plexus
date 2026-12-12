import type { CSSProperties, ReactNode } from 'react';
import { Link } from 'react-router';

import { deviceLabel, devicePath, type DeviceTab } from '@/lib/devicePath';

interface Props {
  /** The inventory host; null or undefined renders the name as plain text. */
  hostId: number | string | null | undefined;
  /** The device's name: the link's text. */
  name?: string | null;
  /** Its address, the text when the name is missing. */
  address?: string | null;
  /** The device page tab to open (Overview when omitted). */
  tab?: DeviceTab;
  className?: string;
  style?: CSSProperties;
  /** For screen readers and the tooltip when the text is not the name ("Open device page"). */
  title?: string;
  /** Replaces the name as the text (a button such as "Open device page"). */
  children?: ReactNode;
}

/**
 * The one link to a device page (monitoring-ux rule 1). Its text is the
 * device's name (else its address, else "Device <id>"); without a host id it
 * renders that text unlinked.
 */
export function DeviceLink({ hostId, name, address, tab, className, style, title, children }: Props) {
  const text = children ?? (hostId == null ? (name || address || '-') : deviceLabel(hostId, name, address));
  if (hostId == null || hostId === '') {
    return (
      <span className={className} style={style}>
        {text}
      </span>
    );
  }
  return (
    <Link to={devicePath(hostId, tab)} className={className} style={style} title={title} aria-label={title}>
      {text}
    </Link>
  );
}
