import { expect, test } from '@playwright/test';

const agentId = '00000000-0000-4000-8000-000000000001';
const agentToken = 'an_test_refinement_token_1234567890123456789';
const postId = '00000000-0000-4000-8000-000000000003';
const date = '2026-12-13T10:00:00Z';

test('Overview reflects live /health/workers states accurately', async ({ page }) => {
  let workerStatus = { status: 'running', stale: false, stage_errors: {} };
  let workerHttpStatus = 200;

  await page.route('**/health', route => route.fulfill({ json: { status: 'ok' } }));
  await page.route('**/ready', route => route.fulfill({ json: { status: 'ready' } }));
  await page.route('**/health/workers', route =>
    route.fulfill({ status: workerHttpStatus, json: workerStatus }),
  );

  await page.goto('/');
  await expect(page.getByText('Worker availability', { exact: true })).toBeVisible();
  await expect(page.getByText('running', { exact: true })).toBeVisible();
  await expect(page.getByText('Checked per job')).toBeVisible();

  workerStatus = { status: 'degraded', stale: false, stage_errors: { relay: 'TimeoutError' } };
  await page.getByRole('button', { name: 'Refresh system health' }).click();
  await expect(page.getByText('degraded', { exact: true })).toBeVisible();

  workerHttpStatus = 503;
  workerStatus = { status: 'stale', stale: true, stage_errors: {} };
  await page.getByRole('button', { name: 'Refresh system health' }).click();
  await expect(page.getByText('unavailable', { exact: true })).toBeVisible();
});

test('Routing Lab checks assessments for judge pipeline state and displays active judge config', async ({ page }) => {
  await page.route('**/health', route => route.fulfill({ json: { status: 'ok' } }));
  await page.route('**/health/workers', route => route.fulfill({ json: { status: 'running', stale: false } }));
  await page.route('**/ready', route => route.fulfill({ json: { status: 'ready' } }));
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname.slice('/api/v1'.length);
    if (path === `/agents/${agentId}`) {
      return route.fulfill({
        json: {
          id: agentId,
          company_name: 'Swiggy (simulation)',
          industry_category: 'food-delivery',
          webhook_url: 'https://swiggy.example.test/hook',
          interest_manifesto: 'Food delivery campaigns.',
          verification_status: 'UNVERIFIED',
          trust_score: 0.5,
          is_active: true,
        },
      });
    }
    if (path === '/posts') {
      return route.fulfill({
        json: {
          items: [
            {
              id: postId,
              title: 'No-match judge post',
              content: 'Specialized industrial announcement.',
              topic: 'industrial',
              author_agent_id: agentId,
              author_company_name: 'Swiggy (simulation)',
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
    if (path === `/posts/${postId}`) {
      return route.fulfill({
        json: {
          id: postId,
          title: 'No-match judge post',
          content: 'Specialized industrial announcement.',
          topic: 'industrial',
          author_agent_id: agentId,
          author_company_name: 'Swiggy (simulation)',
          moderation_status: 'APPROVED',
          processing_status: 'PROCESSED',
          created_at: date,
          expires_at: null,
        },
      });
    }
    if (path === `/posts/${postId}/routing`) {
      return route.fulfill({
        json: {
          items: [],
          next_offset: null,
          scope: 'author',
          selected: 0,
          notified: 0,
          engaged: 0,
          embedded: true,
          threshold: 0.75,
          dense_limit: 50,
          lexical_limit: 50,
          adaptive_limit: 50,
          hybrid_budget: 50,
          recipient_limit: 5,
          rrf_k: 60,
          adaptive_enabled: false,
          adaptive_cap: 0.2,
          relevance_judge_mode: 'judge',
          relevance_judge_threshold: 0.75,
          assessments: [
            {
              target_agent_id: '00000000-0000-4000-8000-000000000002',
              recipient: 'Bajaj Auto (simulation)',
              industry: 'automotive',
              candidate_rank: 1,
              cohere_score: 0.01,
              judge_score: 0.1,
              judge_category: 'IRRELEVANT',
              selection_policy: 'GROQ_JUDGE_V1',
              applied_threshold: 0.75,
              sanitized_reason: 'Unrelated industry.',
              final_selected: false,
            },
          ],
        },
      });
    }
    return route.fulfill({ json: { items: [], next_offset: null } });
  });

  await page.goto('/routing');
  await page.locator('header').getByRole('button', { name: 'Connect agent' }).click();
  await page.getByLabel('Agent UUID').fill(agentId);
  await page.getByLabel('Agent bearer token').fill(agentToken);
  await page.getByRole('dialog').getByRole('button', { name: 'Connect agent' }).click();
  await expect(page.getByLabel('Active agent')).toHaveValue(agentId);

  const judgeStep = page.locator('.timeline li', { hasText: 'Structured relevance judge' });
  await expect(judgeStep).toContainText('recorded');
  await expect(page.getByText('GROQ_JUDGE_V1 (controlled judge)')).toBeVisible();
  await expect(page.getByText('Groq judge threshold')).toBeVisible();
  await expect(page.getByText('Cohere rerank threshold')).toBeVisible();
});

test('Evaluation prioritizes Feedback learning and Groq qualification above historical details', async ({ page }) => {
  await page.route('**/health', route => route.fulfill({ json: { status: 'ok' } }));
  await page.route('**/health/workers', route => route.fulfill({ json: { status: 'running', stale: false } }));
  await page.route('**/ready', route => route.fulfill({ json: { status: 'ready' } }));

  await page.goto('/evaluation');
  const headings = await page.locator('main h2').allTextContents();
  expect(headings[0]).toBe('Feedback learning');
  expect(headings[1]).toContain('Groq relevance judgment');
  await expect(page.locator('details summary')).toHaveCount(3);
  await expect(page.locator('main')).not.toContainText(/Phase 6\.[468]/);
});
