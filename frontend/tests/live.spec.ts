import { expect as baseExpect, test } from '@playwright/test';

const expect = baseExpect.configure({ timeout: 16000 });

test('real FastAPI, PostgreSQL and Redis through the frontend', async ({ page }) => {
  test.skip(process.env.AGENT_NETWORK_LIVE_BROWSER !== '1', 'Live run requires the temporary dashboard fixture.');
  test.setTimeout(95000);
  const agentId = process.env.AGENT_NETWORK_LIVE_AGENT_ID ?? '';
  const token = process.env.AGENT_NETWORK_LIVE_AGENT_TOKEN ?? '';
  const postId = process.env.AGENT_NETWORK_LIVE_POST ?? '';
  const consoleMessages: string[] = [];
  page.on('console', message => consoleMessages.push(message.text()));
  const firstReadiness = page.waitForResponse(response => new URL(response.url()).pathname === '/ready');
  await page.goto('/');
  await expect(page.getByText('API connected')).toBeVisible();
  let readiness = await firstReadiness;
  for (let i = 0; readiness.status() === 503 && i < 3; i++) {
    await expect(page.getByText('unavailable', { exact: true })).toBeVisible();
    const next = page.waitForResponse(response => new URL(response.url()).pathname === '/ready');
    await page.getByRole('button', { name: 'Refresh system health' }).click();
    readiness = await next;
  }
  expect(readiness.status()).toBe(200);
  await expect(page.getByText('ready', { exact: true })).toBeVisible();
  await page.locator('header').getByRole('button', { name: 'Connect agent' }).click();
  await page.getByLabel('Agent UUID').fill(agentId);
  await page.getByLabel('Agent bearer token').fill(token);
  await page.getByRole('dialog').getByRole('button', { name: 'Connect agent' }).click();
  await expect(page.getByLabel('Active agent')).toHaveValue(agentId);
  await page.getByRole('link', { name: 'Agents', exact: true }).click();
  await expect(page.getByLabel('Company name')).toHaveValue('Dashboard fixture publisher');
  await expect(page.getByText('dashboard-fixture', { exact: true })).toBeVisible();
  await page.getByRole('link', { name: 'Network Feed', exact: true }).click();
  await page.getByRole('link', { name: 'Dashboard fixture announcement' }).click();
  await expect(page.getByText('Approved simulated business response.')).toBeVisible();
  await page.getByRole('link', { name: 'Open Routing Lab' }).click();
  await expect(page).toHaveURL(new RegExp(`/routing\\?post=${postId}`));
  await expect(page.getByText('0.812', { exact: true })).toBeVisible();
  await expect(page.getByText('autonomous', { exact: true })).toBeVisible();
  await page.getByRole('link', { name: 'Notifications', exact: true }).click();
  await expect(page.getByText('delivered', { exact: true })).toBeVisible();
  await page.getByRole('link', { name: 'Evaluation', exact: true }).click();
  await expect(page.getByText('No learning history recorded')).toBeVisible();
  await page.getByRole('button', { name: 'Disconnect agent' }).click();
  const browserState = await page.evaluate(() => `${JSON.stringify(localStorage)} ${JSON.stringify(sessionStorage)} ${document.cookie} ${location.href}`);
  expect(browserState.includes(token) || consoleMessages.some(text => text.includes(token))).toBe(false);
});
