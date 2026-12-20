import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Render exposes the deployed commit at build time; the footer shows it so anyone can tell which build they are on.
const BUILD = (process.env.RENDER_GIT_COMMIT || 'dev').slice(0, 7);

export default defineConfig({
  define: { __OMNI_BUILD__: JSON.stringify(BUILD) },
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      // Single Python backend (uvicorn omnicee.api.app:asgi, default 8000).
      '/api': { target: 'http://localhost:8000', changeOrigin: true },
      '/health': { target: 'http://localhost:8000', changeOrigin: true },
      '/socket.io': { target: 'http://localhost:8000', ws: true, changeOrigin: true },
    },
  },
  test: {
    environment: 'jsdom',
    include: ['tests/**/*.test.{js,jsx}'],
    globalSetup: ['./tests/set-timezone.js'],
  },
  build: {
    outDir: 'dist',
    sourcemap: true,
  },
});
