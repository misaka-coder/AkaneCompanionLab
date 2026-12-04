import type { HostState } from './api';

export type FileAction = 'open' | 'save_as' | 'save_desktop';
export type FileResult = { status: 'saved'; path: string } | { status: 'opened' } | { status: 'cancelled' };
type Invoke = (command: string, args: Record<string, unknown>) => Promise<unknown>;

export function fileAction(action: string): FileAction {
  if (action === 'open' || action === 'save_as' || action === 'save_desktop') return action;
  throw Error('不支持此文件操作。');
}

// Map only known codes. Native network/OS errors can contain backend URLs or private cache paths.
export function fileErrorMessage(error: unknown, action: FileAction | 'reveal_saved'): string {
  const reason = error instanceof Error ? error.message : typeof error === 'string' ? error : '';
  const code = reason.split(':', 1)[0];
  if (code === 'content_not_found') {
    const status = /^content_not_found: HTTP (\d{3})\b/.exec(reason)?.[1];
    if (status === '401' || status === '403') return '当前会话没有读取原文件的权限，请重新连接书桌。';
    if (status === '404' || status === '410') return '此会话的原文件已不可用，可能已移动、删除或不再共享。';
    if (status === '413') return '原文件超过下载大小限制。';
    return '文件服务未能提供原文件，请稍后重试。';
  }
  switch (code) {
    case 'missing_admin_token': return '缺少文件读取授权，请检查实例配置并重新连接。';
    case 'invalid_artifact_handle': return '文件标识无效，请重新选择文件。';
    case 'artifact_instance_mismatch': case 'workspace_binding_changed': case 'backend_instance_verification_failed':
      return '无法确认文件来自当前实例，请重新连接后再试。';
    case 'artifact_size_rejected': return '文件为空或超过 300 MiB 下载上限。';
    case 'artifact_size_missing': case 'artifact_size_mismatch': case 'artifact_hash_missing': case 'artifact_hash_mismatch': case 'artifact_mime_mismatch':
      return '原文件完整性校验未通过，已停止操作。';
    case 'content_fetch': case 'content_read': return '未能完整下载原文件，请检查连接后重试。';
    case 'save_dialog_failed': case 'save_dialog_unavailable': return '无法打开系统的“另存为”窗口。';
    case 'save_path_invalid': case 'save_write_failed': return '无法写入所选位置，请检查文件占用、目录权限和剩余空间。';
    case 'saved_path_unregistered': return '此保存记录已失效，请在资源管理器中查看文件。';
    case 'saved_file_missing': return '已保存的文件不在原位置，可能已移动或删除。';
    case 'file_receipt_invalid': return '未收到有效的文件操作回执，无法确认结果。';
    default: return action === 'open' ? '无法打开原文件，请检查系统默认应用和文件权限。'
      : action === 'reveal_saved' ? '无法打开已保存文件的位置。' : '无法确认文件已保存，请检查目标目录。';
  }
}

export async function runFileAction(invoke: Invoke, state: HostState, handle: string, name: string, action: FileAction, agentId: string): Promise<FileResult> {
  try {
    const value = await invoke('open_workspace_item', {
      handle, workbench: true, characterPackId: state.characterPackId, agentId,
      fileName: name, action, itemType: handle.startsWith('gen_') ? 'generated' : 'attachments',
      backendUrl: state.backendUrl, botId: state.boundBotId, userId: state.sessionId,
      sessionId: state.sessionId, realUserId: state.profileUserId,
    });
    const result = value as Record<string, unknown> | null;
    if (action === 'save_as' && result?.action === action && result.ok === false && result.cancelled === true) return { status: 'cancelled' };
    if (result?.ok !== true) throw Error(typeof result?.reason === 'string' ? result.reason : 'file_receipt_invalid');
    if (action === 'open' && result.action === action) return { status: 'opened' };
    // Desktop export uses the existing ExportedWorkspaceFile receipt (no action field).
    if ((action === 'save_desktop' ? result.action === undefined : action === 'save_as' && result.action === action)
        && typeof result.path === 'string' && result.path.trim()) return { status: 'saved', path: result.path };
    throw Error('file_receipt_invalid');
  } catch (error) { throw Error(fileErrorMessage(error, action)); }
}

export async function revealSavedFile(invoke: Invoke, path: string): Promise<void> {
  try { await invoke('reveal_saved_workbench_file', { path }); }
  catch (error) { throw Error(fileErrorMessage(error, 'reveal_saved')); }
}
