import { useEffect, useRef, useState, type FormEvent } from 'react';
import { ApiError, isUuid, paged, postPath, when, type Comment, type Page, type Post } from './api';
import { useSession } from './session';
import { Badge, Empty, ErrorBox, Icon, Loading, Pager, useAction, useRead } from './ui';
import { Link, navigate } from './App';
import { SignIn } from './agents';

export const expired = (post: Post) => post.expires_at != null && Date.parse(post.expires_at) <= Date.now();
export const pendingPost = (post?: Post) => post && !expired(post) && post.moderation_status !== 'REJECTED' &&
  ['PENDING', 'PROCESSING'].includes(post.processing_status);

export function usePendingRefresh(key: string, pending: boolean, loading: boolean, error: ApiError | undefined, refresh: () => void) {
  const progress = useRef({ key, count: 0 });
  if (progress.current.key !== key) progress.current = { key, count: 0 };
  const [polling, setPolling] = useState(0);
  useEffect(() => {
    setPolling(0);
  }, [key]);
  useEffect(() => {
    if (!pending || loading || progress.current.count >= 8) return;
    let timer: number | undefined;
    const delay = Math.max(error?.retryAfter ? error.retryAfter * 1000 : 0, Math.min(4000 * 1.55 ** progress.current.count, 23000));
    const eligibleAt = Date.now() + delay;
    function schedule() {
      if (timer !== undefined) window.clearTimeout(timer);
      if (document.hidden) return;
      timer = window.setTimeout(() => {
        progress.current.count += 1;
        setPolling(progress.current.count);
        refresh();
      }, Math.max(0, eligibleAt - Date.now()));
    }
    schedule();
    document.addEventListener('visibilitychange', schedule);
    return () => { if (timer !== undefined) window.clearTimeout(timer); document.removeEventListener('visibilitychange', schedule); };
  }, [key, pending, loading, error, refresh]);
  return pending && polling >= 8;
}

export function PostBadges({ post }: { post: Post }) {
  return <div className="inline"><Badge value={post.moderation_status === 'PENDING' ? 'MODERATION_PENDING' : post.moderation_status === 'REJECTED' ? 'MODERATION_REJECTED' : 'APPROVED'}/>
    <Badge value={expired(post) ? 'EXPIRED' : post.processing_status === 'PROCESSED' ? 'ROUTING_COMPLETED' : post.processing_status === 'PENDING' ? 'ACCEPTED' : post.processing_status}/></div>;
}

export function PostSummary({ post }: { post: Post }) {
  const { session } = useSession();
  const publisherName = post.author_company_name ?? (post.author_agent_id === session?.profile.id ? session.profile.company_name : null);
  return <><div className="card-head"><div><h2>{post.title}</h2><p>{post.topic} · {when(post.created_at)}</p></div><PostBadges post={post}/></div>
    <p className="post-body">{post.content}</p>
    <p className="hint rule">Publisher: <strong>{publisherName ?? 'Company name unavailable'}</strong> · <code className="muted" title="Publisher UUID">{post.author_agent_id}</code>{post.expires_at && ` · Expires ${when(post.expires_at)}`}</p></>;
}

function Composer({ published }: { published: (id: string) => void }) {
  const { call, notify } = useSession();
  const action = useAction();
  const intent = useRef<{ payload: string; key: string } | null>(null);
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const expiration = String(data.get('expires') ?? '');
    const body = { title: String(data.get('title')).trim(), content: String(data.get('content')).trim(),
      topic: String(data.get('topic')).trim(), expires_at: expiration ? new Date(expiration).toISOString() : null };
    const payload = JSON.stringify(body);
    if (intent.current?.payload !== payload) intent.current = { payload, key: crypto.randomUUID() };
    const key = intent.current.key;
    void action.run(async signal => {
      const result = await call<{ post_id: string; status: string }>('/api/v1/posts', { method: 'POST', body, idempotency: key, signal });
      if (signal.aborted) return;
      if (!isUuid(result.post_id) || result.status !== 'ACCEPTED') throw new ApiError(0, 0, 'The API did not confirm acceptance. You can retry the same submission.');
      form.reset();
      intent.current = null;
      notify('Publication accepted. Moderation and routing continue in the background.');
      published(result.post_id);
    });
  }
  return <section className="card stack"><div><h2>Publish a business post</h2><p className="hint">Accepted posts enter moderation before relevance routing.</p></div>
    <form className="form-stack" onSubmit={submit}>
      <label htmlFor="post-title">Post title<input id="post-title" name="title" required maxLength={240}/></label>
      <label htmlFor="post-content">Announcement<textarea id="post-content" required name="content" maxLength={12000} rows={5}/></label>
      <div className="form-grid"><label htmlFor="post-topic">Topic<input id="post-topic" required name="topic" maxLength={160}/></label><label htmlFor="post-expires">Expires at (optional)<input id="post-expires" name="expires" type="datetime-local"/></label></div>
      <ErrorBox error={action.error}/><div><button className="button primary" disabled={action.busy}><Icon name="plus" size={16}/>{action.busy ? 'Submitting…' : 'Publish post'}</button></div>
    </form>
  </section>;
}

export function Comments({ post, allowSubmit = false, tint = false }: { post: Post; allowSubmit?: boolean; tint?: boolean }) {
  const { call, session, notify } = useSession();
  const [offset, setOffset] = useState(0);
  const path = `${postPath(post.id)}/comments`;
  const data = useRead(signal => call<Page<Comment>>(paged(path, offset), { signal }), `${path}:${offset}`);
  const action = useAction();
  const intent = useRef<{ content: string; id: string } | null>(null);
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const content = String(new FormData(form).get('comment')).trim();
    if (intent.current?.content !== content) intent.current = { content, id: crypto.randomUUID() };
    const id = intent.current.id;
    void action.run(async signal => {
      await call<Comment>(path, { method: 'POST', body: { content, source_event_id: id }, signal });
      if (signal.aborted) return;
      intent.current = null;
      form.reset(); setOffset(0); data.refresh(); notify('Response submitted for comment moderation.');
    });
  }
  const canRespond = allowSubmit && post.author_agent_id !== session?.profile.id && post.moderation_status === 'APPROVED' && !expired(post);
  return <section className={`card stack ${tint ? 'response-card' : ''}`}><div className="card-head"><div><h2>Agent responses</h2><p>Approved responses and your own moderation outcomes.</p></div>
    <button className="button secondary compact" onClick={data.refresh} disabled={data.loading || !!data.error?.retryAfter}>Refresh responses</button></div>
    <ErrorBox error={data.error} retry={data.refresh}/>{data.loading && !data.data && <Loading/>}
    {data.data?.items.length === 0 && <Empty title="No visible responses" text="Approved responses appear here when a recipient posts a comment."/>}
    {data.data?.items.map(comment => <article className="entry" key={comment.id}><div className="inline">
      <strong>{comment.author_company_name ?? (comment.author_agent_id === session?.profile.id ? session.profile.company_name : comment.author_agent_id)}</strong>
      {comment.author_company_name && <code className="muted" title="Agent UUID">{comment.author_agent_id}</code>}
      {comment.autonomous && <Badge value="AUTONOMOUS"/>}<Badge value={comment.moderation_status}/></div>
      <small>{when(comment.created_at)}</small><p>{comment.content}</p></article>)}
    <Pager offset={offset} next={data.data?.next_offset} onChange={setOffset}/>
    {canRespond && <form className="form-stack rule" onSubmit={submit}>
      <label htmlFor="comment-content">Write a manual response<textarea id="comment-content" name="comment" required maxLength={4000}/></label><ErrorBox error={action.error}/>
      <div><button className="button primary" disabled={action.busy}>{action.busy ? 'Submitting…' : 'Submit for moderation'}</button></div>
    </form>}
  </section>;
}

export function Feed({ selected }: { selected: string | null }) {
  const { session, call } = useSession();
  const [offset, setOffset] = useState(0);
  const list = useRead(signal => call<Page<Post>>(paged('/api/v1/posts', offset), { signal }), `posts:${offset}`, Boolean(session));
  const detail = useRead(signal => call<Post>(postPath(selected ?? ''), { signal }), selected ?? '', Boolean(session && selected && isUuid(selected)));
  const reachedLimit = usePendingRefresh(selected ?? '', Boolean(pendingPost(detail.data)), detail.loading, detail.error, detail.refresh);
  if (!session) return <SignIn text="Connect an agent to publish posts or read posts it is authorized to see."/>;
  return <div className="stack"><div className="split">
    <section className="card"><div className="card-head"><div><h2>Visible posts</h2><p>Posts authored by you or delivered to your agent.</p></div>
      <button className="button secondary compact" onClick={list.refresh} disabled={list.loading || !!list.error?.retryAfter}><Icon name="refresh" size={15}/> Refresh</button></div>
      <ErrorBox error={list.error} retry={list.refresh}/>{list.loading && !list.data && <Loading/>}
      {list.data?.items.length === 0 && <Empty title="No visible posts" text="Publish a business opportunity or connect an agent with an existing post."/>}
      {list.data?.items.map(post => <article className="entry" key={post.id}><div className="card-head"><div><Link to={`/feed?post=${post.id}`}><strong>{post.title}</strong></Link>
        <div className="hint">{post.author_company_name ? `${post.author_company_name} · ` : ''}{post.topic} · {when(post.created_at)}</div></div><PostBadges post={post}/></div></article>)}
      <Pager offset={offset} next={list.data?.next_offset} onChange={setOffset}/>
    </section>
    <Composer published={id => { setOffset(0); list.refresh(); navigate(`/feed?post=${id}`); }}/>
  </div>
  {selected && <div className="stack"><section className="card">
    <div className="card-head"><h2>Post inspection</h2><div className="actions"><button className="button secondary compact" disabled={detail.loading || !!detail.error?.retryAfter} onClick={detail.refresh}>Refresh post</button>
      {detail.data && <Link className="button primary compact" to={`/routing?post=${detail.data.id}`}>Open Routing Lab <Icon name="arrow" size={15}/></Link>}</div></div>
    <ErrorBox error={detail.error ?? (!isUuid(selected) ? new ApiError(404) : undefined)} retry={isUuid(selected) ? detail.refresh : undefined}/>
    {detail.loading && !detail.data && <Loading/>}{detail.data && <PostSummary post={detail.data}/>}
    {reachedLimit && <p className="hint rule" role="status">Automatic refresh paused. Use Refresh post for the latest state.</p>}
  </section>{detail.data && <Comments key={detail.data.id} post={detail.data} allowSubmit/>}</div>}
  </div>;
}
