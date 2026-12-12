import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';
import { recordedEvaluation } from './evaluation-report.ts';

const apiPort = Number(process.env.AGENT_NETWORK_DEV_API_PORT ?? 8000);
if (!Number.isInteger(apiPort) || apiPort < 1 || apiPort > 65535) throw new Error('Invalid local API proxy port.');
const localApi = `http://127.0.0.1:${apiPort}`;
const proxy = { '/api': localApi, '/health': localApi, '/ready': localApi };

export default defineConfig({
  plugins: [react(), recordedEvaluation()],
  server: { proxy, host: '127.0.0.1' },
  preview: { proxy, host: '127.0.0.1' },
});
