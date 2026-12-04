/** Presentation only: never replace the transport's structured failure. */
export function previewNotice(raw?: string): string {
  if (!raw) return '';
  const reason = raw.replace(/^Error:\s*/, '');
  if (/^(?:preview|artifact)_(?:integrity|hash|size)_mismatch$/.test(reason)) return '文件校验不一致，没有显示这份预览。请重新打开文件重试。';
  if (/(?:too_large|size_limit)/.test(reason)) return '文件超过内嵌预览的大小限制，可以打开原文件或另存为。';
  if (/cache_capacity/.test(reason)) return '当前预览空间不足，请关闭其他预览后重试，或打开原文件。';
  if (/decode_failed/.test(reason)) return '书桌无法解码这份文件，可以打开原文件查看。';
  if (/material_unavailable|not_found/.test(reason)) return '当前会话无法取得这份文件，请确认原文件仍然存在。';
  if (/unauthorized|forbidden|(?:^|\D)(?:401|403)(?:\D|$)/i.test(reason)) return '当前连接没有读取这个文件的权限，请检查书桌连接。';
  if (/[\u4e00-\u9fff]/.test(reason)) return reason;
  return '预览未能载入。请重新打开重试，或使用「打开原文件」。';
}
