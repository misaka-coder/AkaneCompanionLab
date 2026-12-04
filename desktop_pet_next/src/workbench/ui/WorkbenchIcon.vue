<script setup lang="ts">
withDefaults(defineProps<{ name: string; size?: number }>(), { size: 18 });
const paths: Record<string, string> = {
  plus: "M12 5v14M5 12h14",
  appearance: "M12 3a9 9 0 1 0 9 9c0-2-2-2-4-2h-1a2 2 0 0 1-2-2V6c0-2 0-3-2-3M7 8h.01M6 13h.01M10 17h.01",
  target: "M21 12a9 9 0 1 1-9-9m0 4a5 5 0 1 0 5 5m-5 0 9-9m-5 0h5v5",
  search: "m21 21-4.5-4.5M19 10.5a8.5 8.5 0 1 1-17 0 8.5 8.5 0 0 1 17 0",
  sidebar:
    "M4 3h16a1 1 0 0 1 1 1v16a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1M9 3v18",
  panel:
    "M4 3h16a1 1 0 0 1 1 1v16a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1m11-1v18",
  settings:
    "M9 3h6l1 3 3 1 2 5-2 5-3 1-1 3H9l-1-3-3-1-2-5 2-5 3-1 1-3m7 9a4 4 0 1 1-8 0 4 4 0 0 1 8 0",
  arrow: "M12 19V5m-6 6 6-6 6 6",
  chevron: "m6 9 6 6 6-6",
  check: "m5 12 4 4L19 6",
  close: "m6 6 12 12M6 18 18 6",
  stop: "M6 6h12v12H6z",
  more: "M5 12h.01M12 12h.01M19 12h.01",
  file: "M13 2H5a1 1 0 0 0-1 1v18h16V9l-7-7v7h7M8 13h8m-8 4h6",
  image: "M3 3h18v18H3zM3 16l5-5 6 6 3-3 4 4M16 7h.01",
  code: "m8 6-6 6 6 6m8-12 6 6-6 6m-3-15-2 18",
  terminal: "m5 6 6 6-6 6m9 0h6",
  edit: "m15 4 5 5M4 20l1-5L17 3l4 4L9 19l-5 1",
  archive: "M3 3h18v5H3zM5 8v13h14V8m-10 4h6",
  restore: "M4 10V4m0 6h6M4 10a8 8 0 1 1 0 5",
  attachment: "m8 13 7-7a3 3 0 0 1 4 4l-9 9a5 5 0 0 1-7-7l9-9",
  external: "M14 3h7v7m0-7L10 14M10 3H3v18h18v-7",
  minus: "M5 12h14",
  folder: "M3 5h7l2 3h9v13H3z",
  copy: "M9 9h12v12H9zM15 9V3H3v12h6",
  alert: "M12 3 2 21h20L12 3m0 6v5m0 3v.01",
  chat: "M3 3h18v14H8l-5 4V3",
  rooms: "M16 11c0 2.5-2.5 4.5-5.5 4.5-.8 0-1.5-.1-2.2-.4L4.5 16.5l1-2.8C4.6 12.9 4 12 4 11c0-2.5 2.5-4.5 5.5-4.5S16 8.5 16 11Zm-.2-1.8c2.3.5 4.2 2 4.2 3.8 0 .9-.4 1.7-1.1 2.3l.7 2.2-2.6-1c-.6.2-1.2.3-1.9.3-1.6 0-3-.5-3.9-1.4",
  handoff: "M4 7h14m-4-4 4 4-4 4M20 17H6m4-4-4 4 4 4",
  branch: "M7 7v10m0-5h3a7 7 0 0 0 7-7M7 7a2 2 0 1 1 0-4 2 2 0 0 1 0 4Zm0 14a2 2 0 1 1 0-4 2 2 0 0 1 0 4ZM14 5h3v3",
  capabilities: "M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM17 14v6M14 17h6",
  eye: "M2.5 12s3.5-6.5 9.5-6.5S21.5 12 21.5 12s-3.5 6.5-9.5 6.5S2.5 12 2.5 12Zm9.5 2.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5Z",
  compass: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Zm-2.5-6.5 1.3-3.7 3.7-1.3-1.3 3.7-3.7 1.3Z",
  user: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8ZM4.5 20a7.5 7.5 0 0 1 15 0",
  sparkles: "M12 3l1.7 4.8L18.5 9.5l-4.8 1.7L12 16l-1.7-4.8L5.5 9.5l4.8-1.7L12 3Zm6.2 12.2.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8.8-2Z",
  cpu: "M8 8h8v8H8zM9 3v3M15 3v3M9 18v3M15 18v3M3 9h3M3 15h3M18 9h3M18 15h3",
  volume: "M11 5 6 9H3v6h3l5 4V5Zm4.5 3.5a5 5 0 0 1 0 7m2.8-9.5a8.5 8.5 0 0 1 0 12",
  book: "M12 6.5C10.2 5.2 7.5 4.8 4 5v13c3.5-.2 6.2.2 8 1.5m0-13c1.8-1.3 4.5-1.7 8-1.5v13c-3.5-.2-6.2.2-8 1.5m0-13v13",
  mail: "M3.5 6h17a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1h-17a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1Zm0 1 8.5 6 8.5-6",
  sliders: "M4 7h10m4 0h2M14 5v4M4 12h6m4 0h6M10 10v4M4 17h4m4 0h8M8 15v4",
  palette: "M12 3a9 9 0 1 0 9 9c0-2-2-2-4-2h-1a2 2 0 0 1-2-2V6c0-2 0-3-2-3M7 8h.01M6 13h.01M10 17h.01",
  music: "M9 18V6l11-2v12M9 18a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0Zm11-2a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0Z",
  disc: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Zm0-6.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5Z",
  "dock-in": "M4 5h16a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1Zm8 3v7m0 0-3-3m3 3 3-3",
  "dock-out": "M15 4h5v5m0-5-8 8M10 5H5a1 1 0 0 0-1 1v13a1 1 0 0 0 1 1h13a1 1 0 0 0 1-1v-5",
  play: "M7 5.5 18.5 12 7 18.5V5.5Z",
  pause: "M7 5h3.5v14H7V5Zm6.5 0H17v14h-3.5V5Z",
  prev: "M6 6v12M18 6.5 9.5 12 18 17.5V6.5Z",
  next: "M18 6v12M6 6.5 14.5 12 6 17.5V6.5Z",
  list: "M4 7h12M4 12h12M4 17h8m7-2v4m-2-2h4",
  lyrics: "M4 6h16M4 11h12M4 16h9m7-4v5.5a1.5 1.5 0 1 1-1.5-1.5H20",
  refresh: "M20 11a8 8 0 1 0 2 5.3M20 4v7h-7",
  swap: "M4 8h16m0 0-3.5-3.5M20 8l-3.5 3.5M20 16H4m0 0 3.5-3.5M4 16l3.5 3.5",
  repeat: "M17 3l4 4-4 4M3 11V9a4 4 0 0 1 4-4h14M7 21l-4-4 4-4m14 2v2a4 4 0 0 1-4 4H3",
  shuffle: "M16 4h4v4M4 20 20 4M20 16v4h-4M15 15l5 5M4 4l5 5",
};
</script>
<template>
  <svg
    :width="size"
    :height="size"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.65"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
  >
    <path :d="paths[name] || paths.file" />
  </svg>
</template>
