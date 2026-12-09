import { describe, expect, it } from 'vitest';

import { ApiError } from '@/api/client';

import { sourceSaveFailure } from './sourceSave';

const SCOPE_MESSAGE = "Sync Scope: unknown key 'section'; this provider accepts site, tenant, vrf, within";

describe('sourceSaveFailure', () => {
  it('puts a refused Sync Scope under its field', () => {
    const err = new ApiError(
      400,
      {
        ok: false,
        error: { code: 'http_error', message: SCOPE_MESSAGE },
        detail: { message: SCOPE_MESSAGE, fields: { sync_scope: SCOPE_MESSAGE } },
      },
      `400 ${SCOPE_MESSAGE}`,
    );
    expect(sourceSaveFailure(err)).toEqual({ syncScope: SCOPE_MESSAGE });
  });

  it("shows any other failure above the form, in the server's words", () => {
    const err = new ApiError(
      400,
      { ok: false, error: { code: 'http_error', message: 'Unsupported IPAM provider' } },
      '400 Unsupported IPAM provider',
    );
    expect(sourceSaveFailure(err)).toEqual({ message: 'Unsupported IPAM provider' });
    expect(sourceSaveFailure(new Error('Network unreachable'))).toEqual({ message: 'Network unreachable' });
  });
});
