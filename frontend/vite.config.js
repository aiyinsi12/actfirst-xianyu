import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()], publicDir: false,
  server: {
    host: '127.0.0.1',
    port: 5174,
    proxy: { '/api': { target: process.env.OPS_API_URL || 'http://127.0.0.1:18082', changeOrigin: false } },
  },
})

