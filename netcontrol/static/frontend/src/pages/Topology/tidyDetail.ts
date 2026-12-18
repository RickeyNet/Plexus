// How the tidy layout looks at each zoom level: the same line styles, label
// sizes and hidden detail as the standalone HTML export
// (netcontrol/integrations/meraki/viewer_template.html). Keep the two in step.

/** At this zoom or less a device is a status dot and only tunnels are drawn. */
const FAR_SCALE = 0.22;
/** Above these zooms: device names, their model and address, port names. */
const NAME_SCALE = 0.42;
const INFO_SCALE = 0.8;
const PORT_SCALE = 1.05;
/** Line widths are updated in steps this far apart, not on every wheel tick. */
const LINE_STEP = 1.2;

export interface TidyDetail {
  far: boolean;
  names: boolean;
  info: boolean;
  ports: boolean;
  /** Widths and dashes are multiplied by this: below 100% zoom a line keeps its width on screen. */
  line: number;
}

export function tidyDetail(scale: number): TidyDetail {
  const out = Math.min(scale > 0 ? scale : 1, 1);
  return {
    far: scale <= FAR_SCALE,
    names: scale > NAME_SCALE,
    info: scale > INFO_SCALE,
    ports: scale > PORT_SCALE,
    line: LINE_STEP ** Math.round(Math.log(1 / out) / Math.log(LINE_STEP)),
  };
}

export function sameDetail(a: TidyDetail, b: TidyDetail): boolean {
  return a.far === b.far && a.names === b.names && a.info === b.info && a.ports === b.ports && a.line === b.line;
}

/** A status dot's radius when zoomed far out, in map units. */
export const FAR_DOT_SIZE = 16;

/** The export's status colours, the same in every theme. */
const STATUS_COLORS = { online: '#2fb344', alerting: '#f59f00', offline: '#e5484d', unknown: '#8892a6' };

type SiteStatus = keyof typeof STATUS_COLORS | 'dormant';

const STATUS_NAMES: Record<string, SiteStatus> = {
  up: 'online',
  online: 'online',
  alerting: 'alerting',
  down: 'offline',
  offline: 'offline',
  dormant: 'dormant',
};
const STATUS_RANK: SiteStatus[] = ['offline', 'alerting', 'dormant', 'unknown', 'online'];

export function statusColor(status: string | null | undefined): string {
  const name = STATUS_NAMES[String(status ?? '').toLowerCase()] ?? 'unknown';
  return STATUS_COLORS[name === 'dormant' ? 'unknown' : name];
}

/** The status a site box shows: the worst of its devices', as the export's site dot. */
export function worstStatus(statuses: (string | null | undefined)[]): string {
  let worst = STATUS_RANK.length;
  for (const status of statuses) {
    const name = STATUS_NAMES[String(status ?? '').toLowerCase()] ?? 'unknown';
    worst = Math.min(worst, STATUS_RANK.indexOf(name));
  }
  return STATUS_RANK[worst] ?? 'unknown';
}

export interface TidyLine {
  color: string;
  width: number;
  dashes: false | number[];
}

const LAN: TidyLine = { color: '#7b8aa8', width: 1.6, dashes: false };

/** The export's link styles by protocol. */
export const TIDY_LINES: Record<string, TidyLine> = {
  lan: LAN,
  stack: { color: '#1c7ed6', width: 4, dashes: false },
  wan: { color: '#4dabf7', width: 1.6, dashes: [4, 4] },
  vpn: { color: '#ae3ec9', width: 1.6, dashes: [10, 6] },
  'vpn-ipsec': { color: '#d6336c', width: 1.6, dashes: [3, 5] },
  cloud: { color: '#f08c00', width: 1.6, dashes: false },
  management: { color: '#868e96', width: 1.6, dashes: [2, 4] },
};

/**
 * The style of a link of this protocol. CDP, LLDP and any protocol the export
 * has no style for are a plain LAN link; null for the routing adjacencies and
 * guessed links the export never holds, which keep their own look.
 */
export function tidyLine(protocol: string | null | undefined): TidyLine | null {
  const key = String(protocol ?? '');
  if (key === 'ospf' || key === 'bgp' || key === 'inferred-fdb') return null;
  return TIDY_LINES[key] ?? LAN;
}
