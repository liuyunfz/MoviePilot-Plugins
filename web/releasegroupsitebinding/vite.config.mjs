import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";
import federation from "@originjs/vite-plugin-federation";
export default defineConfig({
  // OriginJS resolves CSS beside remoteEntry.js even on hosts without a dot.
  base: "/",
  plugins: [
    vue(),
    federation({
      name: "ReleaseGroupSiteBinding",
      filename: "remoteEntry.js",
      exposes: { "./Page": "./Page.vue", "./Config": "./Config.vue" },
      shared: {
        vue: { import: false, generate: false, requiredVersion: "^3.5.0" },
        vuetify: { import: false, generate: false, requiredVersion: "^3.7.0" },
      },
    }),
  ],
  build: {
    assetsDir: "",
    rollupOptions: { input: "./entry.js" },
    target: "esnext",
    outDir: fileURLToPath(
      new URL(
        "../../plugins/releasegroupsitebinding/dist/assets",
        import.meta.url,
      ),
    ),
    emptyOutDir: true,
    minify: "esbuild",
    assetsInlineLimit: Infinity,
  },
});
