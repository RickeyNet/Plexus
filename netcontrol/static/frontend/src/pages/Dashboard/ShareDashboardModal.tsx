// Share a custom dashboard by role: the user role and the access groups that
// may view it. Opened by its owner or an admin, who alone may change it.
import { useId, useState } from 'react';

import { useDashboardShareOptions, useShareDashboard, type CustomDashboard } from '@/api/dashboard';
import type { JobPermissionRule } from '@/api/jobs';
import { AccessRuleChecks } from '@/components/AccessRuleChecks';
import { Callout } from '@/components/Callout';
import { Modal } from '@/components/Modal';

const SHARE_HELP =
  'Nothing ticked: only you and admins see this dashboard. People you share with can view it but not change it. ' +
  'They see its titles and notes, and panel data only for the devices they have access to. ' +
  'You can share with the access groups you belong to.';

interface Props {
  dashboard: CustomDashboard;
  onClose: () => void;
}

export function ShareDashboardModal({ dashboard, onClose }: Props) {
  const formId = useId();
  const options = useDashboardShareOptions(dashboard.id);
  const share = useShareDashboard(dashboard.id);
  const [rule, setRule] = useState<JobPermissionRule>(dashboard.shared_with ?? { roles: [], groups: [] });

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={`Share ${dashboard.name}`}
      size="small"
      footer={
        <>
          <button type="button" className="btn btn-secondary" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={share.isPending}>
            {share.isPending ? 'Saving…' : 'Save sharing'}
          </button>
        </>
      }
    >
      <form
        id={formId}
        onSubmit={(e) => {
          e.preventDefault();
          share.mutate(rule, { onSuccess: onClose });
        }}
      >
        {share.error && <Callout tone="danger">{(share.error as Error).message}</Callout>}
        <AccessRuleChecks
          title="Who can view it"
          help={SHARE_HELP}
          value={rule}
          onChange={setRule}
          accessGroups={options.data?.groups}
          accessGroupsFailed={options.isError}
          showMissing
        />
      </form>
    </Modal>
  );
}
