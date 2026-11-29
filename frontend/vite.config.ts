/// <reference types="vitest/config" />
import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

const BACKEND_ORIGIN = process.env.PAPER_ASSISTANT_API_ORIGIN ?? 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    watch: {
      // Playwright writes temporary spec copies under tests/; watching them crashes the
      // dev server with EBUSY on Windows, which killed the server mid-run in e2e.
      // Atomic-save editors create ``.<name>.<pid>.<uuid>.tmpdir`` siblings too, and
      // watching those crashes the server the same way while a file is being saved.
      ignored: ['**/tests/**', '**/test-results/**', '**/playwright-report/**',
        '**/*.tmpdir/**', '**/.*.tmpdir/**', '**/*.tmp'],
    },
    proxy: {
      '/api': {
        target: BACKEND_ORIGIN,
        changeOrigin: false,
      },
    },
  },
  preview: {
    host: '127.0.0.1',
    port: 4173,
    strictPort: true,
  },
  build: {
    outDir: 'dist',
    manifest: true,
    sourcemap: false,
  },
  test: {
    environment: 'node',
    include: ['tests/**/*.test.ts', 'tests/**/*.test.tsx'],
    restoreMocks: true,
  },
})
