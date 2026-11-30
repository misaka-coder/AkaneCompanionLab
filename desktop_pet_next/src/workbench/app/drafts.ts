/** Only composer text lives here; keys include the trusted connection and Agent. */
export const draftKey = (scope: string, agent: string) => `akane.workbench.draft:${scope}:${agent}`;
export function readDraft(key: string, storage?: Pick<Storage, 'getItem'>) {
  try { return {text:(storage ?? localStorage).getItem(key) || '', error:''}; }
  catch { return {text:'', error:'无法读取本机草稿。'}; }
}
export function writeDraft(key: string, text: string, storage?: Pick<Storage, 'setItem' | 'removeItem'>) {
  try { const target = storage ?? localStorage; if (text) target.setItem(key, text); else target.removeItem(key); return ''; }
  catch { return '草稿暂时无法保存到本机，请保留输入内容。'; }
}
