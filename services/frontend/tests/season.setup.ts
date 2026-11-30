import { expect, test as setup } from '@playwright/test';

// Runs once before the browser tests (a project dependency in playwright.config.ts).
// The demo data was planted in March, so the season is over. Planting 30 days ago (UTC date) puts North block in its first weeks.
const REGISTRY = 'http://127.0.0.1:18000';

setup('North block was planted 30 days ago', async ({ request }) => {
  const plots = await request.get(`${REGISTRY}/v1/plots`);
  expect(plots.ok()).toBe(true);
  const north = (await plots.json()).find((plot: { name: string }) => plot.name === 'North block');
  expect(north, 'North block is in the registry').toBeDefined();

  const plantedAt = new Date(Date.now() - 30 * 24 * 60 * 60 * 1000).toISOString().slice(0, 10);
  const patched = await request.patch(`${REGISTRY}/v1/plots/${north.id}`, {
    data: { planting_date: plantedAt },
  });
  expect(patched.status()).toBe(200);
  expect((await patched.json()).planting_date).toBe(plantedAt);
});
