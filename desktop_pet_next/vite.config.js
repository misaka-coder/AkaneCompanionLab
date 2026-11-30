import { resolve } from "node:path";

import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";
import { desktopFeatures } from "./src/desktop-features.js";
import { checkDesktopFeatures } from "./scripts/desktop-features-check.mjs";

const creatorKitDir = resolve(__dirname, "../desktop_pet_creator_kit");
const featureErrors = checkDesktopFeatures(__dirname, desktopFeatures).filter(check => !check.ok);
if (featureErrors.length) throw new Error(featureErrors.map(check => check.detail).join("\n"));

export default defineConfig({
  plugins: [vue()],
  server: {
    fs: {
      allow: [resolve(__dirname), creatorKitDir, resolve(__dirname, "../examples/cecilia_mesh_preview")]
    },
    watch: {
      ignored: ["**/src-tauri/target/**"]
    }
  },
  build: {
    rollupOptions: {
      input: {
        main: resolve(__dirname, "index.html"),
        scene: resolve(__dirname, "scene.html"),
        workbench: resolve(__dirname, "workbench.html"),
        panel: resolve(__dirname, "panel.html"),
        shop: resolve(__dirname, "shop.html"),
        ...Object.fromEntries(desktopFeatures.map(feature => [feature.id, resolve(__dirname, feature.page)]))
      }
    }
  }
});
