import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// https://vite.dev/config/ ; in development the API is proxied, so the page calls one origin.
export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/api": "http://127.0.0.1:8000" } },
});
