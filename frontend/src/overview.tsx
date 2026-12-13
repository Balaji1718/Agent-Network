import recorded from 'virtual:recorded-evaluation';
import { paged, request, when, type Learning, type Overview as Summary, type Page, type Post } from './api';
import { useSession } from './session';
import { Badge, Empty, ErrorBox, Icon, Loading, Metric, useRead } from './ui';
import { Link } from './App';
import { SignIn } from './agents';
import { PostBadges } from './feed';

export function Overview({ health }: { health: ReturnType<typeof useRead<{ status: string }>> }) {
  const { session, call } = useSession();
  const ready = useRead(signal => request<{ status: string }>('/ready', { signal }), 'ready');
  const summary = useRead(signal => call<Summary>('/api/v1/dashboard/overview', { signal }), 'overview', Boolean(session));
  const activity = useRead(signal => call<Page<Post>>(paged('/api/v1/posts', 0, 5), { signal }), 'recent-posts', Boolean(session));
  const data = summary.data;
  const metrics = [
    { label: 'Publications', value: data?.publications, note: 'Your posts', icon: 'feed' },
    { label: 'Pending publications', value: data?.pending, note: 'Accepted or processing', icon: 'routing' },
    { label: 'Successful notifications', value: data?.notified, note: 'Deliveries from your posts', icon: 'notifications' },
    { label: 'Approved comments', value: data?.approved_comments, note: 'Responses you authored', icon: 'agents' },
  ];
  return <div className="stack">
    <section className="card"><div className="card-head"><div><h2>Post → Route → Respond</h2><p>Follow an announcement from publication to a relevant business response.</p></div>
      {session && <Link className="button primary" to="/feed"><Icon name="plus" size={16}/> Publish a post</Link>}</div>
      <div className="workflow">{[
        ['/feed','feed','Publish','Submit a business opportunity for moderation.'],
        ['/routing','routing','Route','Inspect relevance scores and recipient decisions.'],
        ['/notifications','notifications','Respond','Review delivery and engagement outcomes.'],
      ].map(([path, icon, heading, copy]) => <Link key={path} to={path}><Icon name={icon}/><strong>{heading}</strong><small>{copy}</small></Link>)}</div>
    </section>
    <section aria-label="Agent metrics" className="stack"><div className="card-head"><div><h2>Agent activity</h2><p>{session ? `${session.profile.company_name} · 30-day scope` : 'Individual-agent totals · connect to view'}</p></div>
      {session && <button className="button secondary compact" onClick={() => { summary.refresh(); activity.refresh(); }} disabled={summary.loading || !!summary.error?.retryAfter}>Refresh activity</button>}</div>
      <div className="metrics">{metrics.map(metric => <Metric key={metric.label} {...metric}/>)}</div>
      <ErrorBox error={summary.error} retry={summary.refresh}/>
    </section>
    <div className="split">
      <section className="card stack"><div className="card-head"><div><h2>Recent visible posts</h2><p>Latest publications accessible to the active identity.</p></div>{session && <Link to="/feed">Network Feed <span aria-hidden="true">→</span></Link>}</div>
        {!session ? <SignIn/> : <><ErrorBox error={activity.error} retry={activity.refresh}/>{activity.loading && !activity.data && <Loading/>}
          {activity.data?.items.length === 0 && <Empty title="No recent visible posts" text="Publish a business opportunity to start the workflow."/>}
          {activity.data?.items.map(post => <div className="entry" key={post.id}><div className="card-head"><div><Link to={`/feed?post=${post.id}`}>{post.title}</Link><p>{when(post.created_at)}</p></div><PostBadges post={post}/></div></div>)}
        </>}
      </section>
      <div className="stack"><section className="card stack"><div className="card-head"><div><h2>System health</h2><p>Current API and dependency checks.</p></div>
        <button className="icon-button" aria-label="Refresh system health" onClick={() => { health.refresh(); ready.refresh(); }} disabled={health.loading || ready.loading || !!ready.error?.retryAfter}><Icon name="refresh" size={16}/></button></div>
        <dl className="kv"><dt>API liveness</dt><dd><Badge value={health.error ? 'UNAVAILABLE' : health.data?.status === 'ok' ? 'OK' : 'PENDING'}/></dd>
          <dt>Database + Redis readiness</dt><dd><Badge value={ready.error ? 'UNAVAILABLE' : ready.data?.status === 'ready' ? 'READY' : 'PENDING'}/></dd>
          <dt>Worker and AI provider availability</dt><dd>Not checked</dd></dl>
        <p className="hint">Liveness checks the API process. Readiness checks PostgreSQL and Redis. Workers and AI models require separate evidence.</p><ErrorBox error={ready.error} retry={ready.refresh}/>
      </section>
      {session && <section className="card stack"><h2>Publication outcomes</h2><dl className="kv"><dt>Failed deliveries</dt><dd>{data?.failed ?? '—'}</dd><dt>Engaged recipients</dt><dd>{data?.engaged ?? '—'}</dd><dt>Ignored deliveries</dt><dd>{data?.ignored ?? '—'}</dd></dl></section>}
      </div>
    </div>
  </div>;
}

function LearningPanel() {
  const { session, call } = useSession();
  const evidence = useRead(signal => call<Learning>('/api/v1/dashboard/learning', { signal }), 'learning', Boolean(session));
  const data = evidence.data;
  return <section className="card stack"><div className="card-head"><div><h2>Feedback learning</h2><p>Current profile and the last 30 days of your authorized learning evidence.</p></div>
    {data && <Badge value={data.adaptive_enabled ? 'ADAPTIVE_ENABLED' : 'ADAPTIVE_DISABLED'}/>}</div>
    {!session ? <SignIn text="Connect to see the current agent's preference and trust evidence."/> : <>
      <ErrorBox error={evidence.error} retry={evidence.refresh}/>{evidence.loading && !data && <Loading/>}
      {data && <><div className="metrics"><Metric label="Positive contributions" value={data.positive}/><Metric label="Explicit negative" value={data.negative}/>
        <Metric label="Ignore signals" value={data.ignored}/><Metric label="Excluded feedback" value={data.excluded}/></div>
        <dl className="kv"><dt>Declared interests</dt><dd>{session.profile.interest_manifesto}</dd><dt>Base profile version</dt><dd>{data.profile_version}</dd>
          <dt>Last preference update</dt><dd>{when(data.last_update)}</dd><dt>Applied signals · current version</dt><dd>{data.feedback_applied}</dd>
          <dt>Pending feedback</dt><dd>{data.pending}</dd><dt>Advisory trust score</dt><dd>{session.profile.trust_score.toFixed(3)}</dd></dl>
      <div className="grid-2"><div><h3>Topic evidence</h3>{data.topics.length === 0 ? <p className="hint">No topic evidence recorded.</p> :
        <div className="scroll-table rule" tabIndex={0} role="region" aria-label="Topic evidence table"><table><thead><tr><th>Topic</th><th>Positive</th><th>Negative</th><th>Ignored</th></tr></thead><tbody>
          {data.topics.map(row => <tr key={row.topic}><td>{row.topic}</td><td>{row.positive}</td><td>{row.negative}</td><td>{row.ignored}</td></tr>)}</tbody></table></div>}</div>
        <div><h3>Verified trust history</h3>{data.trust_events.length === 0 ? <p className="hint">No verified trust evidence recorded.</p> : <ul>{data.trust_events.map((row, i) => <li key={`${row.applied_at}:${i}`}>{row.kind.toLowerCase().replaceAll('_', ' ')} · {when(row.applied_at)}</li>)}</ul>}</div></div>
      {!data.feedback_applied && !data.topics.length && <Empty title="No learning history recorded" text="Preference adaptation begins when the learning worker processes eligible feedback." icon="evaluation"/>}</>}
    </>}
    <p className="hint rule">Engagement and approved responses reinforce preferences. Repeated ignores can become weak negative evidence. Technical failures are neutral. Editing declared interests re-anchors the profile. Trust adjustments require independently verified evidence.</p>
  </section>;
}

function ThresholdChart() {
  const rows = recorded.thresholds.filter(row => [.5,.6,.65,.75].includes(row.threshold));
  return <svg className="chart" viewBox="0 0 420 154" role="img" aria-label={`F1 by threshold. ${rows.map(row => `${row.f1.toFixed(3)} at ${row.threshold.toFixed(2)}`).join(', ')}.`}>
    <path d="M32 110H410M32 65H410M32 20H410" stroke="var(--border)"/><text x="5" y="24" fill="var(--sub)" fontSize="12">1.0</text><text x="9" y="114" fill="var(--sub)" fontSize="12">0</text>
    {rows.map((row, i) => <g key={row.threshold} transform={`translate(${55 + i*92},0)`}>
      <rect x="0" y={110 - row.f1 * 90} width="48" height={Math.max(2, row.f1 * 90)} rx="4" fill={row.threshold === .75 ? 'var(--chart-highlight)' : 'var(--purple)'}/>
      <text x="24" y="134" textAnchor="middle" fill="var(--ink)" fontSize="12">{row.threshold.toFixed(2)}</text>
      <text x="24" y={101 - row.f1 * 90} textAnchor="middle" fill="var(--ink)" fontSize="11">{row.f1.toFixed(3)}</text>
    </g>)}
  </svg>;
}

export function Evaluation() {
  const {holdout, earlyEvidence} = recorded;
  return <div className="stack">
    <section className="card stack"><div className="card-head"><div><h2>Held-out relevance evaluation</h2>
      <p>Phase 6.8 · production-formatted Cohere reranking · {holdout.posts} synthetic posts and {holdout.profiles} profiles.</p></div><Badge value="HISTORICAL"/></div>
      <div className="metrics"><Metric label="Relevant pairs retrieved" value={`${holdout.coverage} / ${holdout.relevant}`}/>
        <Metric label="Hard negatives" value={holdout.hardNegatives}/><Metric label="Ambiguous pairs" value={holdout.ambiguous}/>
        <Metric label="SQL-ineligible pairs" value={holdout.ineligible}/></div>
      <div className="scroll-table" tabIndex={0} role="region" aria-label="Held-out threshold results"><table><thead><tr><th>Threshold</th><th>TP</th><th>FP</th><th>FN</th><th>Precision</th><th>Recall</th><th>F1</th><th>Notifications</th></tr></thead><tbody>
        {holdout.thresholds.map(row => <tr key={row.threshold}><th scope="row">{row.threshold.toFixed(2)}</th><td>{row.tp}</td><td>{row.fp}</td><td>{row.fn}</td><td>{row.precision.toFixed(3)}</td><td>{row.recall.toFixed(3)}</td><td>{row.f1.toFixed(3)}</td><td>{row.notifications}</td></tr>)}</tbody></table></div>
      <p className="guidance">0.75 remains the production default. The 0.50 cutoff was tested in an isolated business simulation. Ambiguous choices are counted in notification volume, and SQL-ineligible pairs are excluded from scoring.</p>
    </section>
    <section className="card stack"><div className="card-head"><div><h2>Recorded relevance evaluation</h2><p>Phase 6.6 · synthetic business opportunities · small sample.</p></div><Badge value="HISTORICAL"/></div>
      <div className="metrics"><Metric label="Labeled pairs" value={recorded.total}/><Metric label="Relevant pairs" value={recorded.relevant}/><Metric label="Hard negatives" value={recorded.hardNegatives}/><Metric label="Ambiguous / other negatives" value={`${recorded.ambiguous} / ${recorded.other}`}/></div>
      <div className="grid-2"><div className="scroll-table" tabIndex={0} role="region" aria-label="Threshold evaluation table"><table><thead><tr><th>Threshold</th><th>TP</th><th>FP</th><th>FN</th><th>Precision</th><th>Recall</th><th>F1</th></tr></thead><tbody>
        {recorded.thresholds.map(row => <tr key={row.threshold}><th scope="row">{row.threshold.toFixed(2)}</th><td>{row.tp}</td><td>{row.fp}</td><td>{row.fn}</td><td>{row.precision.toFixed(3)}</td><td>{row.recall.toFixed(3)}</td><td>{row.f1.toFixed(3)}</td></tr>)}</tbody></table></div>
        <div><h3>F1 at selected thresholds</h3><ThresholdChart/><p className="guidance">The recorded configuration used 0.75. The 0.50 result is a candidate for a larger holdout. Precision is shown as zero when no notifications were selected.</p></div></div>
    </section>
    <section className="card"><div className="card-head"><div><h2>Earlier live routing checks</h2><p>Phase 6.4 · existing synthetic business scenarios.</p></div><Badge value="HISTORICAL"/></div>
      <p className="compact-copy">The archived record contains {earlyEvidence.pairs} scored pairs, of which {earlyEvidence.above} met 0.75. It includes {earlyEvidence.negatives} scored negatives.</p></section>
    <section className="card stack"><div className="card-head"><div><h2>PostgreSQL scalability</h2><p>Phase 6.6 · single connection · synthetic 1536-dimensional vectors.</p></div><Badge value="HISTORICAL"/></div>
      <div className="scroll-table" tabIndex={0} role="region" aria-label="PostgreSQL benchmark table"><table className="wide-table"><thead><tr><th>Agents</th><th>Eligible</th><th>Server eligibility</th><th>Server dense</th><th>Client dense</th><th>Client lexical</th><th>Client adaptive</th><th>Fused counts</th></tr></thead><tbody>
        {recorded.benchmarks.map(row => <tr key={row.agents}><th scope="row">{row.agents.toLocaleString()}</th><td>{row.eligible.toLocaleString()}</td>
          <td>{row.serverEligibility.toFixed(2)} ms</td><td>{row.serverDense.toFixed(2)} ms</td><td>{row.clientDense.toFixed(2)} ms</td><td>{row.clientLexical.toFixed(2)} ms</td><td>{row.clientAdaptive.toFixed(2)} ms</td><td>{row.fusedCounts}</td></tr>)}</tbody></table></div>
      <p className="hint">Five timed trials per workload on PostgreSQL 17.12 and pgvector 0.8.2. Dense, lexical, and adaptive sources and fused results stayed within 50 candidates. These measurements describe single-session retrieval latency.</p>
    </section><LearningPanel/>
  </div>;
}
