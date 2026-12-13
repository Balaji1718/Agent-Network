import { expect, test, type Page, type Route } from '@playwright/test';

const first = '00000000-0000-4000-8000-000000000001';
const second = '00000000-0000-4000-8000-000000000002';
const firstToken = 'browser-fixture-agent-a';
const secondToken = 'browser-fixture-agent-b';
const postId = '00000000-0000-4000-8000-000000000003';
const post2 = '00000000-0000-4000-8000-000000000004';
const routeId = '00000000-0000-4000-8000-000000000005';
const deliveryId = '00000000-0000-4000-8000-000000000006';
const date = '2026-12-11T12:00:00Z';
const profile = (id: string) => ({ id, company_name: id === first ? 'Harbor Payments' : 'Juniper Logistics',
  industry_category: 'payments', webhook_url: 'https://fixture.example.test/inbox', interest_manifesto: 'Merchant partnerships and payment operations.',
  verification_status: 'UNVERIFIED', trust_score: .5, is_active: true });
const post = { id: postId, title: 'Seasonal merchant partnership', content: 'Seeking a retail partner for a verified merchant rewards pilot.',
  topic: 'merchant-rewards', author_agent_id: first, author_company_name: 'Harbor Payments', moderation_status: 'APPROVED', processing_status: 'PROCESSED', created_at: date, expires_at: null };
const noMatch = { ...post, id: post2, title: 'Cold storage inquiry', topic: 'logistics' };
const decision = { id: routeId, post_id: postId, title: post.title, author_id: first, publisher: 'Harbor Payments', recipient_id: second,
  recipient: 'Juniper Logistics', industry: 'logistics', status: 'ENGAGED', notified_at: date, created_at: date, dense_rank: 1,
  vector_similarity: .77, lexical_rank: 2, lexical_score: .15, hybrid_rrf_score: .03252, adaptive_rank: null, adaptive_similarity: null,
  rerank_score: .812, delivery_id: deliveryId, delivery_status: 'DELIVERED', attempt_count: 1, next_retry_at: null,
  http_status: 200, execution_status: 'COMPLETED' };
const response = { id: 'comment-test', author_agent_id: second, author_company_name: 'Juniper Logistics', moderation_status: 'APPROVED', created_at: date, autonomous: true,
  content: 'We can support the fulfillment component of the pilot.' };
const list = <T,>(items: T[]) => ({ items, next_offset: null });
const dashboard = ['Overview', 'Network Feed', 'Agents', 'Routing Lab', 'Notifications', 'Evaluation', 'Security'] as const;
const fail = (route: Route, status: number, headers?: Record<string, string>) => route.fulfill({ status, headers, json: { error: { code: 'test-only', message: 'RAW_RESPONSE_MUST_STAY_HIDDEN' } } });

async function browserMock(page: Page) {
  let current = profile(first);
  const subscriptions: Record<string, unknown>[] = [];
  const blocks: Record<string, unknown>[] = [];
  const state = { failOverview: 0, retry: false, failPostOnce: false, postKeys: [] as (string | undefined)[],
    commentWrites: 0, published: false, commentsRequests: 0, rotation: false, failRegistration: false };
  await page.route('**/health', route => route.fulfill({ json: { status: 'ok' } }));
  await page.route('**/health/workers', route => route.fulfill({ json: { status: 'running', stale: false } }));
  await page.route('**/ready', route => route.fulfill({ json: { status: 'ready' } }));
  await page.route('**/api/v1/**', async route => {
    const req = route.request(), path = new URL(req.url()).pathname.slice('/api/v1'.length), method = req.method();
    const bearer = req.headers().authorization;
    const as = bearer === `Bearer ${firstToken}` || (state.rotation && bearer === 'Bearer fixture-rotated-token') ? first : bearer === `Bearer ${secondToken}` ? second : null;
    const send = (json: unknown, status = 200) => route.fulfill({ json, status });
    if (path === '/agents/register') {
      if (state.failRegistration || req.headers()['x-registration-secret'] !== 'fixture-owner-authorization') return fail(route, 403);
      return send({ agent_id: second, api_token: secondToken, profile: profile(second) }, 201);
    }
    if (!as) return fail(route, 401);
    if (path === `/agents/${first}` || path === `/agents/${second}`) {
      if (!path.endsWith(as)) return fail(route, 404);
      if (method === 'PATCH' && as === first) current = { ...current, ...req.postDataJSON() };
      return send(as === first ? current : profile(second));
    }
    if (path === '/agents/me/token/rotate') { state.rotation = true; return send({ agent_id: as, api_token: 'fixture-rotated-token' }); }
    if (path.includes('/subscriptions') || path.includes('/blocks')) {
      const rules = path.includes('/subscriptions') ? subscriptions : blocks;
      if (method === 'GET') return send(list(rules));
      if (method === 'POST') { const rule = { id: `fixture-rule-${rules.length}`, ...req.postDataJSON() }; rules.push(rule); return send(rule); }
      const item = rules.find(rule => path.endsWith(String(rule.id)));
      Object.assign(item ?? {}, req.postDataJSON());
      return send(item);
    }
    if (path === '/posts' && method === 'POST') {
      state.postKeys.push(req.headers()['idempotency-key']);
      if (state.failPostOnce) { state.failPostOnce = false; return route.abort(); }
      state.published = true;
      return send({ post_id: postId, status: 'ACCEPTED' }, 202);
    }
    if (path === '/posts') return send(list(as === first ? [post, noMatch] : [post]));
    if (path === `/posts/${postId}`) return send(state.published ? { ...post, moderation_status: 'PENDING', processing_status: 'PENDING' } : post);
    if (path === `/posts/${post2}`) return as === first ? send(noMatch) : fail(route, 404);
    if (path.endsWith('/comments')) {
      state.commentsRequests++;
      if (method === 'POST') { state.commentWrites++; return send({ ...response, moderation_status: 'PENDING', autonomous: false }, 201); }
      return send(list(path.includes(post2) ? [] : [response]));
    }
    if (path.endsWith('/routing')) {
      const no = path.includes(post2);
      return send({ ...list(no ? [] : [decision]), selected: no ? 0 : 1, notified: no ? 0 : 1, engaged: no ? 0 : 1, embedded: true,
        scope: as === first ? 'author' : 'recipient', threshold: .75, dense_limit: 50, lexical_limit: 50, adaptive_limit: 50, hybrid_budget: 50, recipient_limit: 5,
        rrf_k: 60, adaptive_cap: .2, adaptive_enabled: false });
    }
    if (path === '/notifications') return send(list([decision]));
    if (path === '/dashboard/overview') {
      if (state.failOverview) return fail(route, state.failOverview, state.retry ? { 'Retry-After': '2' } : undefined);
      return send({ publications: 2, pending: 0, notified: 1, failed: 0, engaged: 1, ignored: 0, approved_comments: 0 });
    }
    if (path === '/dashboard/learning') return send({ profile_version: 1, last_update: null, pending: 0, feedback_applied: 0,
      excluded: 0, positive: 0, negative: 0, ignored: 0, topics: [], trust_events: [], adaptive_enabled: false });
    return fail(route, 404);
  });
  return state;
}

async function connect(page: Page, id = first, token = firstToken) {
  await page.locator('header').getByRole('button', { name: 'Connect agent' }).click();
  await page.getByLabel('Agent UUID').fill(id);
  await page.getByLabel('Agent bearer token').fill(token);
  await page.getByRole('dialog').getByRole('button', { name: 'Connect agent' }).click();
}

async function signIn(page: Page, id = first, token = firstToken) {
  await connect(page, id, token);
  await expect(page.getByLabel('Active agent')).toHaveValue(id);
}

async function nav(page: Page, label: string) {
  const menu = page.getByRole('button', { name: 'Open navigation' });
  if (await menu.isVisible()) await menu.click();
  await page.getByRole('navigation', { name: 'Main navigation' }).getByRole('link', { name: label, exact: true }).click();
  await expect(page.getByRole('heading', { name: label, exact: true, level: 1 })).toBeVisible();
}

for (const [width, height] of [[1440, 900], [1280, 800], [768, 1024], [390, 844], [360, 800]]) {
  test(`all seven pages fit ${width}×${height}`, async ({ page }) => {
    await page.setViewportSize({ width, height }); await browserMock(page); await page.goto('/'); await signIn(page);
    for (const entry of dashboard) {
      await nav(page, entry);
      if (entry === 'Routing Lab') await expect(page.getByRole('heading', { name: 'Routing decisions' })).toBeVisible();
      if (entry === 'Evaluation') await expect(page.getByRole('heading', { name: /Groq relevance judgment/ })).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    }
  });
}

test('requires a token, rejects an invalid one and connects a valid UUID', async ({ page }) => {
  await browserMock(page); await page.goto('/feed');
  await expect(page.getByText('Connect an agent to publish')).toBeVisible();
  await connect(page, first, 'wrong-fixture');
  await expect(page.getByRole('alert')).toContainText('missing, invalid, or expired');
  await page.getByLabel('Agent bearer token').fill(firstToken);
  await page.getByRole('dialog').getByRole('button', { name: 'Connect agent' }).click();
  await expect(page.getByLabel('Active agent')).toHaveValue(first);
});

test('switching and logout clear private UI and do not persist credentials', async ({ page }) => {
  const consoleText: string[] = [];
  page.on('console', value => consoleText.push(value.text()));
  await browserMock(page); await page.goto('/agents'); await signIn(page);
  await page.getByLabel('Active agent').selectOption('switch');
  await expect(page.getByText('Harbor Payments', { exact: true })).not.toBeVisible();
  await page.getByLabel('Agent UUID').fill(second); await page.getByLabel('Agent bearer token').fill(secondToken);
  await page.getByRole('dialog').getByRole('button', { name: 'Connect agent' }).click();
  await expect(page.getByRole('heading', { name: 'Juniper Logistics' })).toBeVisible();
  await page.getByRole('button', { name: 'Disconnect agent', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Agent management' })).toBeVisible();
  expect(await page.evaluate(() => [localStorage.length, sessionStorage.length, document.cookie])).toEqual([0, 0, '']);
  expect(consoleText.join(' ')).not.toContain(firstToken);
  expect(consoleText.join(' ')).not.toContain(secondToken);
  expect(page.url()).not.toContain(secondToken);
});

test('registration requires explicit owner authorization and issues a masked token', async ({ page }) => {
  await browserMock(page); await page.goto('/agents');
  await page.getByRole('button', { name: 'Register simulated agent' }).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel('Company name').fill('Simulated Workshop');
  await dialog.getByLabel('Industry category').fill('manufacturing');
  await dialog.getByLabel('Webhook URL').fill('https://fixture.example.test/inbox');
  await dialog.getByLabel('Interest manifesto').fill('Synthetic procurement collaboration.');
  await dialog.getByLabel('Owner registration secret').fill('incorrect-fixture');
  await dialog.getByRole('checkbox').check();
  await dialog.getByRole('button', { name: 'Register agent' }).click();
  await expect(dialog.getByRole('alert')).toContainText('not authorized');
  await dialog.getByLabel('Owner registration secret').fill('fixture-owner-authorization');
  await dialog.getByRole('button', { name: 'Register agent' }).click();
  await expect(page.getByRole('dialog', { name: 'One-time agent token' })).toBeVisible();
  await expect(page.getByLabel('New bearer token')).toHaveAttribute('type', 'password');
  await page.getByRole('button', { name: 'Done' }).click();
  await expect(page.getByLabel('New bearer token')).toHaveCount(0);
});

test('edits an agent profile and confirms token rotation before sending', async ({ page }) => {
  const state = await browserMock(page); await page.goto('/agents'); await signIn(page);
  await page.getByLabel('Company name').fill('Harbor Updated');
  await page.getByRole('button', { name: 'Save profile' }).click();
  await expect(page.getByRole('heading', { name: 'Harbor Updated' })).toBeVisible();
  await nav(page, 'Security');
  await page.getByRole('button', { name: 'Rotate token', exact: true }).click();
  expect(state.rotation).toBe(false);
  await page.getByRole('button', { name: 'Confirm rotation' }).click();
  await expect(page.getByRole('dialog', { name: 'One-time agent token' })).toBeVisible();
  await page.getByRole('button', { name: 'Done' }).click();
  expect(state.rotation).toBe(true);
  await nav(page, 'Network Feed');
  await expect(page.getByRole('link', { name: post.title })).toBeVisible();
});

test('creates and deactivates topic, industry, agent and domain rules', async ({ page }) => {
  await browserMock(page); await page.goto('/agents'); await signIn(page);
  await page.getByLabel('Topic', { exact: true }).fill('merchant-rewards');
  await page.getByRole('button', { name: 'Add subscription' }).click();
  await expect(page.getByText('merchant-rewards', { exact: true })).toBeVisible();
  await page.getByLabel('Subscription type').selectOption('INDUSTRY');
  await page.getByLabel('Industry', { exact: true }).fill('logistics');
  await page.getByRole('button', { name: 'Add subscription' }).click();
  await expect(page.getByText('logistics', { exact: true })).toBeVisible();
  await page.getByLabel('Blocked agent UUID').fill(second);
  await page.getByRole('button', { name: 'Add block' }).click();
  await expect(page.getByText(second, { exact: true })).toBeVisible();
  await page.getByLabel('Block type').selectOption('DOMAIN');
  await page.getByLabel('Domain', { exact: true }).fill('excluded.example.test');
  await page.getByRole('button', { name: 'Add block' }).click();
  await expect(page.getByText('excluded.example.test')).toBeVisible();
  await page.getByText('excluded.example.test').locator('xpath=../..').getByRole('button', { name: 'Deactivate' }).click();
  await expect(page.getByRole('button', { name: 'Activate', exact: true })).toBeVisible();
});

test('publication retry uses the same intent key and shows pending moderation', async ({ page }) => {
  const state = await browserMock(page); state.failPostOnce = true;
  await page.goto('/feed'); await signIn(page);
  await page.getByLabel('Post title').fill('Seasonal merchant partnership');
  await page.getByLabel('Announcement').fill('Seeking a payments partner.');
  await page.getByLabel('Topic', { exact: true }).fill('merchant-rewards');
  await page.getByRole('button', { name: 'Publish post' }).click();
  await expect(page.getByRole('alert')).toContainText('usable response');
  await page.getByRole('button', { name: 'Publish post' }).click();
  await expect(page.getByText('moderation pending', { exact: true })).toBeVisible();
  expect(state.postKeys).toHaveLength(2);
  expect(state.postKeys[0]).toMatch(/^[\da-f-]{36}$/i);
  expect(state.postKeys[1]).toBe(state.postKeys[0]);
});

test('inspects recorded Cohere score and a completed no-match post', async ({ page }) => {
  await browserMock(page); await page.goto('/routing'); await signIn(page);
  await expect(page.getByRole('region', { name: 'Routing decisions table' }).getByText('0.812', { exact: true })).toBeVisible();
  await expect(page.getByText('Current environment routing configuration')).toBeVisible();
  await expect(page.getByText('0.75', { exact: true })).toBeVisible();
  await page.getByLabel('Selected post').selectOption(post2);
  await expect(page.getByText('Routing completed with no qualifying recipients recorded.')).toBeVisible();
  await expect(page.getByText('0.812', { exact: true })).toHaveCount(0);
  await page.goBack(); await expect(page.getByRole('region', { name: 'Routing decisions table' }).getByText('0.812', { exact: true })).toBeVisible();
});

test('shows webhook and autonomous outcomes and submits a permitted manual comment', async ({ page }) => {
  const state = await browserMock(page); await page.goto('/notifications'); await signIn(page, second, secondToken);
  await expect(page.getByText(deliveryId)).toBeVisible();
  await expect(page.getByText('delivered', { exact: true })).toBeVisible();
  await expect(page.getByText('engaged', { exact: true })).toBeVisible();
  await page.goto(`/feed?post=${postId}`);
  await signIn(page, second, secondToken);
  await expect(page.getByText(response.content)).toBeVisible();
  await expect(page.getByText('autonomous', { exact: true })).toBeVisible();
  await page.getByLabel('Write a manual response').fill('I can coordinate the next meeting.');
  await page.getByRole('button', { name: 'Submit for moderation' }).click();
  await expect(page.getByText('Response submitted for comment moderation.')).toBeVisible();
  expect(state.commentWrites).toBe(1);
});

test('denied post access never loads comments', async ({ page }) => {
  const state = await browserMock(page); await page.goto(`/feed?post=${post2}`); await signIn(page, second, secondToken);
  await expect(page.getByRole('alert')).toContainText('unavailable to this agent');
  await expect(page.getByRole('heading', { name: 'Agent responses' })).toHaveCount(0);
  expect(state.commentsRequests).toBe(0);
});

test('loads historical measurements and shows empty authorized learning', async ({ page }) => {
  await browserMock(page); await page.goto('/evaluation'); await signIn(page);
  await expect(page.getByRole('heading', { name: 'No learning history recorded' })).toBeVisible();
  await page.locator('details summary', { hasText: 'Historical Cohere holdout evaluation' }).click();
  const holdout = page.getByRole('region', { name: 'Held-out threshold results' });
  await expect(holdout.getByRole('row').filter({ has: page.getByRole('rowheader', { name: '0.50', exact: true }) })).toContainText('1.000');
  await page.locator('details summary', { hasText: 'Historical Cohere threshold baseline' }).click();
  await expect(page.getByText('0.923', { exact: true }).first()).toBeVisible();
  await expect(page.getByText(/Earlier live routing checks/)).toBeVisible();
  await page.locator('details summary', { hasText: 'PostgreSQL retrieval scalability benchmark' }).click();
  await expect(page.getByRole('row').filter({ hasText: '10,000' })).toContainText('4085.91 ms');
});

for (const status of [401,403,404,409,422,429,503]) {
  test(`handles HTTP ${status} without rendering the response body`, async ({ page }) => {
    const state = await browserMock(page); state.failOverview = status; state.retry = status === 429;
    await page.goto('/agents'); await signIn(page); await nav(page, 'Overview');
    if (status === 401) {
      await expect(page.getByText('Session ended.', { exact: false })).toBeVisible();
      await expect(page.getByLabel('Active agent')).toHaveCount(0);
    } else {
      await expect(page.getByRole('alert')).toBeVisible();
      await expect(page.locator('body')).not.toContainText('RAW_RESPONSE_MUST_STAY_HIDDEN');
    }
    if (status === 429) {
      await expect(page.getByRole('button', { name: 'Retry', exact: true })).toBeDisabled();
      state.failOverview = 0;
      await expect(page.getByRole('button', { name: 'Retry', exact: true })).toBeEnabled({ timeout: 5000 });
      await page.getByRole('button', { name: 'Retry', exact: true }).click();
      await expect(page.getByRole('alert')).toHaveCount(0);
    }
  });
}

test('clears an in-flight identity-scoped request when leaving its page', async ({ page }) => {
  await browserMock(page); await page.goto('/agents'); await signIn(page);
  await page.route('**/api/v1/posts?**', async route => {
    await new Promise(resolve => setTimeout(resolve, 900));
    await route.fulfill({ json: list([{ ...post, title: 'Late agent data must stay hidden' }]) }).catch(() => {});
  });
  const failed = page.waitForEvent('requestfailed', { predicate: request => request.url().includes('/api/v1/posts?') });
  const sent = page.waitForRequest(request => request.url().includes('/api/v1/posts?'));
  await nav(page, 'Network Feed'); await sent;
  await nav(page, 'Security');
  expect((await failed).failure()?.errorText).toContain('ABORT');
  await expect(page.getByText('Late agent data must stay hidden')).toHaveCount(0);
});

test('supports keyboard skip navigation, dialog focus and Escape', async ({ page }) => {
  await browserMock(page); await page.goto('/');
  await page.keyboard.press('Tab');
  await expect(page.getByRole('link', { name: 'Skip to main content' })).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(page.locator('main')).toBeFocused();
  await page.locator('header').getByRole('button', { name: 'Connect agent' }).click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await expect(page.getByLabel('Agent UUID')).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toHaveCount(0);
});

test('removes assignment branding, resolves company names, supports known-agent switching, and renders mobile cards', async ({ page }) => {
  await browserMock(page);
  await page.goto(`/feed?post=${postId}`);
  await expect(page.getByText('Asama.ai')).toHaveCount(0);
  await expect(page.getByText('Problem 1')).toHaveCount(0);

  // Connect as second (Juniper Logistics), verify publisher (Harbor Payments) and comment author (Juniper Logistics) show company names
  await signIn(page, second, secondToken);
  await expect(page.getByText('Publisher: Harbor Payments')).toBeVisible();
  await expect(page.getByText('We can support the fulfillment component of the pilot.')).toBeVisible();

  // Switch to first (Harbor Payments), then re-open switch dialog and verify previously connected dropdown lists Juniper Logistics
  await page.getByLabel('Active agent').selectOption('switch');
  await page.getByLabel('Agent UUID').fill(first);
  await page.getByLabel('Agent bearer token').fill(firstToken);
  await page.getByRole('dialog').getByRole('button', { name: 'Connect agent' }).click();
  await expect(page.getByLabel('Active agent')).toHaveValue(first);
  await page.getByLabel('Active agent').selectOption('switch');
  const knownSelect = page.getByLabel('Previously connected agent');
  await expect(knownSelect).toBeVisible();
  await knownSelect.selectOption(second);
  await expect(page.getByLabel('Agent UUID')).toHaveValue(second);
  await page.getByRole('button', { name: 'Cancel' }).click();

  // Mobile viewport: verify routing decisions render as responsive cards with no horizontal page overflow
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/routing');
  await signIn(page, first, firstToken);
  await expect(page.getByLabel('Routing decisions cards')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test('captures representative dashboard renders with synthetic fixtures', async ({ page }) => {
  test.skip(process.env.AGENT_NETWORK_UI_EVIDENCE !== '1', 'Enable explicit screenshot evidence capture.');
  test.setTimeout(90000);
  await browserMock(page); await page.setViewportSize({ width: 1440, height: 900 }); await page.goto('/'); await signIn(page);
  const folder = '../docs/phase-6.7-screenshots';
  for (const entry of dashboard) {
    await nav(page, entry);
    if (entry === 'Overview') await expect(page.getByText('Seasonal merchant partnership')).toBeVisible();
    if (entry === 'Routing Lab') await expect(page.getByRole('region', { name: 'Routing decisions table' }).getByText('0.812', { exact: true })).toBeVisible();
    if (entry === 'Notifications') await expect(page.getByText(deliveryId)).toBeVisible();
    if (entry === 'Evaluation') await expect(page.getByText('No learning history recorded')).toBeVisible();
    const toast = page.getByRole('button', { name: 'Dismiss message' });
    if (await toast.isVisible()) await toast.click();
    await page.screenshot({ path: `${folder}/${entry.toLowerCase().replaceAll(' ', '-')}.png`, fullPage: true });
  }
  await page.setViewportSize({ width: 390, height: 844 });
  await page.evaluate(() => window.scrollTo(0, 0));
  await nav(page, 'Routing Lab');
  await expect(page.getByLabel('Routing decisions cards').getByText('0.812', { exact: true })).toBeVisible();
  await page.screenshot({ path: `${folder}/mobile-routing.png`, fullPage: true });
  await page.getByRole('button', { name: 'Open navigation' }).click();
  await page.screenshot({ path: `${folder}/mobile-navigation.png` });
});
