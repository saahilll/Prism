import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// Dev-server proxy target only (not used by the build). Override when the
// gateway runs somewhere else: PRISM_API_URL=http://localhost:8090 npm run dev
const api = process.env.PRISM_API_URL ?? "http://localhost:8080";

export default defineConfig({
  // the gateway serves this app under /console and its assets under /console/assets
  base: "/console/",
  plugins: [react(), tailwindcss()],
  build: { outDir: "../prism/console/dist", emptyOutDir: true },
  server: {
    proxy: {
      "/admin": api,
      "/health": api,
    },
  },
});
