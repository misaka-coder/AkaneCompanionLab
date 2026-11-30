import { describe, expect, it, vi } from 'vitest';
import { ref } from 'vue';
import { useCharacterAvatar, useCharacterPortrait, type CharacterAvatarPort, type CharacterPortraitPort } from './character-avatar';
const assets = (path = 'C:/approved/characters/avatar.png') => [{ id: 'outfit', name: 'Outfit', emotions: [{ id: 'a', name: 'A', path, sizeBytes: 1200 }] }];
function port(): CharacterAvatarPort {
  return { available: () => true, list: vi.fn(async () => assets()), convert: vi.fn(path => `asset://localhost/${encodeURIComponent(path)}`) };
}

function portraitPort(): CharacterPortraitPort {
  return {
    ...port(),
    registry: vi.fn(async () => [{ id: 'pack', profile: { appearance: { default_outfit: 'outfit', default_emotion: 'a' } } }]),
    decode: vi.fn(async () => {}),
  };
}
describe('manifest-selected portrait, independent of avatar first-image contract', () => {
  it('selects the exact bound manifest outfit and emotion, never another pack or first image', async () => {
    const p = portraitPort();
    p.registry = async () => [
      { id: 'other', profile: { appearance: { default_outfit: 'first', default_emotion: 'first' } } },
      { id: 'pack', profile: { appearance: { default_outfit: 'outfit', default_emotion: 'a' } } },
    ];
    p.list = async () => [{ id: 'first', name: 'first', emotions: assets('C:/wrong.png')[0].emotions },
      { ...assets('C:/selected.webp')[0], emotions: [{ ...assets('C:/wrong2.png')[0].emotions[0], id: 'first' }, ...assets('C:/selected.webp')[0].emotions] }];
    const portrait = useCharacterPortrait(ref('pack'), p); await settle();
    expect(p.convert).toHaveBeenCalledExactlyOnceWith('C:/selected.webp');
    expect(p.decode).toHaveBeenCalledOnce(); expect(portrait.url.value).toContain(encodeURIComponent('C:/selected.webp'));
    expect(portrait.error.value).toBe(''); portrait.dispose();
  });
  it('does not call native APIs when disconnected or non-native', async () => {
    for (const id of ['', 'pack']) {
      const p = portraitPort(); p.available = () => false;
      const portrait = useCharacterPortrait(ref(id), p); await settle();
      expect(p.registry).not.toHaveBeenCalled(); expect(p.list).not.toHaveBeenCalled();
      expect(portrait.error.value).toContain('纯渐变'); expect(portrait.loading.value).toBe(false); portrait.dispose();
    }
  });
  it('does not borrow another manifest or invent missing default identifiers', async () => {
    for (const profile of [undefined, {}, { appearance: { default_outfit: 'outfit' } }, { appearance: { default_emotion: 'a' } }]) {
      const p = portraitPort(); p.registry = async () => [{ id: 'pack', profile }];
      const portrait = useCharacterPortrait(ref('pack'), p); await settle();
      expect(p.convert).not.toHaveBeenCalled(); expect(portrait.url.value).toBe('');
      expect(portrait.error.value).toContain('未配置'); portrait.dispose();
    }
    const p = portraitPort(), portrait = useCharacterPortrait(ref('unknown'), p); await settle();
    expect(p.convert).not.toHaveBeenCalled(); expect(portrait.url.value).toBe(''); portrait.dispose();
  });
  it('missing configured image never falls back to another valid image', async () => {
    for (const defaults of [{ default_outfit: 'absent', default_emotion: 'a' }, { default_outfit: 'outfit', default_emotion: 'absent' }]) {
      const p = portraitPort(); p.registry = async () => [{ id: 'pack', profile: { appearance: defaults } }];
      const portrait = useCharacterPortrait(ref('pack'), p); await settle();
      expect(p.convert).not.toHaveBeenCalled(); expect(portrait.error.value).toContain('缺失'); portrait.dispose();
    }
  });
  it('rejects unsupported, empty, nonfinite and oversized configured images', async () => {
    for (const [path, sizeBytes] of [['a.svg', 12], ['a.png', 0], ['a.png', NaN], ['a.png', 25 * 1024 * 1024]] as const) {
      const p = portraitPort(); p.list = async () => [{ ...assets()[0], emotions: [{ ...assets(path)[0].emotions[0], sizeBytes }] }];
      const portrait = useCharacterPortrait(ref('pack'), p); await settle();
      expect(p.convert).not.toHaveBeenCalled(); expect(portrait.url.value).toBe(''); portrait.dispose();
    }
  });
  it('clears identity immediately and old catalog results cannot overwrite the latest selection', async () => {
    const pending: Array<(value: Awaited<ReturnType<CharacterPortraitPort['list']>>) => void> = [];
    const p = portraitPort(); p.list = () => new Promise(resolve => pending.push(resolve));
    const id = ref('pack'), portrait = useCharacterPortrait(id, p);
    pending[0](assets('C:/initial.png')); await settle(); expect(portrait.url.value).not.toBe('');
    id.value = 'other'; expect(portrait.url.value).toBe(''); id.value = 'pack';
    pending[2](assets('C:/current.png')); await settle(); pending[1](assets('C:/stale.png')); await settle();
    expect(portrait.url.value).toContain(encodeURIComponent('C:/current.png')); portrait.dispose();
  });
  it('rejects unresolved first A after an A-B-A switch, despite identical pack ID', async () => {
    const pending: Array<(value: Awaited<ReturnType<CharacterPortraitPort['list']>>) => void> = [];
    const p = portraitPort(); p.list = () => new Promise(resolve => pending.push(resolve));
    const id = ref('pack'), portrait = useCharacterPortrait(id, p);
    id.value = 'other'; id.value = 'pack';
    pending[2](assets('C:/current.png')); await settle();
    pending[0](assets('C:/old-A.png')); pending[1](assets('C:/old-B.png')); await settle();
    expect(p.convert).toHaveBeenCalledExactlyOnceWith('C:/current.png');
    expect(portrait.url.value).toContain(encodeURIComponent('C:/current.png')); portrait.dispose();
  });
  it('rejects late decode success/failure even if the decoder ignores abort; disposal prevents writes', async () => {
    const pending: Array<{ resolve(): void; reject(e: Error): void; signal: AbortSignal }> = [];
    const p = portraitPort(); p.decode = (_url, signal) => new Promise((resolve, reject) => pending.push({ resolve, reject, signal }));
    const id = ref('pack'), portrait = useCharacterPortrait(id, p); await settle();
    const old = pending[0]; id.value = ''; expect(old.signal.aborted).toBe(true);
    id.value = 'pack'; await settle(); pending[1].resolve(); await settle(); const current = portrait.url.value;
    old.reject(Error('private path')); await settle(); expect(portrait.error.value).toBe(''); expect(portrait.url.value).toBe(current);
    const work = portrait.reload(); await settle(); portrait.dispose(); pending[2].resolve(); await work;
    expect(portrait.url.value).toBe(''); expect(portrait.loading.value).toBe(false);
    await portrait.reload(); expect(pending).toHaveLength(3);
  });
  it('failed registry or decoding hides private details and is recoverable on reload', async () => {
    for (const step of ['registry', 'decode'] as const) {
      const p = portraitPort(), original = p[step];
      p[step] = vi.fn().mockRejectedValueOnce(Error('C:/private/secret')).mockImplementation(original);
      const portrait = useCharacterPortrait(ref('pack'), p); await settle();
      expect(portrait.error.value).toContain('失败'); expect(portrait.error.value).not.toContain('private'); expect(portrait.url.value).toBe('');
      await portrait.reload(); expect(portrait.url.value).not.toBe(''); expect(portrait.error.value).toBe(''); portrait.dispose();
    }
  });
});
const settle = async () => { await Promise.resolve(); await Promise.resolve(); };
describe('verified character pack avatar', () => {
  it('does not query for browser/fixture or absent verified pack', async () => {
    const p = port(); p.available = () => false;
    const avatar = useCharacterAvatar(ref('bound'), p); await settle(); expect(p.list).not.toHaveBeenCalled(); avatar.dispose();
    p.available = () => true;
    const empty = useCharacterAvatar(ref(''), p); await settle(); expect(p.list).not.toHaveBeenCalled(); empty.dispose();
  });
  it('passes exact verified id to native catalogue and converts only returned raster asset', async () => {
    const p = port(), avatar = useCharacterAvatar(ref('real-pack'), p); await settle();
    expect(p.list).toHaveBeenCalledWith('real-pack'); expect(p.convert).toHaveBeenCalledWith('C:/approved/characters/avatar.png');
    expect(avatar.url.value).toMatch(/^asset:/); avatar.dispose();
  });
  it('clears old identity immediately and rejects late old success', async () => {
    let resolve!: (a: ReturnType<typeof assets>) => void;
    const p = port(); p.list = vi.fn((id: string) => id === 'old' ? new Promise<ReturnType<typeof assets>>(r => { resolve = r; }) : Promise.resolve(assets('C:/new.webp')));
    const id = ref('old'), avatar = useCharacterAvatar(id, p); id.value = 'new'; await settle();
    resolve(assets('C:/old.png')); await settle(); expect(avatar.url.value).toContain(encodeURIComponent('C:/new.webp')); avatar.dispose();
  });
  it('rejects an A-B-A response from the first A request', async () => {
    const pending: Array<(value: ReturnType<typeof assets>) => void> = [];
    const p = port(); p.list = () => new Promise(resolve => pending.push(resolve));
    const id = ref('A'), avatar = useCharacterAvatar(id, p);
    id.value = 'B'; id.value = 'A';
    pending[2](assets('C:/current.png')); await settle();
    pending[0](assets('C:/stale.png')); pending[1](assets('C:/other.png')); await settle();
    expect(avatar.url.value).toContain(encodeURIComponent('C:/current.png')); avatar.dispose();
  });
  it('late old failure cannot overwrite new identity success or loading', async () => {
    let reject!: (e: Error) => void;
    const p = port(); p.list = vi.fn((id: string) => id === 'old' ? new Promise<ReturnType<typeof assets>>((_r, r) => { reject = r; }) : Promise.resolve(assets()));
    const id = ref('old'), avatar = useCharacterAvatar(id, p); id.value = 'new'; await settle();
    reject(Error('private path')); await settle(); expect(avatar.error.value).toBe(''); expect(avatar.loading.value).toBe(false); expect(avatar.url.value).not.toBe(''); avatar.dispose();
  });
  it('clear/dispose prevent late results and do not revoke asset protocol URLs', async () => {
    let resolve!: (a: ReturnType<typeof assets>) => void;
    const p = port(); p.list = () => new Promise(r => { resolve = r; });
    const id = ref('old'), avatar = useCharacterAvatar(id, p); id.value = ''; resolve(assets()); await settle(); expect(avatar.url.value).toBe('');
    id.value = 'new'; avatar.dispose(); resolve(assets()); await settle(); expect(avatar.url.value).toBe(''); expect(avatar.loading.value).toBe(false);
  });
  it('failed lookup is recoverable and errors do not leak native paths', async () => {
    const p = port(); p.list = vi.fn().mockRejectedValueOnce(Error('C:/private/secret')).mockResolvedValueOnce(assets());
    const avatar = useCharacterAvatar(ref('pack'), p); await settle(); expect(avatar.error.value).not.toContain('private'); expect(avatar.url.value).toBe('');
    await avatar.reload(); expect(avatar.url.value).not.toBe(''); expect(avatar.error.value).toBe(''); avatar.dispose();
  });
  it('missing/unsupported/oversized images show initial without conversion', async () => {
    const p = port(); p.list = async () => [{ ...assets()[0], emotions: [...assets('a.svg')[0].emotions, { ...assets()[0].emotions[0], sizeBytes: 25 * 1024 * 1024 }] }];
    const avatar = useCharacterAvatar(ref('pack'), p); await settle(); expect(avatar.url.value).toBe(''); expect(p.convert).not.toHaveBeenCalled(); expect(avatar.error.value).not.toBe(''); avatar.dispose();
  });
});
