import { defineConfig, loadEnv } from 'vite';
import vue from '@vitejs/plugin-vue';
import { fileURLToPath, URL } from 'node:url';

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '');
  // 前后端联调：/api 代理到后台（docs/backend/integration.md）；VITE_API_PROXY_TARGET 可改，默认本机 8000
  const apiTarget = process.env.VITE_API_PROXY_TARGET || env.VITE_API_PROXY_TARGET || 'http://127.0.0.1:8000';
  return {
    plugins: [vue()],
    resolve: { alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) } },
    // Preserve the browser Host/Origin through the proxy: the backend CSRF guard
    // compares Origin with its own base URL, so rewriting Host to 127.0.0.1 breaks LAN IP access.
    server: { host: '0.0.0.0', port: 5280, strictPort: true, proxy: { '/api': { target: apiTarget, changeOrigin: false } } },
    preview: { host: '0.0.0.0', port: 5281, strictPort: true },
    optimizeDeps: {
      include: ['ant-design-vue', '@ant-design/icons-vue', 'echarts', 'vue-echarts', '@antv/x6', 'dayjs', 'pinia', 'vue-router'],
    },
    // Keep the existing Vite modules baseline (including Chrome 102), rather than raising the minimum.
    build: {
      target: ['es2020', 'chrome87', 'edge88', 'firefox78', 'safari14'],
      cssTarget: ['chrome87', 'edge88', 'firefox78', 'safari14'],
      chunkSizeWarningLimit: 1200,
      rollupOptions: {
        input: {
          main: fileURLToPath(new URL('./index.html', import.meta.url)),
          agent: fileURLToPath(new URL('./agent.html', import.meta.url)),
        },
        output: {
          manualChunks(id) {
            const norm = id.replace(/\\/g, '/');
            if (!norm.includes('node_modules')) return undefined;
            if (norm.includes('/ant-design-vue/') || norm.includes('/@ant-design/') || norm.includes('/dayjs/')) {
              return 'vendor-antd';
            }
            if (norm.includes('/echarts/') || norm.includes('/vue-echarts/') || norm.includes('/zrender/')) {
              return 'vendor-echarts';
            }
            if (norm.includes('/@antv/x6')) {
              return 'vendor-x6';
            }
            if (norm.includes('/vue/') || norm.includes('/@vue/') || norm.includes('/vue-router/') || norm.includes('/pinia/')) {
              return 'vendor-vue';
            }
            return undefined;
          },
        },
      },
    },
  };
});
