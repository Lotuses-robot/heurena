import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    host:'0.0.0.0',
    port: 5173,
    strictPort: true,
    allowedHosts: [
      '5173.app.cloudstudio.work'
    ],
    proxy: { '/api': { target: 'http://127.0.0.1:8081', changeOrigin: false } },
  },
})
