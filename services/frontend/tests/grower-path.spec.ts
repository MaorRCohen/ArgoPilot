import { expect, test } from '@playwright/test';

// The grower's path: the farms, North block, a soil reading, and today's answer.
test("a grower gets today's watering for North block", async ({ page }) => {
  await page.goto('/');
  await expect(page.getByRole('heading', { level: 1, name: 'Farms and plots' })).toBeVisible();

  await page.getByRole('link', { name: 'North block' }).click();
  await page.getByRole('button', { name: '0, completely dry' }).click();

  // The amount depends on the day the test runs, so the check is the shape of the answer.
  await expect(page.locator('h1#today')).toHaveText(/Water for\s+(\d+ h\s*)?\d+ min/);
  // The plan is in the page even when the season is over (inside <details>), so the warning is checked too.
  await expect(page.getByText('Show the plan anyway')).toHaveCount(0);
  await expect(page.getByText("This crop's usual season is over")).toHaveCount(0);
});
