import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 1420,
    strictPort: true,
    watch: {
      // Cargo and Windows can lock generated executables while Vite scans the tree.
      ignored: ['**/src-tauri/**'],
    },
  },
  clearScreen: false,
});
