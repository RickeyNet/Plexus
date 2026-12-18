import { describe, expect, it } from 'vitest';

import { deviceMapPath } from './mapPath';

describe('deviceMapPath', () => {
  it('opens the map on the device', () => {
    expect(deviceMapPath(40)).toBe('/topology?host=40');
    expect(deviceMapPath('7')).toBe('/topology?host=7');
  });

  it('can ask for the neighbors too', () => {
    expect(deviceMapPath(40, true)).toBe('/topology?host=40&neighbors=1');
  });
});
