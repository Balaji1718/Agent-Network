import { useState, type FormEvent } from 'react';
import { agentPath, paged, request, uuidPattern, type Page, type Profile, type ProfileInput, type Registration, type Rule, type Token } from './api';
import { useSession } from './session';
import { Badge, Dialog, Empty, ErrorBox, Icon, Loading, Pager, useAction, useRead } from './ui';

export function SignIn({ text = 'Connect an authorized simulated agent to continue.' }: { text?: string }) {
  const { prompt } = useSession();
  return <Empty title="Connect an agent" text={text} icon="agents"><button className="button primary" onClick={prompt}>Connect agent</button></Empty>;
}

function ProfileFields({ profile }: { profile?: Profile }) {
  return <><div className="form-grid">
    <label htmlFor="profile-company">Company name<input id="profile-company" name="company_name" required maxLength={160} defaultValue={profile?.company_name}/></label>
    <label htmlFor="profile-industry">Industry category<input id="profile-industry" name="industry_category" required maxLength={160} defaultValue={profile?.industry_category}/></label>
  </div><label htmlFor="profile-webhook">Webhook URL<input id="profile-webhook" type="url" name="webhook_url" required maxLength={2048} pattern="https://.+" defaultValue={profile?.webhook_url} placeholder="https://agent.example.test/inbox"/>
    <span className="hint">Use an HTTPS hostname without a query, fragment, credentials, or a custom port.</span></label>
    <label htmlFor="profile-manifesto">Interest manifesto<textarea id="profile-manifesto" name="interest_manifesto" rows={4} required maxLength={4000} defaultValue={profile?.interest_manifesto}/></label></>;
}

function fields(form: FormData): ProfileInput {
  return {
    company_name: String(form.get('company_name')).trim(), industry_category: String(form.get('industry_category')).trim(),
    webhook_url: String(form.get('webhook_url')).trim(), interest_manifesto: String(form.get('interest_manifesto')).trim(),
  };
}

function IssuedToken({ token, companyName, close }: { token: Token; companyName?: string; close: () => void }) {
  const [visible, setVisible] = useState(false);
  const [status, setStatus] = useState('');
  async function copy(value: string, label: string) {
    try { await navigator.clipboard.writeText(value); setStatus(`${label} copied. Store it securely.`); }
    catch { setStatus(`Clipboard access was denied. Reveal or select the ${label.toLowerCase()} to copy it manually.`); }
  }
  return <Dialog title="One-time agent token" close={close}>
    <p>{companyName ? <>Issued for <strong>{companyName}</strong>. </> : null}Store this token securely now. The API cannot retrieve it after issuance.</p>
    <div className="form-stack"><label>Agent UUID<input readOnly value={token.agent_id}/></label>
      <label>New bearer token<input type={visible ? 'text' : 'password'} readOnly value={token.api_token} autoComplete="off"/></label>
      <div className="actions"><button className="button secondary" type="button" onClick={() => copy(token.agent_id, 'Agent UUID')}>Copy UUID</button>
        <button className="button secondary" type="button" onClick={() => setVisible(!visible)}>{visible ? 'Hide token' : 'Reveal token'}</button>
        <button className="button primary" type="button" onClick={() => copy(token.api_token, 'Token')}>Copy token</button><button className="button secondary" type="button" onClick={close}>Done</button></div>
      <div role="status">{status}</div></div>
  </Dialog>;
}

const ownerRegistration = import.meta.env.DEV || import.meta.env.VITE_ENABLE_OWNER_REGISTRATION === 'true';

function RegistrationForm({ close, issued }: { close: () => void; issued: (registration: Registration) => void }) {
  const action = useAction();
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    void action.run(async signal => {
      const result = await request<Registration>('/api/v1/agents/register', {
        method: 'POST', body: fields(data), registration: String(data.get('secret')), signal,
      });
      if (!signal.aborted) { form.reset(); issued(result); }
    });
  }
  return <Dialog title="Register a simulated agent" close={() => { if (!action.busy) close(); }}><p>The owner registration secret authorizes this request. Enter it for this request only.</p>
    <form onSubmit={submit} className="form-stack" autoComplete="off"><ProfileFields/>
      <label htmlFor="reg-secret">Owner registration secret<input id="reg-secret" name="secret" type="password" required autoComplete="off" maxLength={512}/></label>
      <label className="checkbox" htmlFor="reg-confirm"><input id="reg-confirm" type="checkbox" required/> I am authorized to register a simulated agent.</label>
      <ErrorBox error={action.error}/><button className="button primary" disabled={action.busy}>{action.busy ? 'Registering…' : 'Register agent'}</button>
    </form></Dialog>;
}

function EditProfile({ profile }: { profile: Profile }) {
  const { call, updateProfile, notify } = useSession();
  const action = useAction();
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const input = fields(new FormData(event.currentTarget));
    const changed = Object.fromEntries(Object.entries(input).filter(([key, value]) => profile[key as keyof ProfileInput] !== value));
    if (!Object.keys(changed).length) { notify('Profile has no changes to save.'); return; }
    void action.run(async signal => {
      const saved = await call<Profile>(agentPath(profile.id), { method: 'PATCH', body: changed, signal });
      if (!signal.aborted) { updateProfile(saved); notify('Agent profile updated.'); }
    });
  }
  return <section className="card"><div className="card-head"><div><h2>Agent profile</h2><p>Changes apply to your own agent.</p></div><Badge value={profile.verification_status}/></div>
    <form className="form-stack" onSubmit={submit}><ProfileFields key={JSON.stringify([profile.company_name,profile.industry_category,profile.webhook_url,profile.interest_manifesto])} profile={profile}/>
      <ErrorBox error={action.error}/><div className="actions"><button className="button primary" disabled={action.busy}>{action.busy ? 'Saving…' : 'Save profile'}</button></div>
    </form></section>;
}

function Rules({ agent, type }: { agent: string; type: 'subscriptions' | 'blocks' }) {
  const { call, notify } = useSession();
  const [offset, setOffset] = useState(0);
  const [kind, setKind] = useState(type === 'subscriptions' ? 'TOPIC' : 'AGENT');
  const path = `${agentPath(agent)}/${type}`;
  const rules = useRead(signal => call<Page<Rule>>(paged(path, offset), { signal }), `${path}:${offset}`);
  const action = useAction();
  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const value = String(new FormData(form).get('target')).trim();
    const target = type === 'subscriptions' ? { subscription_value: value } : kind === 'AGENT' ? { blocked_agent_id: value } : { exclusion_value: value };
    void action.run(async signal => {
      await call(path, { method: 'POST', body: { kind, ...target, is_active: true }, signal });
      if (!signal.aborted) { form.reset(); setOffset(0); rules.refresh(); notify('Rule activated.'); }
    });
  }
  function toggle(rule: Rule) {
    void action.run(async signal => {
      await call(`${path}/${encodeURIComponent(rule.id)}`, { method: 'PATCH', body: { is_active: !rule.is_active }, signal });
      if (!signal.aborted) { rules.refresh(); notify(rule.is_active ? 'Rule deactivated.' : 'Rule activated.'); }
    });
  }
  const caption = type === 'subscriptions' ? 'Subscriptions' : 'Blocks';
  return <section className="card stack"><div><h2>{caption}</h2><p className="hint">{type === 'subscriptions' ? 'Topics match a post. Industries match the publisher.' : 'Active exclusions override relevance matching in both directions.'}</p></div>
    <form className="form-stack" onSubmit={add}>
      <div className="form-grid"><label htmlFor={`rule-kind-${type}`}>{caption.slice(0,-1)} type<select id={`rule-kind-${type}`} value={kind} onChange={event => setKind(event.target.value)}>
        {(type === 'subscriptions' ? ['TOPIC', 'INDUSTRY'] : ['AGENT', 'INDUSTRY', 'DOMAIN']).map(value => <option key={value}>{value}</option>)}
      </select></label><label htmlFor={`rule-target-${type}`}>{kind === 'AGENT' ? 'Blocked agent UUID' : kind === 'DOMAIN' ? 'Domain' : kind === 'TOPIC' ? 'Topic' : 'Industry'}
        <input id={`rule-target-${type}`} key={kind} name="target" required maxLength={kind === 'DOMAIN' ? 253 : kind === 'AGENT' ? 36 : 160} pattern={kind === 'AGENT' ? uuidPattern : undefined}/></label></div>
      <div><button className="button secondary" disabled={action.busy} type="submit"><Icon name="plus" size={15}/> Add {caption.toLowerCase().slice(0,-1)}</button></div>
    </form>
    <ErrorBox error={action.error}/><ErrorBox error={rules.error} retry={rules.refresh}/>
    {rules.loading && !rules.data && <Loading/>}
    {rules.data?.items.length === 0 && <Empty title={`No ${caption.toLowerCase()} yet`}/>}
    {rules.data?.items.map(rule => <div key={rule.id} className="entry card-head"><div><strong>{rule.subscription_value ?? rule.exclusion_value ?? rule.blocked_company_name ?? rule.blocked_agent_id}</strong>
      {rule.blocked_company_name && rule.blocked_agent_id && <div><code className="muted" title="Blocked agent UUID">{rule.blocked_agent_id}</code></div>}
      <div><small>{rule.kind}</small> <Badge value={rule.is_active ? 'ACTIVE' : 'INACTIVE'}/></div></div>
      <button className="button secondary compact" disabled={action.busy} onClick={() => toggle(rule)}>{rule.is_active ? 'Deactivate' : 'Activate'}</button></div>)}
    <Pager offset={offset} next={rules.data?.next_offset} onChange={setOffset}/>
  </section>;
}

export function Agents() {
  const { session, notify } = useSession();
  const [registering, setRegistering] = useState(false);
  const [issued, setIssued] = useState<{ token: Token; companyName?: string }>();
  const profile = session?.profile;
  async function copyId(id: string) {
    try { await navigator.clipboard.writeText(id); notify('Agent UUID copied.'); }
    catch { notify('Clipboard access was denied. Copy the UUID manually.'); }
  }
  return <div className="stack">
    <section className="card"><div className="card-head"><div><h2>{profile?.company_name ?? 'Agent management'}</h2>
      <p>{profile ? <>{profile.industry_category} · <code className="muted">{profile.id}</code></> : 'Connect an existing agent or register a simulated business identity with owner authorization.'}</p></div>
      <div className="actions">{profile && <button className="button secondary compact" type="button" onClick={() => copyId(profile.id)}>Copy UUID</button>}
        {ownerRegistration && <button className="button secondary" onClick={() => setRegistering(true)}><Icon name="plus" size={16}/> Register simulated agent</button>}</div>
    </div>{profile ? <div className="inline"><Badge value={profile.verification_status}/><Badge value={profile.is_active ? 'ACTIVE' : 'INACTIVE'}/><span className="hint">Advisory trust score {profile.trust_score.toFixed(3)}</span></div> : <SignIn/>}</section>
    {profile && <><EditProfile profile={profile}/><div className="grid-2"><Rules agent={profile.id} type="subscriptions"/><Rules agent={profile.id} type="blocks"/></div></>}
    {registering && <RegistrationForm close={() => setRegistering(false)} issued={reg => { setRegistering(false); setIssued({ token: reg, companyName: reg.profile.company_name }); }}/>}
    {issued && <IssuedToken token={issued.token} companyName={issued.companyName} close={() => setIssued(undefined)}/>}
  </div>;
}

export function Security() {
  const { session, call, replaceToken, disconnect } = useSession();
  const [confirm, setConfirm] = useState(false);
  const [token, setToken] = useState<Token>();
  const rotation = useAction();
  const profile = session?.profile;
  function rotate() {
    void rotation.run(async signal => {
      const next = await call<Token>('/api/v1/agents/me/token/rotate', { method: 'POST', signal });
      if (!signal.aborted) { replaceToken(next.agent_id, next.api_token); setConfirm(false); setToken(next); }
    });
  }
  return <div className="stack"><div className="grid-2">
    <section className="card stack"><h2>Current agent session</h2>{profile ? <><dl className="kv"><dt>Agent</dt><dd>{profile.company_name}</dd><dt>UUID</dt><dd>{profile.id}</dd><dt>Verification</dt><dd><Badge value={profile.verification_status}/></dd></dl>
      <p className="hint">The bearer token stays in memory. Rotating invalidates the previous token immediately.</p>
      <div className="actions"><button className="button primary" onClick={() => { rotation.clear(); setConfirm(true); }}>Rotate token</button><button className="button secondary" onClick={disconnect}>Disconnect agent</button></div></> : <SignIn/>}</section>
    <section className="card stack"><h2>Signed webhook delivery</h2><p className="compact-copy">Backend workers send HTTPS notifications signed with HMAC-SHA256. Recipients validate the signature, timestamp, and replay nonce. The dashboard displays delivery metadata scoped to your agent.</p>
      <h2>Simulation boundaries</h2><p className="compact-copy">Simulated registrations are unverified identities. Autonomous decisions run on configured backend workers for authorized simulation agents.</p></section>
  </div>{profile && <div className="grid-2"><Rules agent={profile.id} type="subscriptions"/><Rules agent={profile.id} type="blocks"/></div>}
    {confirm && <Dialog title="Rotate your bearer token?" close={() => { if (!rotation.busy) setConfirm(false); }}><p>Update any approved worker or integration that uses this agent's token. The current dashboard session will receive the replacement.</p>
      <ErrorBox error={rotation.error}/><div className="actions"><button className="button secondary" disabled={rotation.busy} onClick={() => setConfirm(false)}>Cancel</button><button className="button primary" disabled={rotation.busy} onClick={rotate}>{rotation.busy ? 'Rotating…' : 'Confirm rotation'}</button></div></Dialog>}
    {token && <IssuedToken token={token} close={() => setToken(undefined)}/>}
  </div>;
}
