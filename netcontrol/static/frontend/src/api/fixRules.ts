/** Delegator's versioned fix rules. Preview never saves or starts a job. */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { detailRequest } from './customData';
import { invalidateFixes } from './fixProposals';

export interface FixOperation {
  alerts: [string, string][];
  device_types: string[];
  input_bindings: Record<string, 'host_id' | 'interface_index'>;
  verification: { check: string; success: string };
}

export type FixTrigger =
  | { kind: 'alert'; alert_type: string; metric: string; alert_rule_id: number | null; minimum_severity: string | null }
  | { kind: 'diagnosis'; runbook_id: number; runbook_version: number; finding_code: string };

export interface FixDefinition extends Omit<FixOperation, 'alerts'> {
  name: string;
  trigger: FixTrigger;
  inventory_group_id: number;
  saved_job_id: number;
  saved_job_version: number;
  approver_group_ids: number[];
  require_change_window: boolean;
}

export interface FixRule extends FixDefinition {
  id: number;
  revision: number;
  owner_name: string;
  /** The saved switch can be on while a dependency blocks matching. */
  stored_enabled: boolean;
  enabled: boolean;
  problem: string | null;
}

const path = '/fix-rules';

export function useFixRules() {
  return useQuery({
    queryKey: ['fix-rules'],
    queryFn: ({ signal }) => detailRequest<FixRule[]>(path, { signal }),
    refetchInterval: 30_000,
  });
}

export function usePreviewFix() {
  return useMutation({
    mutationFn: (body: FixDefinition) => detailRequest<{ example_host_id: number; inputs: Record<string, unknown> }>(
      `${path}/preview`, { method: 'POST', body },
    ),
  });
}

type Change =
  | { action: 'save'; rule: FixRule | null; definition: FixDefinition }
  | { action: 'enable' | 'disable' | 'delete'; rule: FixRule };

export function useChangeFix() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (change: Change) => {
      const { rule } = change;
      if (change.action === 'save') {
        return rule
          ? detailRequest(`${path}/${rule.id}`, { method: 'PUT', body: { ...change.definition, revision: rule.revision } })
          : detailRequest(path, { method: 'POST', body: change.definition });
      }
      const url = `${path}/${change.rule.id}`;
      const revision = change.rule.revision;
      return change.action === 'delete'
        ? detailRequest(`${url}?revision=${revision}`, { method: 'DELETE' })
        : detailRequest(url, { method: 'PATCH', body: { revision, enabled: change.action === 'enable' } });
    },
    onSettled: () => invalidateFixes(client),
  });
}
