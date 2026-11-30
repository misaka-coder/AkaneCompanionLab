import { isTauri } from '@tauri-apps/api/core';
import { getCurrentWindow } from '@tauri-apps/api/window';
document.getElementById('close').onclick = () => isTauri() ? getCurrentWindow().close() : window.close();