import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// The backend serves ../vpsmon/static at "/" and the API at "/api".
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: '../vpsmon/static',
    emptyOutDir: true,
    chunkSizeWarningLimit: 800,
  },
  server: {
    proxy: {
      '/api': 'http://127.0.0.1:8080',
      '/mcp': 'http://127.0.0.1:8080',
    },
  },
});
