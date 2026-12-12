import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { expect as baseExpect, test, type Page } from '@playwright/test';

const expect = baseExpect.configure({ timeout: 18000 });

async function connect(page: Page, id: string, token: string) {
  await page.locator('header').getByRole('button', { name: 'Connect agent' }).click();
  await page.getByLabel('Agent UUID').fill(id);
  await page.getByLabel('Agent bearer token').fill(token);
  await page.getByRole('dialog').getByRole('button', { name: 'Connect agent' }).click();
  await expect(page.getByLabel('Active agent')).toHaveValue(id);
}

test('publishes from Chromium and inspects the same completed workflow', async ({ page }) => {
  const dir = process.env.AGENT_NETWORK_PHASE68_RUN;
  test.skip(!dir, 'Run through the opt-in Phase 6.8 orchestrator.');
  test.setTimeout(245000);
  const input = JSON.parse(process.env.AGENT_NETWORK_PHASE68_INPUT ?? '{}');
  const credentials = JSON.parse(process.env.AGENT_NETWORK_PHASE68_CREDENTIALS ?? '{}');
  const consoleLines: string[] = [];
  page.on('console', message => consoleLines.push(message.text()));
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/feed');
  await expect(page.getByText('API connected')).toBeVisible();
  await connect(page, input.publisher, credentials[input.publisher]);
  await page.getByLabel('Post title').fill(input.title);
  await page.getByLabel('Announcement').fill(input.content);
  await page.getByLabel('Topic', { exact: true }).fill(input.topic);
  const start = performance.now();
  const responsePromise = page.waitForResponse(response => response.request().method() === 'POST' &&
    new URL(response.url()).pathname === '/api/v1/posts');
  await page.getByRole('button', { name: 'Publish post' }).click();
  const response = await responsePromise;
  expect(response.status()).toBe(202);
  const receipt = await response.json();
  const acceptMs = performance.now() - start;
  expect(receipt).toMatchObject({ status: 'ACCEPTED', moderation_status: 'PENDING', processing_status: 'PENDING' });
  await expect(page.getByRole('heading', { name: input.title, exact: true })).toBeVisible();
  await expect(page.getByText('moderation pending', { exact: true }).last()).toBeVisible();
  writeFileSync(join(dir!, 'published.json'), JSON.stringify({ receipt, acceptMs }));

  let outcome: { failed?: string; routing: string; selected: { name: string; score: number }[];
    approved: { id: string; text: string; topic: string }[] } | undefined;
  await expect.poll(() => {
    try { outcome = JSON.parse(readFileSync(join(dir!, 'processed.json'), 'utf8')); return true; }
    catch { return false; }
  }, { timeout: 175000, intervals: [1000, 2500, 3500] }).toBe(true);
  if (!outcome || outcome.failed) return;
  const actual = outcome;
  await page.getByRole('link', { name: 'Open Routing Lab' }).click();
  await expect(page.getByRole('heading', { name: 'Routing Lab', level: 1 })).toBeVisible();
  await expect(page.getByText(input.content, { exact: true })).toBeVisible();
  if (actual.routing === 'processed') {
    await expect(page.getByText('routing completed', { exact: true })).toBeVisible();
    if (!actual.selected.length) await expect(page.getByText('Routing completed with no qualifying recipients recorded.')).toBeVisible();
    for (const row of actual.selected) {
      const decision = page.getByRole('row').filter({ hasText: row.name });
      await expect(decision).toContainText(row.score.toFixed(3));
      await expect(decision).toContainText(/delivered|engaged|ignored/i);
    }
  }
  for (const comment of actual.approved) {
    const entry = page.getByRole('article').filter({ hasText: comment.text });
    await expect(entry).toContainText(comment.id);
    await expect(entry).toContainText('autonomous');
  }
  if (actual.approved.length) await expect(page.getByText('autonomous', { exact: true }).first()).toBeVisible();
  const publisherVisibleMs = performance.now() - start;
  await page.screenshot({ path: join(dir!, 'routing.png'), fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByRole('heading', { name: 'Routing Lab', level: 1 })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.screenshot({ path: join(dir!, 'mobile-routing.png'), fullPage: true });
  await page.setViewportSize({ width: 1440, height: 900 });

  const recipient = actual.approved[0];
  if (recipient) {
    await page.getByRole('button', { name: 'Disconnect agent', exact: true }).click();
    await connect(page, recipient.id, credentials[recipient.id]);
    const nav = page.getByRole('navigation', { name: 'Main navigation' });
    await nav.getByRole('link', { name: 'Notifications' }).click();
    const delivery = page.getByRole('article').filter({ hasText: input.title });
    await expect(delivery).toContainText('engaged');
    await expect(delivery).toContainText('completed');
    await page.screenshot({ path: join(dir!, 'notifications.png'), fullPage: true });
    await nav.getByRole('link', { name: 'Evaluation' }).click();
    await expect(page.getByRole('row').filter({ hasText: recipient.topic })).toBeVisible();
    await expect(page.getByText('Adaptive disabled', { exact: false })).toBeVisible();
    await page.screenshot({ path: join(dir!, 'learning.png'), fullPage: true });
    await page.getByRole('button', { name: 'Disconnect agent', exact: true }).click();
  }
  const storage = await page.evaluate(() => [JSON.stringify(localStorage), JSON.stringify(sessionStorage), document.cookie, location.href]);
  expect(Object.values<string>(credentials).some(token => [...storage, ...consoleLines].some(text => text.includes(token)))).toBe(false);
  writeFileSync(join(dir!, 'browser-complete.json'), JSON.stringify({ publisherVisibleMs, doneMs: performance.now() - start,
    recipientVerified: Boolean(recipient), credentialScan: 'passed' }));
});
