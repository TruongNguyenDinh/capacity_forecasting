import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  root: 'frontend',
  plugins: [react()],
  server: {
    host: '0.0.0.0',
    port: 5173,
    strictPort: true,
    proxy: {'/api': {target: `http://127.0.0.1:${process.env.PORT || 8502}`}},
  },
  build: {outDir: 'dist', emptyOutDir: true},
});
