import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import type { ReportDefinition } from '@/api/reports';

import { ScheduleFormModal } from './ScheduleFormModal';

const DEFINITION: ReportDefinition = {
  id: 5,
  name: 'weekly availability',
  report_type: 'availability',
  parameters_json: '{"group_id": 3, "days": 14}',
  schedule: '6h',
  created_by: 'report-owner',
};

const mutation = { isPending: false, mutate: () => {} };

vi.mock('@/components/Modal', () => ({
  Modal: ({ children }: { children: ReactNode }) => <div role="dialog">{children}</div>,
}));
vi.mock('@/api/inventory', () => ({
  groupLabel: (g: { name: string }) => g.name,
  useInventoryGroupsFull: () => ({ data: [{ id: 3, name: 'Branch Sites' }] }),
}));
vi.mock('@/api/reports', () => ({
  useCreateReportDefinition: () => mutation,
  useUpdateReportDefinition: () => mutation,
}));

describe('ScheduleFormModal', () => {
  it('fills the form from the saved schedule and locks its type', () => {
    const html = renderToStaticMarkup(<ScheduleFormModal definition={DEFINITION} onClose={() => {}} />);
    expect(html).toContain('value="weekly availability"');
    expect(html).toContain('value="14"');
    expect(html).toContain('<option value="6h" selected');
    expect(html).toContain('<option value="3" selected');
    expect(html).toMatch(/<select[^>]*disabled/);
  });

  it('starts a new schedule at every day', () => {
    const html = renderToStaticMarkup(<ScheduleFormModal definition={null} onClose={() => {}} />);
    expect(html).toContain('<option value="@daily" selected');
    expect(html).toContain('value="30"');
  });

  it('shows a disabled schedule as off', () => {
    const html = renderToStaticMarkup(
      <ScheduleFormModal definition={{ ...DEFINITION, schedule: 'off' }} onClose={() => {}} />,
    );
    expect(html).toContain('<option value="off" selected');
  });
});
