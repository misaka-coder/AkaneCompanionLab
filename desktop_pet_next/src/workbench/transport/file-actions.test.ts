import { describe, expect, it, vi } from 'vitest';
import { fileAction, revealSavedFile, runFileAction } from './file-actions';

const state = { backendUrl: 'http://fixture', boundBotId: 'bot', instanceId: 'instance', characterPackId: 'pack', sessionId: 'desktop', profileUserId: 'owner' };
const path = 'D:\\我的文件\\报告 (2).pdf';
describe('authorized native workbench file bridge', () => {
  it('keeps the selected identity and opaque handle; no target path comes from the page', async () => {
    const invoke = vi.fn().mockResolvedValue({ok:true, action:'save_as', path});
    expect(await runFileAction(invoke, state, 'gen_003', '报告.pdf', 'save_as', 'worker')).toEqual({status:'saved', path});
    expect(invoke.mock.calls).toEqual([['open_workspace_item', {
      handle:'gen_003', fileName:'报告.pdf', itemType:'generated', action:'save_as', workbench:true,
      backendUrl:'http://fixture', botId:'bot', characterPackId:'pack', userId:'desktop', sessionId:'desktop', realUserId:'owner', agentId:'worker',
    }]]);
    expect(() => fileAction('stage')).toThrow('不支持');
  });
  it('keeps desktop export, open, and cancellation distinct; fails closed on ambiguous receipts', async () => {
    const run = (receipt: unknown, action: 'open'|'save_as'|'save_desktop') => runFileAction(async () => receipt, state, 'file_01', '文档', action, '');
    expect(await run({ok:true,path},'save_desktop')).toEqual({status:'saved',path});
    expect(await run({ok:true,action:'open'},'open')).toEqual({status:'opened'});
    expect(await run({ok:false,action:'save_as',cancelled:true},'save_as')).toEqual({status:'cancelled'});
    for (const bad of [undefined, {ok:true}, {ok:true,action:'save_as',local_path:path}, {ok:true,action:'open',path}, {ok:false,cancelled:true}]) {
      await expect(run(bad, 'save_as')).rejects.toThrow('无法确认结果');
    }
  });
  it.each([
    ['content_not_found: HTTP 403 Forbidden', '权限'], ['content_not_found: HTTP 404 Not Found', '已不可用'],
    ['artifact_hash_mismatch', '完整性'], ['artifact_size_rejected', '300 MiB'], ['save_dialog_failed', '另存为'],
    ['save_write_failed', '目录权限'], ['content_fetch: http://private-backend/?file=private', '检查连接'],
  ])('maps %s without exposing original network errors', async (reason, friendly) => {
    const invoke = vi.fn().mockRejectedValue(reason);
    const op = runFileAction(invoke, state, 'file_01', 'report', 'save_as', '');
    await expect(op).rejects.toThrow(friendly);
    await expect(op).rejects.not.toThrow(reason);
  });
  it('asks native to reveal the saved destination, not to redownload the handle', async () => {
    const invoke = vi.fn().mockResolvedValue(null);
    await revealSavedFile(invoke,path);
    expect(invoke).toHaveBeenCalledWith('reveal_saved_workbench_file',{path});
    invoke.mockRejectedValue('saved_path_unregistered');
    await expect(revealSavedFile(invoke,'D:\\elsewhere')).rejects.toThrow('记录已失效');
  });
});
