import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

// ── Report Runs ────────────────────────────────────────────────────────────

export interface ReportRun {
  id: number;
  report_type?: string;
  status?: string;
  row_count?: number;
  started_at?: string;
}

export interface ReportArtifact {
  id: number;
  artifact_type?: string;
  media_type?: string;
  file_name?: string;
  size_bytes?: number;
}

export interface ReportGeneratePayload {
  report_type: string;
  parameters?: Record<string, unknown>;
  persist_artifacts?: boolean;
}

export interface ReportGenerateResult {
  run_id?: number;
  rows: Record<string, unknown>[];
  artifacts?: ReportArtifact[];
}

export function useReportRuns() {
  return useQuery<{ runs: ReportRun[] } | ReportRun[]>({
    queryKey: ['report-runs'],
    queryFn: ({ signal }) => apiRequest('/reports/runs', { signal }),
  });
}

export function useReportRunArtifacts(runId: number | null, limit = 100) {
  return useQuery<{ artifacts: ReportArtifact[] }>({
    queryKey: ['report-run-artifacts', runId, limit],
    queryFn: ({ signal }) => apiRequest(`/reports/runs/${runId}/artifacts?limit=${limit}`, { signal }),
    enabled: runId != null,
  });
}

export function useGenerateReport() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: ReportGeneratePayload) =>
      apiRequest<ReportGenerateResult>('/reports/generate', { method: 'POST', body: data }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['report-runs'] }),
  });
}

export function reportArtifactUrl(artifactId: number): string {
  return `/api/reports/artifacts/${artifactId}`;
}

// ── Scheduled report definitions ───────────────────────────────────────────

export interface ReportDefinition {
  id: number;
  name: string;
  report_type: string;
  /** JSON text of the report's parameters (`group_id`, `days`, ...). */
  parameters_json: string;
  /** `@daily`, `6h`, ...; '' or `off` never runs by itself. */
  schedule: string;
  last_run_at?: string | null;
  created_by?: string;
}

export interface ReportDefinitionCreate {
  name: string;
  report_type: string;
  parameters_json: string;
  schedule: string;
}

export interface ReportDefinitionUpdate {
  name: string;
  parameters_json: string;
  schedule: string;
}

export function useReportDefinitions() {
  return useQuery<{ reports: ReportDefinition[] }>({
    queryKey: ['report-definitions'],
    queryFn: ({ signal }) => apiRequest('/reports', { signal }),
  });
}

export function useCreateReportDefinition() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: ReportDefinitionCreate) =>
      apiRequest<ReportDefinition>('/reports', { method: 'POST', body: data }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['report-definitions'] }),
  });
}

export function useUpdateReportDefinition() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: number; data: ReportDefinitionUpdate }) =>
      apiRequest<ReportDefinition>(`/reports/${id}`, { method: 'PUT', body: data }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['report-definitions'] }),
  });
}

export function useDeleteReportDefinition() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => apiRequest(`/reports/${id}`, { method: 'DELETE' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['report-definitions'] }),
  });
}

// ── Bandwidth Billing ──────────────────────────────────────────────────────

export interface BillingCircuit {
  id: number;
  name: string;
  customer?: string;
  host_id?: number;
  hostname?: string;
  if_index?: number;
  if_name?: string;
  commit_rate_bps?: number;
  burst_limit_bps?: number;
  cost_per_mbps?: number;
  currency?: string;
  billing_day?: number;
  billing_cycle?: string;
  enabled?: boolean | number;
  description?: string;
}

export interface BillingCircuitCreate {
  name: string;
  customer: string;
  host_id: number;
  if_index: number;
  if_name: string;
  commit_rate_bps: number;
  burst_limit_bps: number;
  cost_per_mbps: number;
  currency: string;
  billing_day: number;
  billing_cycle: string;
  description: string;
}

export interface BillingCircuitUpdate {
  name?: string;
  customer?: string;
  if_name?: string;
  commit_rate_bps?: number;
  burst_limit_bps?: number;
  cost_per_mbps?: number;
  currency?: string;
  billing_day?: number;
  billing_cycle?: string;
  enabled?: number | boolean;
  description?: string;
}

export interface BillingPeriod {
  id: number;
  customer?: string;
  circuit_name?: string;
  hostname?: string;
  if_name?: string;
  period_start?: string;
  period_end?: string;
  p95_in_bps?: number;
  p95_out_bps?: number;
  p95_billing_bps?: number;
  commit_rate_bps?: number;
  overage_bps?: number;
  overage_cost?: number;
  total_samples?: number;
  status?: string;
  /** Where the interface's samples begin (UTC) when that is after the period's start; '' otherwise. */
  partial_from?: string;
}

export interface BillingPeriodSample {
  sampled_at: string;
  in_rate_bps?: number;
  out_rate_bps?: number;
}

export interface BillingPeriodUsage {
  period: BillingPeriod;
  circuit?: BillingCircuit;
  samples: BillingPeriodSample[];
}

export interface BillingSummary {
  total_circuits?: number;
  enabled_circuits?: number;
  total_periods?: number;
  overage_periods?: number;
  total_overage_cost?: number;
}

export interface BillingGeneratePayload {
  circuit_id?: number;
  period_start?: string;
  period_end?: string;
}

export interface BillingGenerateResult {
  count?: number;
  periods?: { status?: string; partial_from?: string }[];
}

function billingQuery(customer?: string): string {
  const qs = new URLSearchParams();
  if (customer) qs.set('customer', customer);
  const s = qs.toString();
  return s ? `?${s}` : '';
}

export function useBillingCircuits(customer?: string, enabledOnly?: boolean) {
  const qs = new URLSearchParams();
  if (customer) qs.set('customer', customer);
  if (enabledOnly) qs.set('enabled', 'true');
  const tail = qs.toString();
  return useQuery<{ circuits: BillingCircuit[] }>({
    queryKey: ['billing-circuits', customer ?? '', !!enabledOnly],
    queryFn: ({ signal }) => apiRequest(`/billing/circuits${tail ? '?' + tail : ''}`, { signal }),
  });
}

export function useBillingCircuit(id: number | null) {
  return useQuery<BillingCircuit>({
    queryKey: ['billing-circuit', id],
    queryFn: ({ signal }) => apiRequest(`/billing/circuits/${id}`, { signal }),
    enabled: id != null,
  });
}

export function useBillingCustomers() {
  return useQuery<{ customers: string[] }>({
    queryKey: ['billing-customers'],
    queryFn: ({ signal }) => apiRequest('/billing/customers', { signal }),
  });
}

export function useBillingSummary(customer?: string) {
  return useQuery<BillingSummary>({
    queryKey: ['billing-summary', customer ?? ''],
    queryFn: ({ signal }) => apiRequest(`/billing/summary${billingQuery(customer)}`, { signal }),
  });
}

export function useBillingPeriods(customer?: string) {
  return useQuery<{ periods: BillingPeriod[] }>({
    queryKey: ['billing-periods', customer ?? ''],
    queryFn: ({ signal }) => apiRequest(`/billing/periods${billingQuery(customer)}`, { signal }),
  });
}

export function useBillingPeriodUsage(id: number | null) {
  return useQuery<BillingPeriodUsage>({
    queryKey: ['billing-period-usage', id],
    queryFn: ({ signal }) => apiRequest(`/billing/periods/${id}/usage`, { signal }),
    enabled: id != null,
  });
}

function invalidateBilling(qc: ReturnType<typeof useQueryClient>) {
  qc.invalidateQueries({ queryKey: ['billing-circuits'] });
  qc.invalidateQueries({ queryKey: ['billing-customers'] });
  qc.invalidateQueries({ queryKey: ['billing-summary'] });
  qc.invalidateQueries({ queryKey: ['billing-periods'] });
}

export function useCreateBillingCircuit() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: BillingCircuitCreate) =>
      apiRequest('/billing/circuits', { method: 'POST', body: data }),
    onSuccess: () => invalidateBilling(qc),
  });
}

export function useUpdateBillingCircuit() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: number; data: BillingCircuitUpdate }) =>
      apiRequest(`/billing/circuits/${id}`, { method: 'PUT', body: data }),
    onSuccess: () => invalidateBilling(qc),
  });
}

export function useDeleteBillingCircuit() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest(`/billing/circuits/${id}`, { method: 'DELETE' }),
    onSuccess: () => invalidateBilling(qc),
  });
}

export function useGenerateBilling() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: BillingGeneratePayload) =>
      apiRequest<BillingGenerateResult>('/billing/generate', { method: 'POST', body: data }),
    onSuccess: () => invalidateBilling(qc),
  });
}

export function billingExportUrl(customer?: string): string {
  return `/api/billing/export/periods${billingQuery(customer)}`;
}
