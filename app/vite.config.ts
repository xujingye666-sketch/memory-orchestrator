import { defineConfig } from "vite";
import { config } from "./server/config.mjs";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5174,
    strictPort: true,
    proxy: {
      "/api": `http://${config.host}:${config.port}`
    }
  }
});
