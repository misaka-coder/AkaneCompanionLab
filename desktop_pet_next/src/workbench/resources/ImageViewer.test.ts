import { effectScope, markRaw, nextTick, proxyRefs, reactive } from 'vue';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ImageViewer from './ImageViewer.vue';

vi.mock('vue', async original => ({ ...await original<typeof import('vue')>(),
  onMounted: vi.fn(), onBeforeUnmount: vi.fn(), useSSRContext: () => ({ modules: new Set() }) }));
const cleanups: (()=>void)[]=[];
afterEach(()=>cleanups.splice(0).forEach(f=>f()));
function fixture() {
  const props = reactive({ resource: {id:'image',name:'image.png',path:'',kind:'image' as const,description:'',content:'',url:'blob:verified',error:''},demo:false });
  const events: any[][]=[]; const scope=effectScope();
  const vm=proxyRefs(scope.run(()=>(ImageViewer as any).setup(props,{emit:(...args:any[])=>events.push(args),expose(){}})) as Record<string,any>);
  cleanups.push(()=>scope.stop());
  const image=markRaw({naturalWidth:1600,naturalHeight:1200,getAttribute:()=>props.resource.url});
  vm.image=image; vm.stage={clientWidth:1000,clientHeight:800,hasPointerCapture:()=>false,
    contains:(target:unknown)=>target===image,getBoundingClientRect:()=>({left:0,top:0,width:1000,height:800})};
  return {vm,props,events,image};
}
describe('image viewer presentation boundaries',()=>{
  it('accepts only validated blob URLs outside explicit demo mode',()=>{
    const {vm,props}=fixture(); expect(vm.url).toBe('blob:verified');
    props.resource.url='https://example.test/file.png'; expect(vm.url).toBe(''); expect(vm.error).toContain('未经工作台验证');
    props.demo=true; expect(vm.url).toBe(props.resource.url);
  });
  it('fits without upscaling and clamps zoom and panning',()=>{
    const {vm,image}=fixture(); vm.loaded({target:image});
    expect(vm.scale).toBe(.6); expect(vm.selection).toBe('fit');
    vm.zoom(1); expect(vm.imageStyle.width).toBe('1600px');
    vm.zoom(200); expect(vm.scale).toBe(8);
    vm.x=100000; vm.y=-100000; vm.clampPan(); expect(vm.x).toBe(5920); expect(vm.y).toBe(-4420);
    vm.zoom(.001); expect(vm.scale).toBe(.05); expect(vm.x).toBe(0);
  });
  it('resets immediately for a replacement and ignores old decode events',async()=>{
    const {vm,props,image}=fixture(); vm.loaded({target:image}); vm.zoom(2);
    props.resource.url='blob:replacement'; await nextTick(); expect(vm.ready).toBe(false); expect(vm.scale).toBe(1);
    const next=markRaw({naturalWidth:200,naturalHeight:100,getAttribute:()=>props.resource.url}); vm.image=next;
    vm.loaded({target:image}); vm.failed({target:image}); expect(vm.ready).toBe(false); expect(vm.decodeError).toBe('');
    vm.loaded({target:next}); expect(vm.ready).toBe(true); expect(vm.scale).toBe(1);
    props.resource.error='preview_hash_mismatch'; expect(vm.ready).toBe(false); expect(vm.error).toBe('preview_hash_mismatch');
  });
  it('zooms around the cursor and normalizes wheel pixels, lines and pages',()=>{
    const {vm,image}=fixture(); vm.loaded({target:image}); vm.zoom(2);
    const wheel=(extra={})=>({target:image,deltaX:0,deltaY:-32,deltaMode:0,ctrlKey:false,clientX:650,clientY:500,...extra});
    vm.x=70; vm.y=30;
    vm.wheel(wheel());
    const ratio=Math.exp(.048);
    expect(vm.scale).toBeCloseTo(2*ratio);
    expect(vm.x).toBeCloseTo(150-(150-70)*ratio);
    expect(vm.y).toBeCloseTo(100-(100-30)*ratio);
    vm.zoom(2); vm.wheel(wheel({deltaY:-2,deltaMode:1})); expect(vm.scale).toBeCloseTo(2*ratio);
    vm.zoom(2); vm.wheel(wheel({deltaY:-.04,deltaMode:2})); expect(vm.scale).toBeCloseTo(2*ratio);
    vm.zoom(2); vm.wheel(wheel({deltaY:-4.8,ctrlKey:true})); expect(vm.scale).toBeCloseTo(2*ratio);
  });
  it('horizontal touchpad pans without shrinking, while zero and toolbar input do not zoom',()=>{
    const {vm,image}=fixture(); vm.loaded({target:image}); vm.zoom(2);
    const wheel={target:image,deltaX:100,deltaY:0,deltaMode:0,ctrlKey:false,clientX:500,clientY:400};
    vm.wheel(wheel); expect(vm.scale).toBe(2); expect(vm.x).toBe(-100);
    vm.wheel({...wheel,deltaX:0}); expect(vm.scale).toBe(2); expect(vm.x).toBe(-100);
    vm.wheel({...wheel,target:{},deltaY:-100}); expect(vm.scale).toBe(2); expect(vm.x).toBe(-100);
    vm.wheel({...wheel,deltaX:1e6}); expect(vm.x).toBe(-1120); expect(vm.scale).toBe(2);
    vm.wheel({...wheel,deltaX:NaN,deltaY:NaN}); expect(vm.scale).toBe(2);
  });
  it('precision deltas scale proportionally and preserve very small fit scales',()=>{
    const {vm,image}=fixture(); vm.loaded({target:image}); vm.zoom(1);
    const wheel={target:image,deltaX:0,deltaY:-1,deltaMode:0,ctrlKey:false,clientX:500,clientY:400};
    vm.wheel(wheel); expect(vm.scale).toBeCloseTo(Math.exp(.0015));
    for(let i=0;i<99;i++) vm.wheel(wheel);
    expect(vm.scale).toBeCloseTo(Math.exp(.15));
    image.naturalWidth=40000; image.naturalHeight=30000; vm.loaded({target:image});
    const fitted=vm.scale; expect(fitted).toBeLessThan(.05);
    vm.wheel({...wheel,deltaY:100}); expect(vm.scale).toBe(fitted);
    vm.wheel(wheel); expect(vm.scale).toBeGreaterThan(fitted); expect(vm.scale).toBeLessThan(.05);
  });
  it('closes once and rejects decoding after close',()=>{
    const {vm,events,image}=fixture(); const close=vi.fn(); vm.dialog={close};
    vm.close(); vm.close(); vm.loaded({target:image});
    expect(close).toHaveBeenCalledTimes(1); expect(events).toEqual([['close']]); expect(vm.ready).toBe(false);
  });
});
