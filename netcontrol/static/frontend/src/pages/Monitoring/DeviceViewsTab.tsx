import { lazyNamed } from '@/lib/lazyNamed';

import { DevicesTab } from './DevicesTab';
import { DEVICE_VIEWS } from './monitoringTabs';
import { MonitoringSubTabs } from './MonitoringSubTabs';

// Devices, the first sub-tab, ships with the tab; Wireless and Certificates
// are their own chunks, fetched when first opened.
const WirelessTab = lazyNamed(() => import('./WirelessTab'), 'WirelessTab');
const CertificatesTab = lazyNamed(() => import('./CertificatesTab'), 'CertificatesTab');

/**
 * Monitoring -> Devices: the polled inventory hosts (/monitoring, also
 * /monitoring/devices), the wireless access points
 * (/monitoring/devices/wireless) and the TLS certificates
 * (/monitoring/devices/certificates).
 */
export function DeviceViewsTab() {
  return (
    <MonitoringSubTabs base="/monitoring/devices" tabs={DEVICE_VIEWS} aria-label="Device views">
      {(view) => (
        <>
          {view === 'devices' && <DevicesTab />}
          {view === 'wireless' && <WirelessTab />}
          {view === 'certificates' && <CertificatesTab />}
        </>
      )}
    </MonitoringSubTabs>
  );
}
