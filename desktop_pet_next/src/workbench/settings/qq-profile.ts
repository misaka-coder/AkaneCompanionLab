/** Public fields of the portable profile; tokens/paths never enter this form. */
export interface QqProfileInput {
  botQq: string;
  masterQq: string;
  onebotPort: number;
}

export interface QqProfile extends QqProfileInput {
  enabled: boolean;
  requiresRestart: boolean;
}

const account = /^[0-9]{5,20}$/;
const validPort = (n: unknown): n is number => typeof n === 'number' && Number.isInteger(n) && n >= 1 && n <= 65535;

export function validateQqProfile(input: QqProfileInput, backendPort: number | null): string {
  if (!account.test(input.botQq)) return '请填写用来登录 NapCat 的机器人 QQ 号（5 至 20 位数字）。';
  if (input.masterQq && !account.test(input.masterQq)) return '主人 QQ 号请填 5 至 20 位数字，或留空。';
  if (input.masterQq === input.botQq) return '主人 QQ 号不能和机器人 QQ 号相同。';
  if (!validPort(input.onebotPort)) return 'OneBot 端口必须是 1 至 65535 的整数。';
  if (input.onebotPort === backendPort) return 'OneBot 不能占用当前后端端口。';
  return '';
}

export function readQqProfile(raw: unknown): QqProfile | null {
  if (!raw || typeof raw !== 'object') return null;
  const r = raw as Record<string, unknown>;
  if (r.ok !== true || typeof r.enabled !== 'boolean' || typeof r.requiresRestart !== 'boolean' ||
      typeof r.botQq !== 'string' || (r.botQq !== '' && !account.test(r.botQq)) ||
      typeof r.masterQq !== 'string' || (r.masterQq !== '' && !account.test(r.masterQq)) || !validPort(r.onebotPort)) return null;
  return { enabled: r.enabled, botQq: r.botQq, masterQq: r.masterQq, onebotPort: r.onebotPort, requiresRestart: r.requiresRestart };
}

/** Accept only machine codes from a profile failure, never subprocess output. */
export function qqProfileReason(raw: unknown): string {
  const reason = raw && typeof raw === 'object' && 'reason' in raw ? raw.reason : null;
  return typeof reason === 'string' && /^[a-z0-9_]{1,80}$/.test(reason) ? reason : 'local_qq_unreadable';
}
