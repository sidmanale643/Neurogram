import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { fileURLToPath } from "url";
import { dirname, resolve } from "path";

const root = dirname(fileURLToPath(import.meta.url));
const apiTarget = process.env.ATLAS_API_URL || "http://localhost:3001";

// The 3D brain (web/src/viz/brain/*) is copied verbatim from the legacy app and
// still imports Three.js addons via the CDN-style "three/addons/" specifier.
// Re-point that to the npm package's examples path so the brain code is unchanged.
export default defineConfig({
  root: resolve(root, "web"),
  plugins: [react()],
  resolve: {
    alias: [
      { find: /^three\/addons\//, replacement: "three/examples/jsm/" },
    ],
  },
  build: {
    outDir: resolve(root, "public/app"),
    emptyOutDir: true,
  },
  server: {
    port: 5174,
    proxy: {
      "/api": { target: apiTarget, changeOrigin: true },
      "/assets": { target: apiTarget, changeOrigin: true },
      "/fonts": { target: apiTarget, changeOrigin: true },
    },
  },
});
