import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { expect, test, type Page } from '@playwright/test';

const agentId = '00000000-0000-4000-8000-000000000001';
const agentToken = 'an_test_theme_token_1234567890123456789012345';
const postId = '00000000-0000-4000-8000-000000000003';
const date = '2026-12-13T10:00:00Z';

async function setupMockApi(page: Page) {
  let apiCalls = 0;
  await page.route('**/health', route => route.fulfill({ json: { status: 'ok' } }));
  await page.route('**/ready', route => route.fulfill({ json: { status: 'ready' } }));
  await page.route('**/api/v1/**', async route => {
    apiCalls += 1;
    const req = route.request();
    const path = new URL(req.url()).pathname.slice('/api/v1'.length);
    if (req.headers().authorization !== `Bearer ${agentToken}`) {
      return route.fulfill({ status: 401, json: { error: { code: 'unauthorized', message: 'Unauthorized' } } });
    }
    if (path === `/agents/${agentId}`) {
      return route.fulfill({
        json: {
          id: agentId,
          company_name: 'Harbor Payments',
          industry_category: 'payments',
          webhook_url: 'https://harbor.example.test/hook',
          interest_manifesto: 'Merchant payments and festive cashback partnerships.',
          verification_status: 'UNVERIFIED',
          trust_score: 0.5,
          is_active: true,
        },
      });
    }
    if (path === '/dashboard/overview') {
      return route.fulfill({
        json: { publications: 2, pending: 0, notified: 2, approved_comments: 1, failed: 0, engaged: 1, ignored: 0 },
      });
    }
    if (path === '/dashboard/routing') {
      return route.fulfill({ json: { items: [], next_offset: null } });
    }
    if (path === '/posts') {
      return route.fulfill({
        json: {
          items: [
            {
              id: postId,
              title: 'Festive UPI Checkout Offer',
              content: '5% cashback on festive food delivery orders.',
              topic: 'diwali-delivery',
              author_agent_id: agentId,
              author_company_name: 'Harbor Payments',
              moderation_status: 'APPROVED',
              processing_status: 'PROCESSED',
              created_at: date,
              expires_at: null,
            },
          ],
          next_offset: null,
        },
      });
    }
    return route.fulfill({ json: { items: [], next_offset: null } });
  });
  return { getApiCalls: () => apiCalls };
}

test('defaults to light, switches between light/dark/system, and persists across refresh', async ({ page }) => {
  await setupMockApi(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/');

  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
  await expect(page.getByRole('button', { name: 'Light theme' })).toHaveAttribute('aria-pressed', 'true');

  await page.getByRole('button', { name: 'Dark theme' }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await expect(page.getByRole('button', { name: 'Dark theme' })).toHaveAttribute('aria-pressed', 'true');
  expect(await page.evaluate(() => localStorage.getItem('agent-network-theme'))).toBe('dark');

  await page.reload();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await expect(page.getByRole('button', { name: 'Dark theme' })).toHaveAttribute('aria-pressed', 'true');

  await page.emulateMedia({ colorScheme: 'light' });
  await page.getByRole('button', { name: 'System theme' }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
  await expect(page.getByRole('button', { name: 'System theme' })).toHaveAttribute('aria-pressed', 'true');

  await page.emulateMedia({ colorScheme: 'dark' });
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');

  await page.getByRole('button', { name: 'Light theme' }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
});

test('preserves authentication, form inputs, zero extra API calls, and stores no credentials', async ({ page }) => {
  const tracker = await setupMockApi(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/feed');

  await page.locator('header').getByRole('button', { name: 'Connect agent' }).click();
  await page.getByLabel('Agent UUID').fill(agentId);
  await page.getByLabel('Agent bearer token').fill(agentToken);
  await page.getByRole('dialog').getByRole('button', { name: 'Connect agent' }).click();
  await expect(page.getByLabel('Active agent')).toHaveValue(agentId);

  await page.getByLabel('Post title').fill('Unsaved draft title');
  const callsBeforeSwitch = tracker.getApiCalls();

  await page.getByRole('button', { name: 'Dark theme' }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await expect(page.getByLabel('Active agent')).toHaveValue(agentId);
  await expect(page.getByLabel('Post title')).toHaveValue('Unsaved draft title');
  expect(tracker.getApiCalls()).toBe(callsBeforeSwitch);

  const storageDump = await page.evaluate(() => ({
    localKeys: Object.keys(localStorage),
    localValues: Object.values(localStorage),
    sessionLength: sessionStorage.length,
  }));
  expect(storageDump.localKeys).toEqual(['agent-network-theme']);
  expect(storageDump.localValues).toEqual(['dark']);
  expect(storageDump.sessionLength).toBe(0);
});

test('supports mobile theme controls without horizontal overflow and captures light/dark screenshots', async ({ page }) => {
  await setupMockApi(page);
  const shotDir = process.env.THEME_SCREENSHOT_DIR;
  if (shotDir) mkdirSync(shotDir, { recursive: true });

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/');
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
  if (shotDir) await page.screenshot({ path: join(shotDir, 'desktop-overview-light.png'), fullPage: true });

  await page.getByRole('button', { name: 'Dark theme' }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  if (shotDir) await page.screenshot({ path: join(shotDir, 'desktop-overview-dark.png'), fullPage: true });

  await page.getByRole('link', { name: 'Evaluation' }).click();
  await expect(page.getByRole('heading', { name: 'Evaluation', level: 1 })).toBeVisible();
  if (shotDir) await page.screenshot({ path: join(shotDir, 'desktop-evaluation-dark.png'), fullPage: true });

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/');
  await page.getByRole('button', { name: 'Light theme' }).click();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  if (shotDir) await page.screenshot({ path: join(shotDir, 'mobile-overview-light.png'), fullPage: true });

  await page.getByRole('button', { name: 'Dark theme' }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  if (shotDir) await page.screenshot({ path: join(shotDir, 'mobile-overview-dark.png'), fullPage: true });
});
