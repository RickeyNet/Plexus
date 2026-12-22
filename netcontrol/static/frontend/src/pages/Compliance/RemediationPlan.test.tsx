import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import type { RemediationRule } from '@/api/complianceRemediation';

import { RemediationPlan } from './RemediationPlan';
import type { CommandGroup } from './remediationHelpers';

const RULE: RemediationRule = {
  name: 'VTY requires SSH',
  remediation: ['line vty 0 4', 'transport input ssh', 'line vty 5 15', 'transport input ssh'],
  remediation_risk: 'low',
};
const SW1: CommandGroup = { hostnames: ['sw1', 'sw2'], commands: ['line vty 0 4', 'transport input ssh'] };
const SW3: CommandGroup = { hostnames: ['sw3'], commands: ['line vty 16 31', 'transport input ssh'] };

function render(hostCommands: CommandGroup[] | undefined, canEditCommands: boolean): string {
  return renderToStaticMarkup(
    <RemediationPlan
      rules={[RULE]}
      hostCommands={hostCommands}
      hostnames={['sw1', 'sw2', 'sw3']}
      canEditCommands={canEditCommands}
      busy={false}
      applyLabel="Apply"
      onApply={() => {}}
      onCancel={() => {}}
    />,
  );
}

describe('RemediationPlan commands', () => {
  it('lists the rule’s own commands for a fix that is the same everywhere', () => {
    expect(render(undefined, false)).toContain('line vty 5 15');
    expect(render(undefined, true)).toMatch(/<textarea[^>]*>line vty 0 4\n/);
  });

  it('lists what the hosts get when it is the same for all of them', () => {
    for (const canEdit of [false, true]) {
      const html = render([SW1], canEdit);
      expect(html).toContain('line vty 0 4\ntransport input ssh<');
      expect(html).not.toContain('line vty 5 15');
      expect(html.includes('<textarea')).toBe(canEdit);
    }
  });

  it('lists each host’s commands when they differ', () => {
    const html = render([SW1, SW3, { hostnames: ['sw4'], commands: null }], true);
    expect(html).toContain('sw1, sw2');
    expect(html).toContain('line vty 16 31');
    expect(html).toContain('The VTY blocks are not known yet');
    expect(html).not.toContain('line vty 5 15');
    // Editing replaces them, so it is a choice of its own.
    expect(html).toContain('Edit commands for every host');
    expect(html).not.toContain('<textarea');
    expect(render([SW1, SW3], false)).not.toContain('Edit commands for every host');
  });
});
