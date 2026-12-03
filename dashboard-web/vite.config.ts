import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const proxyTarget = process.env.SAM_API_TARGET || "http://127.0.0.1:8088";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    proxy: {
      "/api": {
        target: proxyTarget,
        changeOrigin: false,
        headers: {
          Host: "localhost",
        },
      },
      "/healthz": {
        target: proxyTarget,
        changeOrigin: false,
        headers: {
          Host: "localhost",
        },
      },
    },
  },
  build: {
    outDir: "dist",
    sourcemap: false,
    rollupOptions: {
      output: {
        manualChunks: {
          react: ["react", "react-dom", "react-router-dom"],
          charts: ["echarts", "lightweight-charts"],
          icons: ["lucide-react"],
        },
      },
    },
  },
});
