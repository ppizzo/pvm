import { defineConfig } from "vite";

export default defineConfig({
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
  server: {
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
      "/rt.json": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
});
