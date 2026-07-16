import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Dev: proxy para a API local (zero CORS). Build: servido pelo próprio FastAPI.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/api": "http://127.0.0.1:8000",
      "/alertas": "http://127.0.0.1:8000",
    },
  },
});
