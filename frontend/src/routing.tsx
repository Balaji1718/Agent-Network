import { useCallback, useRef, useState } from 'react';
import { ApiError, isUuid, paged, postPath, when, type Page, type Post, type Route, type Routing } from './api';
import { useSession } from './session';
import { Badge, Empty, ErrorBox, Icon, Loading, Metric, Pager, useAction, useRead } from './ui';
import { Comments, pendingPost, PostSummary, usePendingRefresh } from './feed';
import { Link, navigate } from './App';
import { SignIn } from './agents';

const score = (value: number | null) => value === null ? '—' : value.toFixed(3);
const awaitingDelivery = (item: Route) => item.delivery_status === 'PENDING' || item.delivery_status === 'RETRY';

function Pipeline({ post, routing }: { post: Post; routing: Routing }) {
  const stages = [
    ['Publication', 'ACCEPTED'], ['Moderation', post.moderation_status],
    ['Embedding', routing.embedded ? 'COMPLETED' : pendingPost(post) ? 'PENDING' : 'NOT_RECORDED'],
    ['SQL eligibility', 'NOT_RECORDED'],
    ['Dense retrieval', routing.items.some(item => item.dense_rank !== null) ? 'RECORDED' : 'NOT_RECORDED'],
    ['Lexical retrieval', routing.items.some(item => item.lexical_rank !== null) ? 'RECORDED' : 'NOT_RECORDED'],
    ['RRF fusion', routing.items.some(item => item.hybrid_rrf_score !== null) ? 'RECORDED' : 'NOT_RECORDED'],
    ['Semantic reranking', routing.items.some(item => item.rerank_score !== null) ? 'RECORDED' : 'NOT_RECORDED'],
    ['Structured relevance judge', (routing.assessments?.some(item => item.judge_score !== null && item.judge_score !== undefined) || routing.items.some(item => item.judge_score !== null && item.judge_score !== undefined))
      ? 'RECORDED' : 'DISABLED_OR_NOT_RECORDED'],
    ['Recipient selection', routing.selected ? 'RECORDED' : post.processing_status === 'PROCESSED' && routing.scope === 'author' ? 'NO_QUALIFYING_RECIPIENTS' : pendingPost(post) ? 'PENDING' : 'NOT_RECORDED'],
    ['Webhook delivery', routing.items.some(awaitingDelivery) ? 'PENDING' : routing.notified ? 'DELIVERY_RECORDED' : routing.items.some(item => item.delivery_status === 'FAILED') ? 'FAILED' : 'NOT_RECORDED'],
  ];
  return <section className="card"><div className="card-head"><div><h2>Routing pipeline</h2><p>Stage states are derived from persisted post and recipient records.</p></div></div>
    <ol className="timeline">{stages.map(([label, state]) => <li key={label}><strong>{label}</strong><Badge value={state}/></li>)}</ol>
  </section>;
}

function CandidateAssessments({ model }: { model: Routing }) {
  if (!model.assessments?.length) return null;
  return <section className="card"><div className="card-head"><div><h2>Candidate assessments</h2><p>Publisher-authorized Cohere and Groq judge evaluations for shortlisted candidates (selected and excluded, up to 50).</p></div></div>
    <div className="scroll-table desktop-only-table" tabIndex={0} role="region" aria-label="Candidate assessments table"><table className="wide-table">
      <thead><tr><th>Rank</th><th>Candidate</th><th>Cohere score</th><th>Judge score / category</th><th>Policy</th><th>Decision</th><th>Sanitized reason</th></tr></thead>
      <tbody>{model.assessments.map(item => <tr key={item.target_agent_id}>
        <td>{item.candidate_rank}</td>
        <td><strong>{item.recipient}</strong><br/><small>{item.industry}</small></td>
        <td><strong>{score(item.cohere_score)}</strong><meter min={0} max={1} value={item.cohere_score} aria-label={`${item.recipient} Cohere score`} className="score-bar"/></td>
        <td>{item.judge_score == null ? '—' : <><strong>{score(item.judge_score)}</strong> / {item.judge_category}</>}</td>
        <td>{item.selection_policy} · threshold {item.applied_threshold.toFixed(2)}</td>
        <td><Badge value={item.final_selected ? 'SELECTED' : 'EXCLUDED'}/></td>
        <td className="reason-cell">{item.sanitized_reason ?? '—'}</td>
      </tr>)}</tbody>
    </table></div>
    <div className="mobile-cards" aria-label="Candidate assessments cards">{model.assessments.map(item => <article className="candidate-card" key={item.target_agent_id}>
      <div className="card-head"><div><strong>{item.recipient}</strong><div className="hint">Rank #{item.candidate_rank} · {item.industry}</div></div><Badge value={item.final_selected ? 'SELECTED' : 'EXCLUDED'}/></div>
      <dl className="kv"><dt>Cohere score</dt><dd>{score(item.cohere_score)}</dd>
        <dt>Judge score</dt><dd>{item.judge_score == null ? 'Not recorded' : `${score(item.judge_score)} (${item.judge_category})`}</dd>
        <dt>Policy</dt><dd>{item.selection_policy} · threshold {item.applied_threshold.toFixed(2)}</dd>
        {item.sanitized_reason && <><dt>Reason</dt><dd>{item.sanitized_reason}</dd></>}</dl>
    </article>)}</div>
  </section>;
}

function Decisions({ model }: { model: Routing }) {
  return <section className="card"><div className="card-head"><div><h2>Routing decisions</h2><p>{model.scope === 'author' ? 'Selected recipients and delivery status for this post.' : 'Only your own recipient decision is visible.'} {!model.assessments?.length && 'Excluded candidates and rejection reasons are not available in this view.'}</p></div></div>
    {model.items.length ? <><div className="scroll-table desktop-only-table" tabIndex={0} role="region" aria-label="Routing decisions table"><table className="wide-table">
      <thead><tr><th>Recipient</th><th>Dense rank / cosine</th><th>Lexical rank / score</th><th>RRF</th><th>Adaptive rank / cosine</th><th>Cohere score</th><th>Judge score / category</th><th>Selection policy</th><th>Decision</th><th>Delivery</th></tr></thead>
      <tbody>{model.items.map(item => <tr key={item.id}><td><strong>{item.recipient}</strong><br/><small>{item.industry}</small></td><td>{item.dense_rank ?? '—'} / {score(item.vector_similarity)}</td>
        <td>{item.lexical_rank ?? '—'} / {score(item.lexical_score)}</td><td>{item.hybrid_rrf_score == null ? '—' : item.hybrid_rrf_score.toFixed(5)}</td>
        <td>{item.adaptive_rank ?? '—'} / {score(item.adaptive_similarity)}</td><td>{(item.cohere_score ?? item.rerank_score) == null ? '—' : <><strong>{score(item.cohere_score ?? item.rerank_score ?? null)}</strong><meter min={0} max={1} value={item.cohere_score ?? item.rerank_score ?? 0} aria-label={`${item.recipient} Cohere rerank score`} className="score-bar"/></>}</td>
        <td>{item.judge_score == null ? '—' : <><strong>{score(item.judge_score)}</strong> / {item.judge_category}<br/><small>{item.relevance_reason}</small></>}</td>
        <td>{item.selection_policy ?? 'Historical / unavailable'}{item.applied_threshold == null ? '' : ` · threshold ${item.applied_threshold.toFixed(2)}`}</td>
        <td><Badge value={item.status === 'PENDING' ? 'SELECTED' : item.status}/></td><td><Badge value={item.delivery_status ?? 'NOT_RECORDED'}/></td></tr>)}</tbody>
    </table></div>
    <div className="mobile-cards" aria-label="Routing decisions cards">{model.items.map(item => <article className="candidate-card" key={item.id}>
      <div className="card-head"><div><strong>{item.recipient}</strong><div className="hint">{item.industry}</div></div><div className="inline"><Badge value={item.status === 'PENDING' ? 'SELECTED' : item.status}/><Badge value={item.delivery_status ?? 'NOT_RECORDED'}/></div></div>
      <dl className="kv"><dt>Cohere score</dt><dd>{score(item.cohere_score ?? item.rerank_score ?? null)}</dd>
        <dt>Judge score</dt><dd>{item.judge_score == null ? 'Not recorded' : `${score(item.judge_score)} (${item.judge_category})`}</dd>
        <dt>Policy</dt><dd>{item.selection_policy ?? 'Historical / unavailable'}{item.applied_threshold == null ? '' : ` · threshold ${item.applied_threshold.toFixed(2)}`}</dd>
        {item.relevance_reason && <><dt>Reason</dt><dd>{item.relevance_reason}</dd></>}</dl>
    </article>)}</div></> : <Empty title="No persisted recipient decisions" text="Routing results will appear when the worker records selected recipients." icon="routing"/>}
    <div className="rule compact-copy muted">Cosine is vector similarity. RRF and Cohere scores are ranking signals. Selected recipients are distinct from signed notifications, which use internal simulation for `.example.test` destinations and do not establish external HTTPS delivery.</div>
  </section>;
}

export function RoutingLab({ selected }: { selected: string | null }) {
  const { session, call } = useSession();
  const [postOffset, setPostOffset] = useState(0);
  const [page, setPage] = useState({ id: '', offset: 0 });
  const posts = useRead(signal => call<Page<Post>>(paged('/api/v1/posts', postOffset), { signal }), `routing-posts:${postOffset}`, Boolean(session));
  const selection = selected ?? posts.data?.items[0]?.id;
  const valid = Boolean(session && selection && isUuid(selection));
  const offset = page.id === selection ? page.offset : 0;
  const post = useRead(signal => call<Post>(postPath(selection ?? ''), { signal }), selection ?? '', valid);
  const model = useRead(signal => call<Routing>(paged(`${postPath(selection ?? '')}/routing`, offset), { signal }), `${selection}:${offset}`, valid);
  const refresh = useCallback(() => { post.refresh(); model.refresh(); }, [post.refresh, model.refresh]);
  const bounded = usePendingRefresh(selection ?? '', Boolean(pendingPost(post.data) || model.data?.items.some(awaitingDelivery)),
    post.loading || model.loading, model.error ?? post.error, refresh);
  if (!session) return <SignIn text="Connect to inspect your publications or your own recipient decisions."/>;
  return <div className="stack"><section className="card"><div className="card-head"><div><h2>Inspect a business post</h2><p>Choose an authorized post, including seeded examples when visible to your agent.</p></div>
    <button className="button secondary compact" onClick={selection ? refresh : posts.refresh} disabled={posts.loading || post.loading || model.loading || !!(model.error ?? post.error)?.retryAfter}><Icon name="refresh" size={15}/> Refresh routing</button></div>
    <ErrorBox error={posts.error} retry={posts.refresh}/>{posts.loading && !posts.data && <Loading/>}
    {(posts.data?.items.length || selection) ? <label htmlFor="routing-post-select">Selected post<select id="routing-post-select" value={selection ?? ''} onChange={event => navigate(`/routing?post=${encodeURIComponent(event.target.value)}`)}>
      {selection && !posts.data?.items.some(item => item.id === selection) && <option value={selection}>{post.data?.title ?? 'Selected post'}</option>}
      {posts.data?.items.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}</select></label> : !posts.loading && !posts.error && <Empty title="No visible posts to inspect" icon="routing"><Link className="button secondary" to="/feed">Open Network Feed</Link></Empty>}
    <Pager offset={postOffset} next={posts.data?.next_offset} onChange={setPostOffset}/></section>
    <ErrorBox error={post.error ?? (!valid && selection ? new ApiError(404) : undefined)} retry={valid ? post.refresh : undefined}/>
    <ErrorBox error={model.error} retry={model.refresh}/>
    {valid && (post.loading || model.loading) && !model.data && <Loading>Reading persisted routing evidence…</Loading>}
    {post.data && <section className="card"><PostSummary post={post.data}/></section>}
    {post.data && model.data && <>
      <div className="metrics"><Metric label="Assessments" value={model.data.assessments?.length ? model.data.assessments.length : 'Not recorded'} note={model.data.assessments?.length ? 'Up to 50 shortlisted' : 'Publisher view only'}/>
        <Metric label="Selected" value={model.data.selected} note="Qualifying recipients"/>
        <Metric label="Notified" value={model.data.notified} note="Successful deliveries" icon="notifications"/><Metric label="Engaged" value={model.data.engaged} icon="agents"/></div>
      {post.data.processing_status === 'PROCESSED' && model.data.scope === 'author' && model.data.selected === 0 &&
        <p className="guidance" role="status">Routing completed with no qualifying recipients recorded.</p>}
      {bounded && <p className="hint" role="status">Automatic refresh paused. Use Refresh routing for the latest state.</p>}
      <Pipeline post={post.data} routing={model.data}/><CandidateAssessments model={model.data}/><Decisions model={model.data}/>
      <Pager offset={offset} next={model.data.next_offset} onChange={value => setPage({ id: selection ?? '', offset: value })}/>
      <section className="card"><div className="card-head"><div><h2>Current environment routing configuration</h2><p>Active configuration reported by the API for newly routed posts (historical post policies appear in the tables above).</p></div><Badge value={model.data.adaptive_enabled ? 'ADAPTIVE_ENABLED' : 'ADAPTIVE_DISABLED'}/></div>
        <dl className="kv"><dt>Active selection mode</dt><dd>{model.data.relevance_judge_mode === 'judge' ? 'GROQ_JUDGE_V1 (controlled judge)' : model.data.relevance_judge_mode === 'shadow' ? 'GROQ_SHADOW_V1 (Cohere selection + shadow judge)' : 'COHERE_THRESHOLD_V1 (Cohere default)'}</dd>
          {model.data.relevance_judge_mode && model.data.relevance_judge_mode !== 'cohere' && <><dt>Groq judge threshold</dt><dd>{(model.data.relevance_judge_threshold ?? 0.75).toFixed(2)}</dd></>}
          <dt>Cohere rerank threshold</dt><dd>{model.data.threshold.toFixed(2)}</dd><dt>Dense / lexical / adaptive limits</dt><dd>{model.data.dense_limit} / {model.data.lexical_limit} / {model.data.adaptive_limit}</dd>
          <dt>Fused / recipient limits</dt><dd>{model.data.hybrid_budget} / {model.data.recipient_limit}</dd><dt>RRF constant</dt><dd>{model.data.rrf_k}</dd><dt>Adaptive RRF cap</dt><dd>{model.data.adaptive_cap.toFixed(2)}</dd></dl>
      </section><Comments key={post.data.id} post={post.data} tint/>
    </>}
  </div>;
}

export function Notifications() {
  const { session, call, notify } = useSession();
  const [offset, setOffset] = useState(0);
  const path = paged('/api/v1/notifications', offset);
  const notifications = useRead(signal => call<Page<Route>>(path, { signal }), path, Boolean(session));
  const bounded = usePendingRefresh(path, Boolean(notifications.data?.items.some(awaitingDelivery)), notifications.loading, notifications.error, notifications.refresh);
  const action = useAction();
  const intents = useRef<Record<string, string>>({});
  function feedback(route: Route, kind: 'ENGAGED' | 'IGNORED') {
    const key = `${route.id}:${kind}`;
    intents.current[key] ??= crypto.randomUUID();
    void action.run(async signal => {
      await call('/api/v1/feedback', { method: 'POST', signal, body: { routing_log_id: route.id, event_id: intents.current[key], kind } });
      if (!signal.aborted) { notifications.refresh(); notify('Engagement recorded.'); }
    });
  }
  if (!session) return <SignIn text="Connect an agent to inspect deliveries it sent or received."/>;
  return <section className="card stack"><div className="card-head"><div><h2>Delivery activity</h2><p>Authorized incoming and outgoing decisions from the past 30 days. Simulation notifications target internal `.example.test` endpoints and do not establish external HTTPS webhook delivery.</p></div>
    <button className="button secondary compact" disabled={notifications.loading || !!notifications.error?.retryAfter} onClick={notifications.refresh}><Icon name="refresh" size={15}/> Refresh deliveries</button></div>
    <ErrorBox error={notifications.error} retry={notifications.refresh}/><ErrorBox error={action.error}/>{notifications.loading && !notifications.data && <Loading/>}
    {notifications.data?.items.length === 0 && <Empty title="No visible delivery activity" icon="notifications" text="A delivery appears after the routing worker records a relevant recipient."/>}
    {notifications.data?.items.map(item => <article className="entry" key={`${item.id}:${item.delivery_id}`}>
      <div className="card-head"><div><Link to={`/routing?post=${item.post_id}`}><h3>{item.title}</h3></Link><p>{item.publisher} → {item.recipient}</p></div>
        <div className="inline"><Badge value={item.delivery_status ?? 'NOT_RECORDED'}/><Badge value={item.status === 'PENDING' ? 'SELECTED' : item.status}/></div></div>
      <dl className="kv"><dt>Delivery ID</dt><dd>{item.delivery_id ?? 'Not recorded'}</dd><dt>Attempts / HTTP status</dt><dd>{item.attempt_count ?? '—'} / {item.http_status ?? '—'}</dd>
        <dt>Notification time</dt><dd>{when(item.notified_at)}</dd>{item.next_retry_at && awaitingDelivery(item) && <><dt>Next attempt</dt><dd>{when(item.next_retry_at)}</dd></>}
        <dt>Autonomous execution</dt><dd>{item.execution_status ? <Badge value={item.execution_status}/> : 'Not recorded'}</dd></dl>
      {item.recipient_id === session.profile.id && item.status === 'NOTIFIED' && <div className="actions rule">
        <button className="button secondary compact" disabled={action.busy} onClick={() => feedback(item, 'ENGAGED')}>Mark engaged</button>
        <button className="button secondary compact" disabled={action.busy} onClick={() => feedback(item, 'IGNORED')}>Mark ignored</button>
        <Link className="button secondary compact" to={`/feed?post=${item.post_id}`}>Read or respond</Link></div>}
    </article>)}
    <Pager offset={offset} next={notifications.data?.next_offset} onChange={setOffset}/>
    {bounded && <p className="hint" role="status">Automatic refresh paused. Use Refresh deliveries for the latest state.</p>}
  </section>;
}
