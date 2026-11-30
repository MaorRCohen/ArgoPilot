import fs from 'node:fs';
import path from 'node:path';
import { defineConfig, devices } from '@playwright/test';

// The whole stack runs on dedicated ports, so a service that is already running on this machine is never reused.
const HOST = '127.0.0.1';
const PORTS = { openMeteo: 18003, registry: 18000, weather: 18001, planner: 18002, frontend: 13000 } as const;
const url = (port: number) => `http://${HOST}:${port}`;

// Playwright does not write a webServer's output to files, so each command redirects it to one log.
const LOG_DIR = path.join(__dirname, 'e2e-logs');
fs.mkdirSync(LOG_DIR, { recursive: true });
const logFile = (name: string) => path.join(LOG_DIR, `${name}.log`);
const logTo = (name: string) => `> "${logFile(name)}" 2>&1`;

/**
 * See https://playwright.dev/docs/test-configuration.
 */
export default defineConfig({
  testDir: './tests',
  /* Run tests in files in parallel */
  fullyParallel: true,
  /* Fail the build on CI if you accidentally left test.only in the source code. */
  forbidOnly: !!process.env.CI,
  /* Retry on CI only */
  retries: process.env.CI ? 2 : 0,
  /* Opt out of parallel tests on CI. */
  workers: process.env.CI ? 1 : undefined,
  reporter: [['html', { open: 'never' }]],

  use: {
    baseURL: url(PORTS.frontend),
    /* A trace and a screenshot of every failing test, in test-results/. */
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },

  projects: [
    // Runs once before the browser tests: it sets the registry data the tests depend on.
    { name: 'setup', testMatch: /\.setup\.ts$/ },
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
      dependencies: ['setup'],
    },
  ],

  // Started in this order: each one waits for its url before the next starts.
  webServer: [
    {
      // Open-Meteo stand-in: the same JSON, with the query checked (see open_meteo_stub.py).
      command: `uv run --locked --no-build python -m tests.open_meteo_stub --port ${PORTS.openMeteo} ${logTo('open-meteo-stub')}`,
      cwd: '../weather-service',
      url: `${url(PORTS.openMeteo)}/health`,
      reuseExistingServer: false,
      timeout: 120_000,
    },
    {
      // A fresh copy of the demo data in a temp folder. The real registry.db is never opened.
      command: `bash tests/start-registry.sh ${PORTS.registry} ${logTo('registry')}`,
      url: `${url(PORTS.registry)}/health`,
      reuseExistingServer: false,
      timeout: 180_000,
    },
    {
      command: `uv run --locked --no-build uvicorn main:app --host ${HOST} --port ${PORTS.weather} ${logTo('weather')}`,
      cwd: '../weather-service',
      url: `${url(PORTS.weather)}/health`,
      reuseExistingServer: false,
      timeout: 120_000,
      // The API key is empty: the stand-in takes no key, and a key in a local .env must not change the request.
      env: { OPEN_METEO_BASE_URL: `${url(PORTS.openMeteo)}/v1/forecast`, OPEN_METEO_API_KEY: '' },
    },
    {
      command: `uv run --locked --no-build uvicorn main:app --host ${HOST} --port ${PORTS.planner} ${logTo('planner')}`,
      cwd: '../planner-service',
      url: `${url(PORTS.planner)}/health`,
      reuseExistingServer: false,
      timeout: 120_000,
      env: { REGISTRY_URL: url(PORTS.registry), WEATHER_URL: url(PORTS.weather) },
    },
    {
      // The production build, then the production server: the build can take minutes on a cold cache.
      command: `(npm run build && npm start -- -p ${PORTS.frontend} -H ${HOST}) ${logTo('frontend')}`,
      url: url(PORTS.frontend),
      reuseExistingServer: false,
      timeout: 600_000,
      env: { REGISTRY_URL: url(PORTS.registry), WEATHER_URL: url(PORTS.weather), PLANNER_URL: url(PORTS.planner) },
    },
  ],
});
