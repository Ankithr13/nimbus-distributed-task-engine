import { randomBytes } from 'node:crypto'
import { defineConfig } from '@playwright/test'

const apiPort = Number(process.env.NIMBUS_E2E_API_PORT || 18765)
const uiPort = Number(process.env.NIMBUS_E2E_UI_PORT || 15173)
const token = process.env.NIMBUS_E2E_TOKEN || randomBytes(24).toString('hex')
process.env.NIMBUS_E2E_TOKEN = token

export default defineConfig({
  testDir: './e2e',
  workers: 1,
  timeout: 60_000,
  reporter: 'list',
  use: {
    baseURL: `http://127.0.0.1:${uiPort}`,
    viewport: { width: 1440, height: 1000 },
    channel: process.env.NIMBUS_E2E_CHROME === '1' ? 'chrome' : undefined,
  },
  webServer: [
    { command: '../.venv/bin/python e2e/stack.py', port: apiPort, env: { NIMBUS_E2E_API_PORT: String(apiPort), NIMBUS_E2E_TOKEN: token } },
    { command: `npm run dev -- --port ${uiPort}`, port: uiPort,
      env: { NIMBUS_LOCAL_PROXY_TARGET: `http://127.0.0.1:${apiPort}`, VITE_NIMBUS_API_BASE_URL: '' } },
  ],
})
