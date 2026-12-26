import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import { fileURLToPath, URL } from "node:url";

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      "@": fileURLToPath(new URL("./src", import.meta.url)),
    },
  },
  build: {
    // Keep the favicon at a content-hashed URL shared by HTML and React.
    assetsInlineLimit: 0,
    outDir: fileURLToPath(new URL("../../morphd/consumer/webui", import.meta.url)),
    emptyOutDir: true,
    sourcemap: false,
    assetsDir: "assets",
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
  },
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.ts"],
  },
});
