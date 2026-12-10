import { CatoAlertsPanel } from './CatoAlertsPanel';
import { CatoEgressPanel } from './CatoEgressPanel';
import { CatoSharedHostPanel } from './CatoSharedHostPanel';
import { MerakiAlertsPanel } from './MerakiAlertsPanel';
import { VendorAlertsPanel } from './VendorAlertsPanel';

/**
 * Monitoring -> Alerts -> Vendor alerts (/monitoring/alerts/vendor): the
 * alert feeds of Meraki, Cato, AWS and Azure and the findings of the two
 * Cato checks, one panel each. A feed whose vendor is not connected says so
 * in its panel, with where to connect it.
 */
export function VendorAlertsTab() {
  return (
    <div>
      <MerakiAlertsPanel />
      <CatoAlertsPanel />
      <VendorAlertsPanel provider="aws" />
      <VendorAlertsPanel provider="azure" />
      <CatoEgressPanel />
      <CatoSharedHostPanel />
    </div>
  );
}
