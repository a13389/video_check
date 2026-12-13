import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      '/detect': 'http://127.0.0.1:8000',
      '/health': 'http://127.0.0.1:8000',
      '/settings': 'http://127.0.0.1:8000',
      '/behaviors': 'http://127.0.0.1:8000',
      '/timeline': 'http://127.0.0.1:8000',
      '/evidence': 'http://127.0.0.1:8000',
    },
  },
  test: {
    environment: 'jsdom',
    globals: true,
  },
})
