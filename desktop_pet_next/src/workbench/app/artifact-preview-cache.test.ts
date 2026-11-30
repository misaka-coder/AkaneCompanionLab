import { afterEach, describe, expect, it, vi } from 'vitest';
import { createArtifactPreviewCache, PREVIEW_LIMITS, type PreviewMetadata, type PreviewSource } from './artifact-preview-cache';
import { projectEvents } from './projection';
const tick = async () => { for(let i=0;i<12;i++) await Promise.resolve(); };
const metadata = (size=8): PreviewMetadata => ({name:'test.png', size, mime_type:'image/png'});
function deferred<T>() { let resolve!: (value:T)=>void, reject!: (error:Error)=>void; const promise=new Promise<T>((yes,no)=>{resolve=yes;reject=no}); return {promise,resolve,reject}; }
const cleanups: (()=>void)[]=[];
afterEach(()=>{for(const fn of cleanups.splice(0)) fn(); vi.restoreAllMocks();});
function fixture(overrides: Partial<PreviewSource>={}, limits={ concurrent:2, entries:32, bytes:64, singleBytes:24 }) {
  let serial=0;
  const source: PreviewSource = { metadata: vi.fn(async()=>metadata()), image:vi.fn(async()=>`blob:${++serial}`), ...overrides };
  const revoke=vi.spyOn(URL,'revokeObjectURL').mockImplementation(()=>{});
  const cache=createArtifactPreviewCache(source,limits); cleanups.push(()=>cache.clear()); return {cache,source,revoke};
}
describe('scope-owned bounded artifact preview cache',()=>{
  it('projects image candidates only from recorded MIME or filename, never an artifact URL',()=>{
    const rows=[{handle:'a',name:'drawing.PNG'}, {handle:'b',name:'opaque',mime_type:'image/webp'},
      {handle:'c',name:'code.ts',url:'https://external/image.png'}, {handle:'d',name:'png.txt'}];
    const result=projectEvents([{sequence:1,type:'input',data:{artifacts:rows},run_id:'run',at:1,content_length:0}],
      {id:'character',name:'test',speaker:'test',kind:'character',status:'idle',archived:false,model:''});
    expect(result.resources.map(r=>r.imageCandidate)).toEqual([true,true,false,false]);
    expect(result.resources.every(r=>r.url===undefined && r.kind==='code')).toBe(true);
  });
  it('shares one producer and URL between thumbnail and viewer leases, retaining visible thumbnails on close',async()=>{
    const {cache,source,revoke}=fixture(); const thumbnail=cache.acquire('a',{retain:true}); const viewer=cache.acquire('a');
    await viewer.ready; expect(source.metadata).toHaveBeenCalledOnce(); expect(source.image).toHaveBeenCalledOnce();
    expect(viewer.state).toBe(thumbnail.state); viewer.release(); expect(thumbnail.state.url).toBe('blob:1'); expect(revoke).not.toHaveBeenCalled();
    thumbnail.release(); expect(cache.stats().bytes).toBe(8); cache.clear(); expect(revoke).toHaveBeenCalledWith('blob:1');
  });
  it('uses two slots and accounts in-flight reservation before metadata settles',async()=>{
    const pending=[deferred<PreviewMetadata>(),deferred<PreviewMetadata>(),deferred<PreviewMetadata>()]; let index=0;
    const {cache,source}=fixture({metadata:vi.fn(()=>pending[index++].promise)});
    const a=cache.acquire('a'), b=cache.acquire('b'), c=cache.acquire('c');
    expect(cache.stats()).toEqual({running:2,entries:3,bytes:48}); expect(source.metadata).toHaveBeenCalledTimes(2);
    pending[0].resolve(metadata()); await a.ready; await tick(); expect(source.metadata).toHaveBeenCalledTimes(3); expect(cache.stats().bytes).toBeLessThanOrEqual(64);
    pending[1].resolve(metadata()); pending[2].resolve(metadata()); await Promise.all([b.ready,c.ready]);
  });
  it('does not free a running slot or reservation on ignored abort and rejects late URL publication',async()=>{
    const first=deferred<string>(), second=deferred<string>(); let index=0;
    const {cache,source,revoke}=fixture({image:vi.fn(()=> ++index===1 ? first.promise : second.promise)});
    const a=cache.acquire('a'), b=cache.acquire('b'); await tick(); cache.clear(); const next=cache.acquire('next');
    expect(cache.stats().running).toBe(2); expect(next.state.status).toBe('queued'); expect(source.metadata).toHaveBeenCalledTimes(2);
    first.resolve('blob:stale'); await tick(); expect(revoke).toHaveBeenCalledWith('blob:stale'); expect(source.metadata).toHaveBeenCalledTimes(3);
    second.resolve('blob:later'); await next.ready; expect(a.state.url).toBeUndefined(); expect(b.state.url).toBeUndefined();
  });
  it('preserves pins while evicting least-recently-used released entries',async()=>{
    const {cache,revoke}=fixture({}, {concurrent:2,entries:2,bytes:64,singleBytes:24});
    const a=cache.acquire('a',{retain:true}); await a.ready; a.release();
    const b=cache.acquire('b',{retain:true}); await b.ready;
    const c=cache.acquire('c',{retain:true}); await c.ready; expect(revoke).toHaveBeenCalledWith('blob:1'); expect(b.state.status).toBe('ready');
    const denied=cache.acquire('d'); expect(denied.state.error).toBe('preview_cache_capacity'); expect(cache.stats().entries).toBe(2);
  });
  it('evicts unpinned bytes before reserving a full single-image budget',async()=>{
    const {cache,revoke}=fixture({metadata:async()=>metadata(24)});
    const a=cache.acquire('a',{retain:true}); await a.ready; a.release();
    const b=cache.acquire('b',{retain:true}); await b.ready;
    const c=cache.acquire('c'); await c.ready; expect(revoke).toHaveBeenCalledWith('blob:1'); expect(cache.stats().bytes).toBe(48);
  });
  it('settles explicit capacity error when all bytes are pinned and succeeds after release and retry',async()=>{
    const {cache}=fixture({metadata:async()=>metadata(24)});
    const a=cache.acquire('a',{retain:true}),b=cache.acquire('b',{retain:true}); await Promise.all([a.ready,b.ready]);
    const c=cache.acquire('c'); await c.ready; expect(c.state.error).toBe('preview_cache_capacity');
    a.release(); const retry=cache.acquire('c',{retry:true}); await retry.ready;
    expect(c.state.status).toBe('ready'); expect(cache.stats().bytes).toBe(48);
  });
  it('keeps failures without eager retries; explicit retry shares the same visible state',async()=>{
    let bad=true; const {cache,source}=fixture({image:vi.fn(async()=>{if(bad) throw Error('preview_integrity_mismatch'); return 'blob:valid';})});
    const a=cache.acquire('a',{retain:true}); await a.ready; expect(a.state.error).toBe('preview_integrity_mismatch');
    const b=cache.acquire('a'); await b.ready; expect(source.image).toHaveBeenCalledOnce();
    bad=false; const retry=cache.acquire('a',{retry:true}); await retry.ready;
    expect(a.state.url).toBe('blob:valid'); expect(retry.state).toBe(a.state); expect(a.state.error).toBeUndefined();
  });
  it('protects same-handle ABA on scope clear and settles closed leases without stale errors',async()=>{
    const old=deferred<PreviewMetadata>(); let index=0;
    const {cache}=fixture({metadata:()=>++index===1 ? old.promise : Promise.resolve(metadata())});
    const a=cache.acquire('same'); cache.clear(); const b=cache.acquire('same'); await b.ready;
    old.reject(Error('old_error')); await a.ready; await tick(); expect(b.state.status).toBe('ready'); expect(b.state.error).toBeUndefined();
    expect(a.state.status).toBe('released'); expect(cache.stats().running).toBe(0);
  });
  it('evicts a decoded-invalid URL so explicit retry fetches fresh verified bytes',async()=>{
    const {cache,source,revoke}=fixture(); const a=cache.acquire('opaque',{retain:true}); await a.ready;
    a.invalidate!(); expect(a.state.error).toBe('preview_decode_failed'); expect(revoke).toHaveBeenCalledWith('blob:1');
    expect(cache.stats().bytes).toBe(0); a.release();
    const retry=cache.acquire('opaque',{retain:true,retry:true}); await retry.ready;
    expect(retry.state.url).toBe('blob:2'); expect(source.image).toHaveBeenCalledTimes(2);
    a.invalidate!(); expect(retry.state.status).toBe('ready');
  });
  it('resolves ordinary files as metadata-only without image bytes or reservations',async()=>{
    const data={...metadata(),name:'notes.txt',mime_type:'text/plain',text:'notes'};
    const {cache,source}=fixture({metadata:async()=>data}); const a=cache.acquire('gen_opaque'); await a.ready;
    expect(a.state).toMatchObject({status:'ready',metadata:data}); expect(a.state.url).toBeUndefined();
    expect(source.image).not.toHaveBeenCalled(); expect(cache.stats().bytes).toBe(0);
  });
  it('publishes metadata before slow image bytes and preserves it on failure',async()=>{
    const pending=deferred<string>(); const {cache}=fixture({image:()=>pending.promise});
    const a=cache.acquire('gen_opaque'); await tick();
    expect(a.state).toMatchObject({status:'loading',metadata:metadata()});
    pending.reject(Error('preview_integrity_mismatch')); await a.ready;
    expect(a.state).toMatchObject({status:'error',metadata:metadata()});
  });
  it('rejects bad image sizes and oversized metadata without requesting image bytes',async()=>{
    for(const data of [metadata(25),metadata(0),metadata(NaN)]) {
      const {cache,source}=fixture({metadata:async()=>data}); const a=cache.acquire('a'); await a.ready;
      expect(a.state.status).toBe('error'); expect(source.image).not.toHaveBeenCalled(); cache.clear();
    }
    expect(PREVIEW_LIMITS).toEqual({concurrent:2,entries:32,bytes:67108864,singleBytes:25165824});
  });
});
