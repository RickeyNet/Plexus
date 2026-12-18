import { describe, expect, it } from 'vitest';

import { SOURCE_FORM_CONFIGS, sourceFormFields } from './sourceFormConfigs';

describe('certificate check', () => {
  it.each(['fmc', 'panorama', 'appgate', 'opnsense'] as const)(
    'sits with the %s login, once, above the data to collect',
    (provider) => {
      const config = SOURCE_FORM_CONFIGS[provider];
      const names = sourceFormFields(config).map((f) => f.name);
      expect(names.filter((n) => n === 'verify_tls')).toHaveLength(1);

      const blockOf = (name: string) =>
        config.blocks.findIndex((b) => b.kind === 'fields' && b.fields.some((f) => f.name === name));
      const firstHeading = config.blocks.findIndex((b) => b.kind === 'heading');
      expect(blockOf('verify_tls')).toBeGreaterThan(blockOf('base_url'));
      expect(blockOf('verify_tls')).toBeLessThan(firstHeading);
    },
  );

  it('comes right after the FMC username and password', () => {
    const names = sourceFormFields(SOURCE_FORM_CONFIGS.fmc).map((f) => f.name);
    expect(names.slice(names.indexOf('username'), names.indexOf('username') + 3)).toEqual([
      'username',
      'secret',
      'verify_tls',
    ]);
  });
});
