<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import type { SessionView, ResourceView } from '../app/models';
import Icon from '../ui/WorkbenchIcon.vue';
const props=defineProps<{sessions:SessionView[];resources:ResourceView[]}>();
const emit=defineEmits<{close:[];session:[id:string];resource:[id:string]}>();
const dialog=ref<HTMLDialogElement>(),input=ref<HTMLInputElement>();
const query=ref(''),filter=ref<'all'|'session'|'resource'>('all'),active=ref(0);
const rows=computed(()=>{
 const q=query.value.trim().toLocaleLowerCase();
 return [
  ...props.sessions.map(s=>({id:s.id,kind:'session' as const,title:s.name,detail:s.kind==='character'?'角色聊天':`${s.archived?'已归档 · ':''}${s.project?.name||'工作会话'}`})),
  ...props.resources.map(r=>({id:r.id,kind:'resource' as const,title:r.name,detail:'当前会话文件'})),
 ].filter(r=>(filter.value==='all'||r.kind===filter.value)&&(!q||`${r.title} ${r.detail}`.toLocaleLowerCase().includes(q)));
});
watch([rows,filter],()=>{active.value=0});
let previous:HTMLElement|null=null;
onMounted(()=>{previous=document.activeElement as HTMLElement;dialog.value?.showModal();input.value?.focus()});
onBeforeUnmount(()=>{dialog.value?.close();if(previous?.isConnected)previous.focus()});
function choose(index:number){const row=rows.value[index];if(!row)return;if(row.kind==='session')emit('session',row.id);else emit('resource',row.id);emit('close')}
async function keys(e:KeyboardEvent){
 e.stopPropagation();
 if(e.key==='ArrowDown'||e.key==='ArrowUp'){
  e.preventDefault();active.value=Math.min(Math.max(0,rows.value.length-1),Math.max(0,active.value+(e.key==='ArrowDown'?1:-1)));
  await nextTick();
  const row=dialog.value?.querySelector<HTMLElement>('.desk-search-result.active');
  // Input keeps typing focus; result buttons move real focus with the highlight,
  // so their native Enter click cannot open a previously highlighted result.
  if(document.activeElement!==input.value) row?.focus();
  row?.scrollIntoView({block:'nearest'});
 }else if(e.key==='Enter'&&e.target===input.value){e.preventDefault();choose(active.value)}
 else if(e.key==='Escape'){e.preventDefault();emit('close')}
}
</script>
<template>
 <dialog ref="dialog" class="desk-search-dialog" aria-label="搜索工作台" @cancel.prevent="emit('close')" @click.self="emit('close')" @keydown="keys">
  <div class="desk-search-inner">
   <header><Icon name="search"/><input ref="input" v-model="query" aria-label="搜索会话或当前文件" placeholder="搜索会话或当前文件…"/><button class="icon-button" aria-label="关闭搜索" @click="emit('close')"><Icon name="close"/></button></header>
   <nav aria-label="搜索分类"><button v-for="item in ([['all','全部'],['session','会话'],['resource','当前文件']] as const)" :key="item[0]" class="quiet-button" :aria-pressed="filter===item[0]" @click="filter=item[0]">{{ item[1] }}</button></nav>
   <div class="desk-search-results">
    <button v-for="(row,index) in rows" :key="row.kind+row.id" class="desk-search-result" :class="{active:index===active}" @focus="active=index" @click="choose(index)"><Icon :name="row.kind==='session'?'chat':'file'"/><span><strong>{{ row.title }}</strong><small>{{ row.detail }}</small></span></button>
    <p v-if="!rows.length" class="muted">没有找到匹配项。</p>
   </div>
   <footer>仅搜索已加载的会话名称和当前会话文件，不搜索历史正文。↑ ↓ 选择 · Enter 打开 · Esc 关闭</footer>
  </div>
 </dialog>
</template>
<style scoped>
.desk-search-dialog{width:min(620px,calc(100vw - 32px));max-height:80dvh;padding:0;border:1px solid var(--line);border-radius:18px;background:var(--surface);color:var(--text);box-shadow:0 24px 100px var(--shadow)}
.desk-search-dialog::backdrop{background:var(--backdrop);backdrop-filter:blur(7px)}
.desk-search-inner{padding:18px;min-width:0}.desk-search-inner header{display:flex;align-items:center;gap:12px}.desk-search-inner input{flex:1;min-width:0;background:transparent;color:var(--text);border:0;padding:10px 0;font-size:15px}
nav{display:flex;gap:8px;margin:12px 0}nav button[aria-pressed=true]{color:var(--accent);background:var(--accent-soft)}
.desk-search-results{max-height:48dvh;overflow:auto}.desk-search-result{display:flex;align-items:center;gap:12px;width:100%;text-align:left;background:transparent;border-radius:9px;padding:12px;color:var(--text)}.desk-search-result.active,.desk-search-result:hover{background:var(--accent-soft)}
.desk-search-result span{min-width:0;flex:1}.desk-search-result strong{display:block;font-size:13px;font-weight:500;overflow-wrap:anywhere}.desk-search-result small{display:block;margin-top:5px;color:var(--muted);font-size:11px}footer{font-size:11px;color:var(--muted);border-top:1px solid var(--line);margin-top:12px;padding-top:12px;line-height:1.6}
</style>
