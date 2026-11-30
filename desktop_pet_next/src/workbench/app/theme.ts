import { computed, onBeforeUnmount, ref, watch } from "vue";
export type Theme = "system" | "light" | "dark";
const key = "akane.workbench.theme";
export function useWorkbenchTheme() {
  let saved = "system";
  try { saved = localStorage.getItem(key) || saved; } catch { /* Theme still works for this window. */ }
  const theme = ref<Theme>(saved === "light" || saved === "dark" ? saved : "system");
  const media = matchMedia("(prefers-color-scheme: dark)");
  const dark = ref(media.matches);
  const changed = () => { dark.value = media.matches; };
  media.addEventListener("change", changed);
  const resolved = computed(() => theme.value === "system" ? dark.value ? "dark" : "light" : theme.value);
  watch(resolved, value => { document.documentElement.dataset.theme = value; }, {immediate: true, flush: "sync"});
  watch(theme, value => { try { localStorage.setItem(key, value); } catch { /* Preserve the current selection. */ } });
  onBeforeUnmount(() => media.removeEventListener("change", changed));
  return theme;
}
