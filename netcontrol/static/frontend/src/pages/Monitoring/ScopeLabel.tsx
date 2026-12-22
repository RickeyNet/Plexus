import { DeviceLink } from '@/components/DeviceLink';

/**
 * What a rule, suppression or SLA target covers: "Device: <name>" with the
 * name a link to its device page (monitoring-ux rule 1), "Group: <name>", or
 * `everything` ("All devices", "Global").
 */
export function ScopeLabel({
  hostId,
  hostName,
  groupName,
  everything,
}: {
  hostId?: number | null;
  hostName?: string | null;
  groupName?: string | null;
  everything: string;
}) {
  if (hostId != null || hostName) {
    return (
      <>
        Device: <DeviceLink hostId={hostId} name={hostName} />
      </>
    );
  }
  return <>{groupName ? `Group: ${groupName}` : everything}</>;
}
