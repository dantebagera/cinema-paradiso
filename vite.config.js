import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { readFileSync } from 'node:fs';

const packageJson = JSON.parse(readFileSync(new URL('./package.json', import.meta.url), 'utf-8'));

// Expose the bundled ES module's URL without importing it. A failed dynamic
// import is cached by URL for the lifetime of a browser tab, including HTTP 503s.
function iptvPlayerModuleUrl() {
  const publicId = 'virtual:iptv-player-url';
  const virtualId = '\0' + publicId;
  return {
    name: 'iptv-player-module-url',
    resolveId(id) { if (id === publicId) return virtualId; },
    async load(id) {
      if (id !== virtualId) return;
      const entry = await this.resolve('hls.js/dist/hls.light.mjs');
      if (this.environment.mode === 'dev') return 'export default ' + JSON.stringify('/@fs/' + entry.id);
      const file = this.emitFile({ type: 'chunk', id: entry.id, name: 'vendor-player', preserveSignature: 'strict' });
      return 'export default import.meta.ROLLUP_FILE_URL_' + file;
    }
  };
}

export default defineConfig({
  plugins: [react(), iptvPlayerModuleUrl()],
  define: {
    'import.meta.env.VITE_APP_VERSION': JSON.stringify(packageJson.version)
  },
  server: {
    port: 5173,
    strictPort: false,
    proxy: {
      '/api': 'http://127.0.0.1:5000',
      '/static': 'http://127.0.0.1:5000',
      '/legacy': 'http://127.0.0.1:5000'
    }
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return undefined;
          if (id.includes('hls.js')) return 'vendor-player';
          if (id.includes('lucide-react')) return 'vendor-icons';
          if (id.includes('react') || id.includes('react-dom')) return 'vendor-react';
          return 'vendor';
        }
      }
    }
  }
});
