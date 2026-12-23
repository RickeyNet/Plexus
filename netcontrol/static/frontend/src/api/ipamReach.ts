/**
 * IPAM reach rules under /api/ipam/reach-rules (read with the `ipam`
 * feature, changed by admins): whether a range is routed across the network
 * or stays local at a site, for the sources that do not report it. A rule
 * names one site (`site_key`) or every site (`''`). Failures throw a
 * `CustomDataError`: a 422 carries a message and per-field `fields`, a 409
 * says the subnet and site have a rule already. A write refetches the IPAM
 * overview, whose reach badges follow the rules.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { detailRequest, listOf } from './customData';
import { invalidateOverview } from './ipam';

/** The reach a rule may set (the platform's VPN NAT comes from its own settings only). */
export type RuleReach = 'routed' | 'local';

export interface ReachRule {
  id: number;
  /** Canonical CIDR; the rule covers every range inside it. */
  subnet: string;
  /** The site's owner key; `''` for every site. */
  site_key: string;
  /** The site's name when the rule was saved; `''` for every site. */
  site_label: string;
  reach: RuleReach;
  note: string;
  created_by: string;
  updated_by: string;
  created_at: string;
  updated_at: string;
}

/** A site of the latest Topology collections, or a cloud network (`site_key`
 * starting `cloud:`, `org_name` its account), a rule may name. */
export interface ReachSite {
  site_key: string;
  label: string;
  provider: string;
  org_name: string;
}

export interface ReachRuleInput {
  subnet: string;
  site_key: string;
  site_label: string;
  reach: RuleReach;
  note: string;
}

export const reachRuleKeys = {
  all: ['ipam-reach-rules'] as const,
  list: ['ipam-reach-rules', 'list'] as const,
  sites: ['ipam-reach-rules', 'sites'] as const,
};

/** Every reach rule, by subnet then site. */
export function useReachRules() {
  return useQuery<ReachRule[]>({
    queryKey: reachRuleKeys.list,
    queryFn: async ({ signal }) => listOf<ReachRule>(await detailRequest('/ipam/reach-rules', { signal }), 'rules'),
  });
}

/** The sites a rule may name, by name (`enabled` false: not fetched). */
export function useReachRuleSites(enabled = true) {
  return useQuery<ReachSite[]>({
    queryKey: reachRuleKeys.sites,
    queryFn: async ({ signal }) => listOf<ReachSite>(await detailRequest('/ipam/reach-rules/sites', { signal }), 'sites'),
    enabled,
  });
}

function useReachWrite<TBody, TResult = unknown>(request: (body: TBody) => Promise<TResult>) {
  const qc = useQueryClient();
  return useMutation<TResult, Error, TBody>({
    mutationFn: request,
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: reachRuleKeys.all });
      // The overview's reach badges follow the rules.
      invalidateOverview(qc);
    },
  });
}

export function useCreateReachRule() {
  return useReachWrite<ReachRuleInput, ReachRule>((body) =>
    detailRequest<ReachRule>('/ipam/reach-rules', { method: 'POST', body }),
  );
}

export function useUpdateReachRule() {
  return useReachWrite<{ id: number; body: ReachRuleInput }, ReachRule>(({ id, body }) =>
    detailRequest<ReachRule>(`/ipam/reach-rules/${id}`, { method: 'PUT', body }),
  );
}

export function useDeleteReachRule() {
  return useReachWrite<number>((id) => detailRequest(`/ipam/reach-rules/${id}`, { method: 'DELETE' }));
}
