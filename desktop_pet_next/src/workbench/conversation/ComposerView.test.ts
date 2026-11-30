import { effectScope, nextTick, proxyRefs, reactive } from 'vue';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ComposerView from './ComposerView.vue';
import type { SessionView } from '../app/models';
import { draftKey } from '../app/drafts';

// Vitest's node build compiles SFCs for SSR. Exercise the actual setup state;
// the browser smoke exercises the template, controls, and real App/transport.
vi.mock('vue', async importOriginal => ({ ...await importOriginal<typeof import('vue')>(), useSSRContext: () => ({ modules: new Set() }) }));
const cleanups: (() => void)[] = [];
afterEach(() => { cleanups.splice(0).forEach(f => f()); vi.unstubAllGlobals(); });
const session = (id: string): SessionView => ({ id, name: id, speaker: id, kind: id === 'character' ? 'character' : 'agent', status: 'running', runId: 'run-' + id, archived: false, model: '' });
function fixture() {
  const storage = new Map<string, string>();
  vi.stubGlobal('localStorage', { getItem: (key: string) => storage.get(key) ?? null, setItem: (key: string, text: string) => storage.set(key, text), removeItem: (key: string) => storage.delete(key) });
  const props = reactive({ session: session('character'), draftScope: 'scope', demo: true, attachments: [] as string[] });
  const sends: { text: string; done: (ok: boolean, error?: string, clearDraft?: boolean) => void }[] = [];
  const scope = effectScope();
  const vm = proxyRefs(scope.run(() => (ComposerView as any).setup(props, {
    emit: (event: string, text: string, done: typeof sends[number]['done']) => { if (event === 'send') sends.push({ text, done }); }, expose() {},
  })) as Record<string, any>);
  cleanups.push(() => scope.stop());
  return { props, sends, storage, vm };
}

describe('Composer submission ownership', () => {
  it('allows B while A waits, keeps A guarded after returning, and settles only its original key', async () => {
    const { props, sends, storage, vm } = fixture(); vm.draft = 'A text'; vm.submit(); vm.submit();
    expect(sends).toHaveLength(1);
    props.session = session('b'); vm.draft = 'B text';
    expect(vm.pending).toBe(false); vm.submit(); expect(sends).toHaveLength(2);
    props.session = session('character');
    expect(vm.pending).toBe(true); vm.submit(); expect(sends).toHaveLength(2);
    sends[1].done(true); expect(vm.pending).toBe(true); expect(vm.draft).toBe('A text');
    sends[0].done(true); expect(vm.draft).toBe(''); expect(storage.has(draftKey('scope', 'b'))).toBe(false);
    await nextTick();
  });

  it('isolates failure and pending by scope, preserves drafts, and ignores duplicate callbacks', () => {
    const { props, sends, vm } = fixture(); vm.draft = 'old scope'; vm.submit();
    props.draftScope = 'new-scope'; vm.draft = 'new scope'; vm.submit();
    sends[0].done(false, 'old request failed'); expect(vm.sendError).toBeUndefined(); expect(vm.pending).toBe(true);
    sends[1].done(false, 'new request failed'); expect(vm.sendError).toBe('new request failed'); expect(vm.draft).toBe('new scope');
    vm.submit(); sends[1].done(true); expect(vm.pending).toBe(true); expect(vm.draft).toBe('new scope');
    props.draftScope = 'scope'; expect(vm.sendError).toBe('old request failed'); expect(vm.draft).toBe('old scope');
  });

  it('keeps edited text and keeps same text when attachments changed during acceptance', () => {
    const { sends, vm } = fixture(); vm.draft = 'submitted'; vm.submit(); vm.draft = 'next draft';
    sends[0].done(true); expect(vm.draft).toBe('next draft');
    vm.submit(); sends[1].done(true, undefined, false); expect(vm.draft).toBe('next draft'); expect(vm.pending).toBe(false);
  });

  it('never interprets attachment-only input as primary stop and keeps explicit stop available', () => {
    const { props, sends, vm } = fixture(); props.attachments = ['notes.md'];
    expect(vm.attachmentOnly).toBe(true); expect(vm.primaryStop).toBe(false); expect(vm.canStop).toBe(true);
    vm.submit(); expect(sends).toHaveLength(0);
    props.attachments = []; expect(vm.primaryStop).toBe(true);
    props.session.archived = true; vm.draft = 'archived'; vm.submit(); expect(sends).toHaveLength(0);
  });
  it('preserves normal text paste and emits clipboard files without submitting', () => {
    const { props, sends } = fixture(); props.demo=false;
    const emit = vi.fn();
    const scope=effectScope();
    const setup=proxyRefs(scope.run(() => (ComposerView as any).setup(props,{emit,expose(){}})) as Record<string,any>);
    cleanups.push(()=>scope.stop());
    const preventDefault=vi.fn();
    setup.paste({clipboardData:{files:[],getData:()=> 'text'},preventDefault});
    expect(preventDefault).not.toHaveBeenCalled(); expect(emit).not.toHaveBeenCalled();
    const file=new File(['pixels'],'paste.png',{type:'image/png'});
    setup.paste({clipboardData:{files:[file],getData:()=>''},preventDefault});
    expect(preventDefault).toHaveBeenCalledOnce(); expect(emit).toHaveBeenCalledWith('files',[file]);
    expect(sends).toHaveLength(0);
    props.session.archived=true; emit.mockClear();
    setup.paste({clipboardData:{files:[file],getData:()=>''},preventDefault}); expect(emit).not.toHaveBeenCalled();
  });
});
