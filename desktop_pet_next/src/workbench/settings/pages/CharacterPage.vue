<!--
  角色页：她现在是谁，这个角色包有什么，机器上还放着哪些角色。
  换包由桌宠窗口执行（它要重载自己的立绘与表情），书桌发同一条
  setCharacterPack 命令——控制中心也是这么做的。没有这个端口的宿主
  保持只读，不放按不动的按钮。
-->
<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import type { SettingsData } from "../data";
import type { SettingsIdentity } from "../capabilities";
import {
  packsFromRegistry,
  readCharacterSettings,
  waitForActivePack,
  type CharacterView,
  type SwitchablePack,
} from "../character";

const props = defineProps<{
  data: SettingsData | null;
  connected: boolean;
  identity?: SettingsIdentity;
  /** Absent host keeps this page read-only instead of faking a switcher. */
  packPort?: {
    list(): Promise<unknown>;
    activate(packId: string): Promise<string>;
  };
  /** Optional native launcher to open the Character Workshop window directly. */
  openWorkshop?: () => Promise<unknown>;
}>();

const emit = defineEmits<{ characterChanged: [] }>();

const view = ref<CharacterView | null>(null);
const loading = ref(false);
const error = ref("");

const packs = ref<SwitchablePack[]>([]);
const packError = ref("");
const switching = ref("");
const switchNote = ref("");
const workshopBusy = ref(false);
const workshopError = ref("");

async function launchWorkshop() {
  if (!props.openWorkshop || workshopBusy.value) return;
  workshopBusy.value = true;
  workshopError.value = "";
  try {
    await props.openWorkshop();
  } catch (failure) {
    workshopError.value = failure instanceof Error ? failure.message : String(failure ?? "");
  } finally {
    workshopBusy.value = false;
  }
}

async function loadPacks() {
  if (!props.packPort) return;
  packError.value = "";
  try {
    packs.value = packsFromRegistry(await props.packPort.list());
  } catch (failure) {
    packError.value = failure instanceof Error ? failure.message : String(failure ?? "");
  }
}

/**
 * Switching is not "saved, therefore applied": the pet window owns it, so
 * report the pack it actually persisted and say so when that is not the one
 * that was asked for.
 */
async function switchTo(pack: SwitchablePack) {
  if (!props.packPort || switching.value) return;
  switching.value = pack.id;
  packError.value = "";
  switchNote.value = "";
  try {
    const active = await props.packPort.activate(pack.id);
    if (active === pack.id) {
      switchNote.value = `已切换到 ${pack.name}。桌宠窗口会同步换装，书桌会话从这里开始用新角色。`;
      emit("characterChanged");
      // The desk session's identity is re-verified by the parent after this
      // event, so re-reading at once still describes the previous pack. Keep
      // reading until the page reflects the switch it just confirmed.
      await waitForActivePack(async () => {
        if (!props.data) return "";
        try {
          view.value = await readCharacterSettings(props.data, props.identity);
        } catch {
          return "";
        }
        return view.value?.current?.id ?? "";
      }, pack.id, { deadlineMs: 4000 });
      await loadPacks();
    } else {
      packError.value = `请求切到 ${pack.name}，桌宠窗口报回的却是 ${active || "空角色包"}，已保留现场没有重试。`;
      await loadPacks();
    }
  } catch (failure) {
    packError.value = failure instanceof Error ? failure.message : String(failure ?? "");
  } finally {
    switching.value = "";
  }
}

const ready = computed(() => props.connected && props.data !== null);
const live = computed(() => view.value);
const others = computed(() =>
  (view.value?.packs ?? []).filter((pack) => pack.id !== view.value?.current?.id),
);

async function load() {
  if (!props.data) return;
  loading.value = true;
  error.value = "";
  try {
    view.value = await readCharacterSettings(props.data, props.identity);
  } catch (failure) {
    error.value = failure instanceof Error ? failure.message : String(failure ?? "");
  } finally {
    loading.value = false;
  }
}

onMounted(() => {
  void load();
  void loadPacks();
});
</script>

<template>
  <div class="character-page">
    <p v-if="!ready" class="state-block">未连接后端，角色设置不可用。</p>

    <template v-else>
      <div class="summary" :data-tone="live?.tone ?? 'neutral'">
        <div class="summary-head">
          <h2>她现在是谁</h2>
          <div class="head-actions">
            <button
              v-if="props.openWorkshop"
              type="button"
              class="text-button"
              :disabled="workshopBusy"
              @click="launchWorkshop"
            >
              {{ workshopBusy ? "打开中…" : "打开角色工坊" }}
            </button>
            <button type="button" class="text-button" :disabled="loading" @click="load">
              {{ loading ? "读取中…" : "重新读取" }}
            </button>
          </div>
        </div>
        <p class="verdict">
          <span class="verdict-dot" :data-tone="live?.tone ?? 'neutral'" aria-hidden="true"></span>
          <strong>{{ loading && !live ? "正在读取…" : live?.summary ?? "未知" }}</strong>
        </p>
        <p v-if="error" class="note error" role="alert">{{ error }}</p>
        <p v-if="workshopError" class="note error" role="alert">{{ workshopError }}</p>
      </div>

      <section v-if="live && live.current" class="block">
        <header class="block-head">
          <h2>当前角色包</h2>
          <span class="block-meta mono">{{ live.current.id }}</span>
        </header>
        <ul class="rows">
          <li class="list-row">
            <span class="list-main">名字</span>
            <span class="list-meta">{{ live.current.name }}</span>
          </li>
          <li v-if="live.current.appName" class="list-row">
            <span class="list-main">窗口名</span>
            <span class="list-meta">{{ live.current.appName }}</span>
          </li>
          <li v-if="live.current.userTitle" class="list-row">
            <span class="list-main">她怎么叫你</span>
            <span class="list-meta">{{ live.current.userTitle }}</span>
          </li>
          <li v-if="live.defaults.outfit" class="list-row">
            <span class="list-main">默认服装</span>
            <span class="list-meta mono">{{ live.defaults.outfit }}</span>
          </li>
          <li v-if="live.defaults.emotion" class="list-row">
            <span class="list-main">默认表情</span>
            <span class="list-meta mono">{{ live.defaults.emotion }}</span>
          </li>
        </ul>
      </section>

      <!-- Switching is the reason to open this page: keep it above the long
           resource listings instead of burying it under them. -->
      <section v-if="props.packPort" class="block">
        <header class="block-head">
          <h2>切换角色包</h2>
          <span class="block-meta">{{ packs.length ? `${packs.length} 个` : "未读到列表" }}</span>
          <button type="button" class="text-button" @click="loadPacks">
            重新读取
          </button>
        </header>
        <p class="note">
          换包由桌宠窗口执行：它要重载自己的立绘、表情和资源。切换会立刻作用于桌宠窗口，
          书桌这边的会话也会跟着换成新角色；QQ 通道是另一处配置，不受这里影响。
        </p>
        <ul v-if="packs.length" class="rows">
          <li v-for="pack in packs" :key="pack.id" class="list-row">
            <span class="list-main">{{ pack.name }}</span>
            <span class="list-meta mono">{{ pack.id }}</span>
            <span class="list-meta">{{ pack.outfitCount }} 套服装 · {{ pack.assetCount }} 个资源</span>
            <button
              v-if="pack.id !== live?.current?.id"
              type="button"
              class="text-button"
              :disabled="!!switching"
              @click="switchTo(pack)"
            >
              {{ switching === pack.id ? "切换中…" : "切换" }}
            </button>
            <span v-else class="list-tag" data-tone="ok">当前</span>
          </li>
        </ul>
        <!-- An empty list means the native registry did not answer; say so
             instead of hiding the whole block and looking like nothing exists. -->
        <p v-else class="note warn" role="status">
          没读到本机的角色包列表{{ packError ? `：${packError}` : "，桌宠窗口没有回话。" }}
        </p>
        <!-- The pet window confirms asynchronously; say we are waiting instead of
             looking frozen for the second it takes to reload its art. -->
        <p v-if="switching" class="note" role="status">正在等桌宠窗口重载资源并回报…</p>
        <p v-if="switchNote" class="note" role="status">{{ switchNote }}</p>
        <p v-if="packError && packs.length" class="note error" role="alert">{{ packError }}</p>
      </section>

      <section v-if="live" class="block">
        <header class="block-head">
          <h2>立绘资源</h2>
          <span class="block-meta">{{ live.outfits.length }} 套 · {{ live.emotionTotal }} 个表情</span>
        </header>
        <p v-if="live.inventoryUnreadable" class="note warn" role="status">
          {{ live.inventoryUnreadable }}
        </p>
        <ul v-else class="rows">
          <li v-for="outfit in live.outfits" :key="outfit.id" class="list-row">
            <span class="list-main mono">{{ outfit.id }}</span>
            <span class="list-meta">{{ outfit.emotions.join(" · ") }}</span>
            <span class="list-tag" data-tone="neutral">{{ outfit.emotions.length }} 个</span>
          </li>
        </ul>
      </section>

      <!-- With the switcher above this list would repeat it; keep it only for
           hosts that cannot switch, where it is the only way to see the packs. -->
      <section v-if="live && others.length && !props.packPort" class="block">
        <header class="block-head">
          <h2>这台机器上的其他角色</h2>
          <span class="block-meta">{{ others.length }} 个</span>
        </header>
        <ul class="rows">
          <li v-for="pack in others" :key="pack.id" class="list-row">
            <span class="list-main">{{ pack.name }}</span>
            <span class="list-meta mono">{{ pack.id }}</span>
            <span v-if="pack.appName" class="list-meta">{{ pack.appName }}</span>
          </li>
        </ul>
      </section>

      <section v-if="live && live.petWindow.available" class="block">
        <header class="block-head">
          <h2>桌宠窗口在画什么</h2>
          <span class="block-meta">
            {{ live.petWindow.packId ? live.petWindow.packId : live.petWindow.legacy ? "内置资源" : "未读到角色包" }}
          </span>
        </header>
        <p v-if="live.disagrees" class="note warn" role="status">
          桌宠窗口读到的是 {{ live.petWindow.packId }}，书桌会话绑定的是
          {{ live.current?.name ?? "另一个角色包" }}。两边各用各的资源。
        </p>
        <p v-else-if="live.petWindowFellBack" class="note warn" role="status">
          桌宠窗口没有拿到角色包，回落到了内置资源
          {{ live.petWindow.outfits.map((outfit) => outfit.name).join("、") || "（未命名）" }}，
          共 {{ live.petWindow.emotionTotal }} 个表情。书桌会话绑定的是
          {{ live.current?.name ?? "当前角色包" }}，但这些图并不来自它。
        </p>
        <ul v-if="live.petWindow.outfits.length" class="rows">
          <li v-for="outfit in live.petWindow.outfits" :key="outfit.id" class="list-row">
            <span class="list-main">{{ outfit.name }}</span>
            <span class="list-meta mono">{{ outfit.id }}</span>
            <span class="list-tag" data-tone="neutral">{{ outfit.emotions }} 个表情</span>
          </li>
        </ul>
        <p v-else class="service-line">那条接口没有再列出服装。</p>
      </section>

      <section v-if="live" class="block">
        <header class="block-head">
          <h2>这一页的边界</h2>
        </header>
        <p v-if="!props.packPort" class="note">这个宿主没有提供切换角色包的通道，所以没有放切换按钮。</p>
        <ul class="rows">
          <li v-for="note in live.notes" :key="note" class="list-row">
            <span class="list-meta">{{ note }}</span>
          </li>
        </ul>
      </section>
    </template>
  </div>
</template>

<style scoped>
/* Scoped like the other settings pages: those .list-row rules live inside their
   own components, so this page renders bare text without its own copy. */
.character-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
  max-width: 940px;
  color: var(--text);
  font-size: 15px;
  line-height: 1.75;
}

.state-block {
  margin: 0;
  padding: 18px 20px;
  border: 1px solid var(--desk-card-border, var(--line));
  border-radius: 12px;
  background: var(--desk-card-bg, rgba(var(--panel-rgb), 0.82));
  color: var(--flow-muted);
}

h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text);
}

.summary,
.block {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 16px 18px;
  border: 1px solid var(--desk-card-border, var(--line));
  border-radius: 12px;
  background: var(--desk-card-bg, rgba(var(--panel-rgb), 0.82));
}

.summary-head,
.block-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
}

.head-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.block-meta {
  color: var(--flow-muted);
  font-size: 13px;
}

.text-button {
  flex: 0 0 auto;
  padding: 2px 10px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--desk-field-bg, rgba(var(--panel-rgb), 0.88));
  color: var(--text);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}

.text-button:hover:not(:disabled) {
  border-color: rgba(var(--flow-rgb, 120, 120, 120), 0.5);
}

.text-button:disabled {
  cursor: default;
  opacity: 0.6;
}

.verdict {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin: 0;
  font-size: 18px;
}

.verdict-dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: var(--flow-muted);
}

.verdict-dot[data-tone="ok"] {
  background: var(--ok);
}

.verdict-dot[data-tone="warn"] {
  background: var(--warn);
}

.verdict-dot[data-tone="err"] {
  background: var(--err);
}

.note {
  margin: 0;
  color: var(--flow-muted);
  font-size: 13px;
}

.note.error {
  color: var(--err);
}

.note.warn {
  color: var(--warn);
}

.service-line {
  margin: 0;
  font-size: 14px;
}

.rows {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.list-row {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--desk-row-bg, rgba(var(--panel-rgb), 0.58));
}

.list-main {
  flex: 0 0 auto;
  font-weight: 500;
}

.list-meta {
  flex: 1 1 auto;
  min-width: 0;
  overflow-wrap: anywhere;
  color: var(--flow-muted);
  font-size: 13px;
}

.mono {
  font-family: var(--font-mono, "Cascadia Code", monospace);
}

.list-tag {
  flex: 0 0 auto;
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--desk-pill-bg, rgba(var(--panel-rgb), 0.78));
  color: var(--flow-muted);
  font-size: 12px;
}

.list-tag[data-tone="ok"] {
  color: var(--ok);
}
</style>
