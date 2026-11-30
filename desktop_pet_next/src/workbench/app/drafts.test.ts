import { describe, expect, it } from 'vitest';
import { draftKey, readDraft, writeDraft } from './drafts';
describe('scoped durable workbench drafts', () => {
  it('restores only the exact instance/Bot/person/character/Agent and removes accepted text', () => {
    const rows = new Map<string,string>();
    const storage = {getItem:(k:string)=>rows.get(k) ?? null,setItem:(k:string,v:string)=>{rows.set(k,v);},removeItem:(k:string)=>{rows.delete(k);}};
    const scope = ['local','bot','alice','desktop','cecilia'];
    const key = draftKey(JSON.stringify(scope),'agent-one');
    expect(writeDraft(key,'# raw * draft',storage)).toBe('');
    expect(readDraft(key,storage).text).toBe('# raw * draft');
    for(let i=0;i<scope.length;i++) {
      const other=[...scope]; other[i]='other';
      expect(readDraft(draftKey(JSON.stringify(other),'agent-one'),storage).text).toBe('');
    }
    expect(readDraft(draftKey(JSON.stringify(scope),'agent-two'),storage).text).toBe('');
    writeDraft(key,'',storage); expect(rows.size).toBe(0);
  });
  it('reports unavailable local storage without breaking the composer', () => {
    const fail=()=>{throw Error('denied');};
    expect(readDraft('k',{getItem:fail}).error).toContain('无法');
    expect(writeDraft('k','text',{setItem:fail,removeItem:fail})).toContain('无法');
  });
});
