import { defineConfig } from "{{TOOLCHAIN_IMPORT}}";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  base: "./",
  build: {
    outDir: "dist/{{PROJECT_NAME}}",
    assetsInlineLimit: 0,
  },
  {{VITE_PLUS_CONFIG}}
});
