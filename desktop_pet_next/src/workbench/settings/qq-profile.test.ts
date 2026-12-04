import { describe, expect, it } from 'vitest';
import { qqProfileReason, readQqProfile, validateQqProfile } from './qq-profile';

const fresh = { enabled: true, botQq: '', masterQq: '', onebotPort: 3003, requiresRestart: false };
describe('portable QQ profile boundary', () => {
  it('accepts fresh or explicitly disabled profiles without adding credentials', () => {
    expect(readQqProfile({ ...fresh, ok: true, webhookSecret: 'never copy' })).toEqual(fresh);
    expect(readQqProfile({ ...fresh, enabled: false, ok: true })?.enabled).toBe(false);
  });
  it('never treats incomplete, unsafe or unsuccessful observations as writable profiles', () => {
    for (const patch of [{ ok: false }, { requiresRestart: undefined }, { onebotPort: 0 }, { masterQq: 'invalid' }]) {
      expect(readQqProfile({ ...fresh, ok: true, ...patch })).toBeNull();
    }
    expect(qqProfileReason({ reason: 'token=never copy' })).toBe('local_qq_unreadable');
  });
  it('validates account identity and loopback port with no master required', () => {
    const valid = { botQq: '0012345', masterQq: '', onebotPort: 65535 };
    expect(validateQqProfile(valid, 9999)).toBe('');
    for (const patch of [{botQq:''}, {botQq:'1234'}, {botQq:'ab12345'}, {masterQq:'123'}, {masterQq:valid.botQq}, {onebotPort:0}, {onebotPort:9.1}, {onebotPort:65536}, {onebotPort:9999}]) {
      expect(validateQqProfile({...valid,...patch},9999)).not.toBe('');
    }
  });
});
