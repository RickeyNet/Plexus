import type { VendorStatus } from '@/api/deviceDetail';
import { Badge } from '@/components/Badge';
import { formatBytes } from '@/pages/NetworkTools/formatting';

import { Item, ItemNode } from './DeviceInfoBar';
import { VendorStatusGrid } from './VendorStatusGrid';

export function CatoSocketStatusCard({ vendor }: { vendor: VendorStatus | undefined }) {
  if (vendor?.kind !== 'cato_socket') return null;
  const socket = vendor.status;
  return (
    <VendorStatusGrid label="Cato Socket status" polledAt={vendor.polled_at}>
      <Item label="Socket firmware" value={socket.version || 'N/A'} />
      <Item label="Socket serial" value={socket.serial || 'N/A'} />
      {(socket.ha_role != null || socket.ha_state != null) && (
        <ItemNode
          label="HA role / health codes"
          node={
            <>
              <span>{socket.ha_role ?? 'N/A'} / {socket.ha_state ?? 'N/A'}</span>
              <small>Fixed codes on current firmware. Check the Cato source for live HA status.</small>
            </>
          }
        />
      )}
      {socket.wan_links?.map((link) => (
        <ItemNode
          key={`wan-${link.index}`}
          label={`WAN interface ${link.index}${link.outlet_id ? ` · ${link.outlet_id}` : ''}`}
          node={
            <>
              {link.oper_state && (
                <Badge tone={link.oper_state === 'up' ? 'success' : 'warning'}>{link.oper_state}</Badge>
              )}
              {link.state && link.state.toLowerCase() !== link.oper_state && <span>{link.state}</span>}
              {!link.state && !link.oper_state && <span>N/A</span>}
              {link.in_octets != null && <span title={`${link.in_octets} bytes`}>In: {formatBytes(Number(link.in_octets))}</span>}
              {link.out_octets != null && <span title={`${link.out_octets} bytes`}>Out: {formatBytes(Number(link.out_octets))}</span>}
            </>
          }
        />
      ))}
      {socket.cloud_tunnels?.map((tunnel) => (
        <Item
          key={`tunnel-${tunnel.index}`}
          label={`Cloud tunnel ${tunnel.index}${tunnel.if_index ? ` · interface ${tunnel.if_index}` : ''}`}
          value={tunnel.status_code === 0 ? 'Status unavailable' : `Status code ${tunnel.status_code}`}
        />
      ))}
    </VendorStatusGrid>
  );
}
