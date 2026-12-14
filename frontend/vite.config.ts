import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwind from "@tailwindcss/vite";

export default defineConfig({
  plugins: [react(), tailwind()],
  build: { outDir: "../audiobook_generator/server/static", emptyOutDir: true },
  server: { proxy: { "/api": "http://127.0.0.1:7860" } },
});
