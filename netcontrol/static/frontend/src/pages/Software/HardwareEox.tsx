import { Badge } from '@/components/Badge';
import type { HardwareEoxStatus, SoftwareDevice } from '@/api/software';
import type { Tone } from '@/lib/severity';

const LABELS: Record<HardwareEoxStatus, string> = {
  end_of_sale: 'End of sale',
  end_of_support: 'End of support',
  near_end_of_support: 'Near end of support',
};

const TONES: Record<HardwareEoxStatus, Tone> = {
  end_of_sale: 'info',
  end_of_support: 'danger',
  near_end_of_support: 'warning',
};

type EoxFields = Pick<SoftwareDevice, 'eox_status' | 'eox_end_of_sale' | 'eox_end_of_support'>;

function isStatus(value: string | undefined): value is HardwareEoxStatus {
  return value !== undefined && Object.hasOwn(LABELS, value);
}

/** "End of sale 2026-03-31 · End of support 2031-03-31", only the dates the vendor gave. */
function hardwareEoxDates(device: EoxFields): string {
  return [
    device.eox_end_of_sale ? `End of sale ${device.eox_end_of_sale}` : '',
    device.eox_end_of_support ? `End of support ${device.eox_end_of_support}` : '',
  ]
    .filter(Boolean)
    .join(' · ');
}

interface Props {
  device: EoxFields;
  /** On a line of its own under the cell's text (table rows). */
  block?: boolean;
  /** Shows the dates beside the badge, not only in its tooltip. */
  dates?: boolean;
}

/**
 * The hardware status the vendor reports for a device: end of sale, end of
 * support or near end of support. Nothing for a device without one (every
 * source but Meraki, and a Meraki device collected before the status was read).
 */
export function HardwareEoxBadge({ device, block = false, dates = false }: Props) {
  const status = device.eox_status;
  if (!isStatus(status)) return null;
  const detail = hardwareEoxDates(device);
  const badge = (
    <Badge
      size="sm"
      tone={TONES[status]}
      title={`Hardware status reported by the vendor${detail ? `: ${detail}` : ''}`}
    >
      Hardware: {LABELS[status].toLowerCase()}
    </Badge>
  );
  const body = (
    <>
      {badge}
      {dates && detail && (
        <span className="text-muted" style={{ fontSize: '0.88em' }}>
          {detail}
        </span>
      )}
    </>
  );
  return block ? <div style={{ marginTop: '0.2rem' }}>{body}</div> : body;
}
