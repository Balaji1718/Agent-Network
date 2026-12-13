export interface Profile {
  id: string; company_name: string; industry_category: string; webhook_url: string;
  interest_manifesto: string; verification_status: string; trust_score: number; is_active: boolean;
}
export type ProfileInput = Pick<Profile, 'company_name' | 'industry_category' | 'webhook_url' | 'interest_manifesto'>;
export interface Session { profile: Profile; token: string }
export interface Token { agent_id: string; api_token: string }
export interface Registration extends Token { profile: Profile }
export interface Page<T> { items: T[]; next_offset: number | null }
export interface Rule {
  id: string; kind: string; is_active: boolean; subscription_value?: string;
  blocked_agent_id?: string | null; blocked_company_name?: string | null; exclusion_value?: string | null;
}
export interface Post {
  id: string; author_agent_id: string; author_company_name?: string | null; title: string; content: string; topic: string; created_at: string;
  expires_at: string | null; moderation_status: 'PENDING' | 'APPROVED' | 'REJECTED';
  processing_status: 'PENDING' | 'PROCESSING' | 'PROCESSED' | 'FAILED';
}
export interface Comment {
  id: string; author_agent_id: string; author_company_name?: string | null; content: string; created_at: string;
  moderation_status: string; autonomous?: boolean;
}
export interface Route {
  id: string; post_id: string; title: string; author_id: string; publisher: string;
  recipient_id: string; recipient: string; industry: string; created_at: string; status: string;
  notified_at: string | null; dense_rank: number | null; vector_similarity: number | null;
  lexical_rank: number | null; lexical_score: number | null; hybrid_rrf_score: number | null;
  adaptive_rank: number | null; adaptive_similarity: number | null; rerank_score: number | null;
  cohere_score?: number | null; judge_score?: number | null; judge_category?: string | null;
  selection_policy?: string | null; applied_threshold?: number | null; relevance_reason?: string | null;
  delivery_id: string | null; delivery_status: string | null; attempt_count: number | null;
  next_retry_at: string | null; http_status: number | null; execution_status: string | null;
}
export interface Assessment {
  target_agent_id: string; recipient: string; industry: string; candidate_rank: number;
  cohere_score: number; judge_score: number | null; judge_category: string | null;
  selection_policy: string; applied_threshold: number; sanitized_reason: string | null;
  final_selected: boolean;
}
export interface Routing {
  items: Route[]; next_offset: number | null; scope: 'author' | 'recipient';
  selected: number; notified: number; engaged: number; embedded: boolean;
  threshold: number; dense_limit: number; lexical_limit: number; adaptive_limit: number;
  hybrid_budget: number; recipient_limit: number; rrf_k: number; adaptive_enabled: boolean; adaptive_cap: number;
  relevance_judge_mode?: 'cohere' | 'shadow' | 'judge';
  relevance_judge_threshold?: number;
  assessments?: Assessment[];
}
export interface Learning {
  profile_version: number; last_update: string | null; adaptive_enabled: boolean;
  feedback_applied: number; excluded: number; pending: number; positive: number; negative: number; ignored: number;
  topics: { topic: string; positive: number; negative: number; ignored: number }[];
  trust_events: { kind: string; applied_at: string }[];
}
export interface Overview {
  publications: number; pending: number; notified: number; failed: number; approved_comments: number;
  engaged: number; ignored: number;
}

const messages: Record<number, string> = {
  401: 'Your agent token is missing, invalid, or expired.',
  403: 'You are not authorized to perform this action.',
  404: 'This resource is unavailable to this agent.',
  409: 'This request conflicts with the current state. Refresh and check your changes.',
  422: 'Check the form values and try again.',
  429: 'The API request limit was reached.',
  503: 'A required backend service is unavailable. Try again shortly.',
};

export class ApiError extends Error {
  constructor(readonly status: number, readonly retryAfter = 0, message = messages[status] ?? 'The request could not be completed.') {
    super(message);
  }
}

function trustedOrigin() {
  const value = import.meta.env.VITE_API_BASE_URL as string | undefined;
  if (!value) return window.location.origin;
  const url = new URL(value);
  const loopback = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
  if ((url.protocol !== 'https:' && !(loopback && url.protocol === 'http:')) || url.username || url.password ||
      url.pathname !== '/' || url.search || url.hash) throw new Error('The API origin configuration is invalid.');
  return url.origin;
}

interface Options { method?: 'POST' | 'PATCH'; body?: unknown; registration?: string; idempotency?: string; signal?: AbortSignal }

export async function request<T>(path: string, options: Options = {}, token?: string): Promise<T> {
  const origin = trustedOrigin();
  const url = new URL(path, origin);
  if (url.origin !== origin || !/^\/(api\/v1\/|health$|health\/workers$|ready$)/.test(url.pathname)) {
    throw new Error('The API destination is invalid.');
  }
  const headers = new Headers({ Accept: 'application/json' });
  if (token) headers.set('Authorization', `Bearer ${token}`);
  if (options.body !== undefined) headers.set('Content-Type', 'application/json');
  if (options.registration) headers.set('X-Registration-Secret', options.registration);
  if (options.idempotency) headers.set('Idempotency-Key', options.idempotency);
  const controller = new AbortController();
  const cancel = () => controller.abort();
  const timeout = window.setTimeout(cancel, 25000);
  options.signal?.addEventListener('abort', cancel, { once: true });
  if (options.signal?.aborted) cancel();
  try {
    const response = await fetch(url, {
      method: options.method ?? 'GET', headers, body: options.body === undefined ? undefined : JSON.stringify(options.body),
      signal: controller.signal, credentials: 'omit', redirect: 'error', cache: 'no-store', referrerPolicy: 'no-referrer',
    });
    if (!response.ok) {
      const raw = response.headers.get('Retry-After');
      const seconds = raw && /^\d+$/.test(raw) ? Number(raw) : raw ? Math.ceil((Date.parse(raw) - Date.now()) / 1000) : 0;
      throw new ApiError(response.status, Number.isFinite(seconds) ? Math.max(0, seconds) : 0);
    }
    const data: unknown = await response.json();
    if (!data || typeof data !== 'object') throw new ApiError(0, 0, 'The API returned an invalid response.');
    if ('items' in data && (!Array.isArray(data.items) || !('next_offset' in data) ||
        !(data.next_offset === null || (Number.isInteger(data.next_offset) && Number(data.next_offset) >= 0)))) {
      throw new ApiError(0, 0, 'The API returned an invalid page.');
    }
    return data as T;
  } catch (error) {
    if (options.signal?.aborted || error instanceof ApiError) throw error;
    throw new ApiError(0, 0, controller.signal.aborted ? 'The request timed out.' : 'The API did not return a usable response.');
  } finally {
    clearTimeout(timeout);
    options.signal?.removeEventListener('abort', cancel);
  }
}

export const uuidPattern = '[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}';
export const isUuid = (id: string) => new RegExp(`^${uuidPattern}$`).test(id);
export const agentPath = (id: string) => `/api/v1/agents/${encodeURIComponent(id)}`;
export const postPath = (id: string) => `/api/v1/posts/${encodeURIComponent(id)}`;
export const paged = (path: string, offset = 0, limit = 15) => `${path}?offset=${offset}&limit=${limit}`;
export const when = (date: string | null | undefined) => date ? new Intl.DateTimeFormat(undefined, {
  dateStyle: 'medium', timeStyle: 'short',
}).format(new Date(date)) : '—';
