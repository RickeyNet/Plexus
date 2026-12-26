import { lazyNamed } from '@/lib/lazyNamed';

import { DevicesTab } from './DevicesTab';
import { DEVICE_VIEWS } from './monitoringTabs';
import { MonitoringSubTabs } from './MonitoringSubTabs';

// Devices, the first sub-tab, ships with the tab; the others are their own
// chunks, fetched when first opened.
const DownInterfacesTab = lazyNamed(() => import('./DownInterfacesTab'), 'DownInterfacesTab');
const WirelessTab = lazyNamed(() => import('./WirelessTab'), 'WirelessTab');
const WirelessClientsTab = lazyNamed(() => import('./WirelessClientsTab'), 'WirelessClientsTab');
const CertificatesTab = lazyNamed(() => import('./CertificatesTab'), 'CertificatesTab');

/**
 * Monitoring -> Devices: the polled inventory hosts (/monitoring, also
 * /monitoring/devices), the down interfaces of every device
 * (/monitoring/devices/interfaces), the wireless access points
 * (/monitoring/devices/wireless), the wireless client search
 * (/monitoring/devices/clients) and the TLS certificates
 * (/monitoring/devices/certificates).
 */
export function DeviceViewsTab() {
  return (
    <MonitoringSubTabs base="/monitoring/devices" tabs={DEVICE_VIEWS} aria-label="Device views">
      {(view) => (
        <>
          {view === 'devices' && <DevicesTab />}
          {view === 'interfaces' && <DownInterfacesTab />}
          {view === 'wireless' && <WirelessTab />}
          {view === 'clients' && <WirelessClientsTab />}
          {view === 'certificates' && <CertificatesTab />}
        </>
      )}
    </MonitoringSubTabs>
  );
}
