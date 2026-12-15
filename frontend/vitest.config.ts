import { defineConfig } from "vitest/config";
export default defineConfig({
  test: {
    dir: "./src",
    environment: "jsdom",
    setupFiles: ["./src/setup.ts"],
    restoreMocks: true,
    unstubGlobals: true,
  },
});
