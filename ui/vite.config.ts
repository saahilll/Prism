import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

export default defineConfig({
  base: "/console/",
  plugins: [react(), tailwindcss()],
  build: { outDir: "../prism/console/dist", emptyOutDir: true },
  server: {
    proxy: {
      "/admin": "http://localhost:8081",
      "/health": "http://localhost:8081",
    },
  },
});
