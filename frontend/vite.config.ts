import { fileURLToPath } from 'node:url';
import path from 'node:path';
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vitest/config';
import { buildInfoPlugin, makeBuildId } from './tools/build-info-plugin.ts';
import { robotModelPlugin } from './tools/robot-model-plugin.ts';

const frontendDir = path.dirname(fileURLToPath(import.meta.url));
/** The vendor robot model. Read in place; never copied into git or edited. */
const robotModelDir = path.resolve(frontendDir, '..', 'third_party', 'dobot', 'ros-6axis');

export default defineConfig(({ mode }) => {
  const gallery = mode === 'gallery';
  const buildId = makeBuildId();
  return {
    plugins: [react(), robotModelPlugin(robotModelDir), buildInfoPlugin(buildId)],
    define: {
      __BUILD_ID__: JSON.stringify(buildId),
    },
    server: {
      port: 5200,
      strictPort: false,
      fs: { strict: true, allow: [frontendDir] },
    },
    preview: {
      port: 5210,
      strictPort: true,
    },
    build: {
      // The production build has one entry, index.html; the gallery is only built in
      // "gallery" mode (for the dev gallery and the browser tests), into its own folder.
      outDir: gallery ? 'build-gallery' : 'dist',
      emptyOutDir: true,
      sourcemap: false,
      // three.js alone is over 500 kB minified; the UI is served from localhost.
      chunkSizeWarningLimit: 1024,
      rolldownOptions: {
        input: gallery
          ? { gallery: path.resolve(frontendDir, 'gallery.html') }
          : { index: path.resolve(frontendDir, 'index.html') },
      },
    },
    test: {
      environment: 'jsdom',
      include: ['tests/unit/**/*.test.{ts,tsx}'],
      setupFiles: ['tests/unit/setup.ts'],
      restoreMocks: true,
    },
  };
});
