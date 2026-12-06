import type { RiskAnalysis, RiskLevel } from '@/api/riskAnalysis';

export function scorePercent(score: number | undefined): number {
  return Math.round((score || 0) * 100);
}

export function targetLabel(a: RiskAnalysis): string {
  if (a.hostname) return `${a.hostname}${a.ip_address ? ` (${a.ip_address})` : ''}`;
  if (a.group_name) return `Group: ${a.group_name}`;
  return 'N/A';
}

export interface RiskFilter {
  query: string;
  level: '' | RiskLevel | string;
}

export function filterAnalyses(items: RiskAnalysis[], f: RiskFilter): RiskAnalysis[] {
  const q = f.query.toLowerCase();
  return items.filter((a) => {
    if (f.level && a.risk_level !== f.level) return false;
    if (!q) return true;
    return (
      (a.hostname || '').toLowerCase().includes(q) ||
      (a.group_name || '').toLowerCase().includes(q) ||
      (a.change_type || '').toLowerCase().includes(q)
    );
  });
}
