import { describe, expect, it, vi } from 'vitest';
import { createPromptEditor, type PromptItem, type PromptSnapshot } from './custom-prompts';

const row = (id = 'a'): PromptItem => ({ id, revision: 3, title: '风格', text: '先给结论', keep_on_compaction: true });
const snap = (): PromptSnapshot => ({ok: true, templates: [row('t')], active: [row()], templates_revision: 7, active_revision: 9});
function fixture() {
  const e = createPromptEditor(), read = vi.fn(async () => snap()), write = vi.fn(async (_input: unknown) => ({ok: true}));
  e.reset({read, write}); return {e, read, write};
}
function deferred<T>() { let resolve!: (v: T) => void; const promise = new Promise<T>(r => { resolve = r; }); return { resolve, promise }; }
describe('custom prompt editor', () => {
  it('stores a template without applying, keeps draft, and defaults retention off', async () => {
    const {e, read, write} = fixture(); await e.refresh(); e.state.draft.text = '先列提纲'; await e.submit(true);
    expect(write.mock.calls).toEqual([[{action:'save_template', title:'先列提纲',text:'先列提纲',keep_on_compaction:false,expected_revision:7}]]);
    expect(read).toHaveBeenCalledTimes(2); expect(e.state.draft.text).toBe('先列提纲');
  });
  it('copies a template and applies an independent edited snapshot to the active revision', async () => {
    const {e, write} = fixture(); await e.refresh(); e.choose(e.state.snapshot!.templates[0]); expect(write).not.toHaveBeenCalled();
    e.state.draft.text += '！'; e.state.draft.keep_on_compaction = false; await e.submit();
    expect(write).toHaveBeenCalledWith({action:'apply',title:'风格',text:'先给结论！',keep_on_compaction:false,expected_revision:9});
    expect(e.state.snapshot!.templates[0].keep_on_compaction).toBe(true); expect(e.state.draft.text).toBe('');
  });
  it('updates and ends exact active ID, deletes exact template using a different revision', async () => {
    const {e, write} = fixture(); await e.refresh(); e.choose(row(), true); e.state.draft.text = '细说'; await e.submit(); await e.end('a'); await e.remove('t');
    expect(write.mock.calls.map(([b]) => b)).toEqual([{action:'update',id:'a',title:'风格',text:'细说',keep_on_compaction:true,expected_revision:9},
      {action:'end',id:'a',expected_revision:9},{action:'delete_template',id:'t',expected_revision:7}]);
  });
  it('reads after CAS rejection, detaching the draft if its original changed', async () => {
    const {e, read, write} = fixture(); await e.refresh(); e.choose(row(), true); e.state.draft.text = '在编辑';
    write.mockRejectedValueOnce({code:'custom_prompt_revision_conflict',outcome:'rejected'});
    read.mockResolvedValueOnce({...snap(),active_revision:10,active:[{...row(), revision:4}]}); await e.submit();
    expect(e.state.editing).toBe(''); expect(e.state.draft.text).toBe('在编辑'); expect(e.state.notice).toContain('列表已变化'); expect(write).toHaveBeenCalledTimes(1);
  });
  it('fails closed after unconfirmed write and failed reread; retries read only', async () => {
    const {e, read, write} = fixture(); await e.refresh(); write.mockRejectedValueOnce(Error('lost')); read.mockRejectedValueOnce(Error('down'));
    await e.end('a'); expect(e.state.notice).toContain('未确认'); expect(e.state.snapshot).toBeNull(); await e.end('a'); await e.refresh();
    expect(write).toHaveBeenCalledTimes(1); expect(read).toHaveBeenCalledTimes(3); expect(e.state.snapshot).toEqual(snap());
  });
  it('rejects partial snapshots rather than presenting a fictitious empty list', async () => {
    const {e, read} = fixture(); read.mockResolvedValueOnce({...snap(), active:[{...row(), keep_on_compaction:undefined}]} as unknown as PromptSnapshot);
    await e.refresh(); expect(e.state.snapshot).toBeNull(); expect(e.state.error).toBeTruthy();
  });
  it('ignores late reads, clears old text on switch, never follows a retired write with a read', async () => {
    const {e, read, write} = fixture(); const d = deferred<PromptSnapshot>(); read.mockReturnValueOnce(d.promise);
    const pending=e.refresh(); e.reset({read,write}); d.resolve(snap()); await pending; expect(e.state.snapshot).toBeNull();
    await e.refresh(); const ack=deferred<{ok:true}>(); write.mockReturnValueOnce(ack.promise); e.choose(row(),true);
    const mutation=e.submit(); await e.submit(); expect(write).toHaveBeenCalledTimes(1); e.reset({read,write}); ack.resolve({ok:true}); await mutation;
    expect(read).toHaveBeenCalledTimes(2); expect(e.state.snapshot).toBeNull(); expect(e.state.draft.text).toBe(''); expect(e.state.notice).toBe('');
  });
});
