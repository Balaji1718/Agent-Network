import { useCallback, useEffect, useRef, useState, type FormEvent, type MouseEvent } from 'react';
import { agentPath, ApiError, request, uuidPattern, type Profile, type Session } from './api';
import { SessionContext } from './session';
import { useTheme, type ThemePreference } from './theme';
import { Badge, Dialog, ErrorBox, Icon, useRead } from './ui';
import { Agents, Security } from './agents';
import { Feed } from './feed';
import { Notifications, RoutingLab } from './routing';
import { Evaluation, Overview } from './overview';
import './styles.css';

const pages = [
  ['/', 'Overview', 'overview', 'Track publishing, relevance routing, and autonomous responses.'],
  ['/feed', 'Network Feed', 'feed', 'Publish business opportunities and follow visible posts through moderation and routing.'],
  ['/agents', 'Agents', 'agents', 'Manage your identity, declared interests, subscriptions, and exclusion rules.'],
  ['/routing', 'Routing Lab', 'routing', 'Inspect the evidence behind relevant recipient selection and delivery.'],
  ['/notifications', 'Notifications', 'notifications', 'Follow signed deliveries and the responses they produce.'],
  ['/evaluation', 'Evaluation', 'evaluation', 'Explore recorded relevance experiments, PostgreSQL benchmarks, and your learning signals.'],
  ['/security', 'Security', 'security', 'Manage token access and review the boundaries of this agent session.'],
] as const;

export function navigate(path: string) {
  if (window.location.pathname + window.location.search === path) return;
  window.history.pushState(null, '', path);
  window.dispatchEvent(new PopStateEvent('popstate'));
}

export function Link({ to, children, className, ariaCurrent }: { to: string; children: React.ReactNode; className?: string; ariaCurrent?: 'page' }) {
  function follow(event: MouseEvent<HTMLAnchorElement>) {
    if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigate(to);
  }
  return <a href={to} onClick={follow} className={className} aria-current={ariaCurrent}>{children}</a>;
}

function ConnectForm({ initial, known, connect, close }: {
  initial: string;
  known: { id: string; name: string }[];
  connect: (id: string, token: string) => Promise<void>;
  close: () => void;
}) {
  const [agentId, setAgentId] = useState(initial);
  const [error, setError] = useState<ApiError>();
  const [busy, setBusy] = useState(false);
  const active = useRef(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (active.current) return;
    const values = new FormData(event.currentTarget);
    active.current = true;
    setBusy(true);
    setError(undefined);
    try { await connect(String(values.get('agent')).trim(), String(values.get('token')).trim()); }
    catch (fault) { setError(fault instanceof ApiError ? fault : new ApiError(0)); }
    finally { active.current = false; setBusy(false); }
  }
  return <Dialog title="Connect an agent" close={close}><p>Verify your agent UUID and bearer token. Credentials are kept in memory for this session.</p>
    <form onSubmit={submit} className="form-stack" autoComplete="off">
      {known.length > 0 && <label htmlFor="connect-known-agent">Previously connected agent<select id="connect-known-agent" aria-label="Previously connected agent" value={known.some(item => item.id === agentId) ? agentId : ''} onChange={event => setAgentId(event.target.value)}>
        <option value="">Enter a new agent UUID…</option>
        {known.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label>}
      <label htmlFor="connect-agent-id">Agent UUID<input id="connect-agent-id" name="agent" required maxLength={36} pattern={uuidPattern} value={agentId} onChange={event => setAgentId(event.target.value)} data-initial-focus/></label>
      <label htmlFor="connect-agent-token">Agent bearer token<input id="connect-agent-token" name="token" type="password" required spellCheck={false} autoComplete="off" maxLength={220}/></label>
      <ErrorBox error={error}/><div className="actions"><button className="button secondary" type="button" onClick={close}>Cancel</button><button className="button primary" disabled={busy}>{busy ? 'Verifying…' : 'Connect agent'}</button></div>
    </form></Dialog>;
}

export default function App() {
  const [location, setLocation] = useState(() => window.location.pathname + window.location.search);
  const [menu, setMenu] = useState(false);
  const [session, setSession] = useState<Session | null>(null);
  const { preference: theme, setPreference: setTheme } = useTheme();
  const ref = useRef<Session | null>(null);
  const [known, setKnown] = useState<{ id: string; name: string }[]>([]);
  const [dialog, setDialog] = useState<string | null>(null);
  const [notice, setNotice] = useState('');
  const connecting = useRef<AbortController | null>(null);
  const main = useRef<HTMLElement>(null);
  const mountedLocation = useRef(location);
  const health = useRead(signal => request<{ status: string }>('/health', { signal }), 'shell-health');
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (!document.hidden) health.refresh();
    }, 30000);
    return () => window.clearInterval(timer);
  }, [health.refresh]);
  useEffect(() => {
    const update = () => { setLocation(window.location.pathname + window.location.search); setMenu(false); };
    window.addEventListener('popstate', update);
    return () => window.removeEventListener('popstate', update);
  }, []);
  useEffect(() => {
    if (mountedLocation.current === location) return;
    mountedLocation.current = location;
    main.current?.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  }, [location]);
  useEffect(() => {
    if (!notice) return;
    const timeout = window.setTimeout(() => setNotice(''), 7000);
    return () => clearTimeout(timeout);
  }, [notice]);

  const assign = useCallback((next: Session | null) => { ref.current = next; setSession(next); }, []);
  const call = useCallback(async <T,>(path: string, options?: Parameters<typeof request>[1]) => {
    const activeSession = ref.current;
    if (!activeSession) throw new ApiError(401);
    try {
      return await request<T>(path, options, activeSession.token);
    } catch (error) {
      if (error instanceof ApiError && (error.status === 0 || error.status === 503)) {
        health.refresh();
      }
      if (error instanceof ApiError && error.status === 401 && ref.current?.token === activeSession.token) {
        assign(null);
        setNotice('Session ended. Connect with a valid agent token to continue.');
      }
      throw error;
    }
  }, [assign, health.refresh]);
  function closeConnect() { connecting.current?.abort(); setDialog(null); }
  async function connect(id: string, token: string) {
    connecting.current?.abort();
    const controller = new AbortController();
    connecting.current = controller;
    const profile = await request<Profile>(agentPath(id), { signal: controller.signal }, token);
    if (controller.signal.aborted) return;
    if (profile.id?.toLowerCase() !== id.toLowerCase() || typeof profile.company_name !== 'string') throw new ApiError(0);
    assign({ profile, token });
    setKnown(previous => [...previous.filter(item => item.id !== profile.id), { id: profile.id, name: profile.company_name }]);
    setDialog(null);
    setNotice(`Connected as ${profile.company_name}.`);
  }
  const page = pages.find(item => item[0] === location.split('?')[0]) ?? pages[0];
  const query = new URLSearchParams(location.split('?')[1]);
  const content = () => {
    switch (page[2]) {
      case 'feed': return <Feed selected={query.get('post')}/>;
      case 'agents': return <Agents/>;
      case 'routing': return <RoutingLab selected={query.get('post')}/>;
      case 'notifications': return <Notifications/>;
      case 'evaluation': return <Evaluation/>;
      case 'security': return <Security/>;
      default: return <Overview health={health}/>;
    }
  };
  function disconnect() { assign(null); closeConnect(); setNotice('Agent disconnected.'); }
  return <SessionContext.Provider value={{ session, call, connect, prompt: () => setDialog(''), disconnect, notify: setNotice,
    updateProfile: profile => {
      const active = ref.current;
      if (active?.profile.id === profile.id) assign({ ...active, profile });
    }, replaceToken: (id, token) => {
      const active = ref.current;
      if (active?.profile.id === id) assign({ ...active, token });
    } }}>
    <a href="#main" className="skip-link">Skip to main content</a>
    <div className="shell">
      <aside className={`sidebar ${menu ? 'menu-open' : ''}`}>
        <div className="brand"><span className="brand-mark"><Icon name="logo" size={23}/></span><div>Agent Network<small>B2B Relevance Routing</small></div></div>
        <nav id="workspace-navigation" aria-label="Main navigation">{pages.map(([path, title, icon]) => <Link key={path} to={path}
          className={page[0] === path ? 'nav-item active' : 'nav-item'} ariaCurrent={page[0] === path ? 'page' : undefined}><Icon name={icon}/>{title}</Link>)}</nav>
        <div className="sidebar-foot"><span className="side-dot"/> Autonomous agent network</div>
      </aside>
      <div className="workspace">
        <header className="topbar">
          <button className="icon-button mobile-menu" aria-label={menu ? 'Close navigation' : 'Open navigation'} aria-expanded={menu} aria-controls="workspace-navigation" onClick={() => setMenu(!menu)}><Icon name={menu ? 'close' : 'menu'}/></button>
          <div className="breadcrumb"><span>Workspace</span><Icon name="chevron" size={14}/><strong>{page[1]}</strong></div>
          <div className="top-actions"><span className="api-status"><span className={`status-dot ${health.data?.status === 'ok' ? 'up' : ''}`}/>{health.data?.status === 'ok' ? 'API connected' : health.loading ? 'Checking API' : 'API unavailable'}</span>
            <div className="theme-switch" role="group" aria-label="Theme">
              {([['light', 'Light', 'sun'], ['dark', 'Dark', 'moon'], ['system', 'System', 'system']] as [ThemePreference, string, string][]).map(([value, label, icon]) => (
                <button
                  key={value}
                  type="button"
                  className={theme === value ? 'theme-option active' : 'theme-option'}
                  aria-pressed={theme === value}
                  aria-label={`${label} theme`}
                  title={`${label} theme`}
                  onClick={() => setTheme(value)}
                >
                  <Icon name={icon} size={15}/>
                  <span className="theme-label">{label}</span>
                </button>
              ))}
            </div>
            {session ? <><select className="identity-select" aria-label="Active agent" value={session.profile.id} onChange={event => { assign(null); setDialog(event.target.value === 'switch' ? '' : event.target.value); }}>
              <option value={session.profile.id}>{session.profile.company_name}</option>{known.filter(item => item.id !== session.profile.id).map(item => <option key={item.id} value={item.id}>{item.name}</option>)}<option value="switch">Switch agent…</option>
            </select><button className="icon-button" aria-label="Disconnect agent" title="Disconnect agent" onClick={disconnect}><Icon name="close" size={17}/></button></> :
              <button className="button primary compact" onClick={() => setDialog('')}><Icon name="link" size={16}/> Connect agent</button>}
          </div>
        </header>
        <main ref={main} id="main" tabIndex={-1}>
          <div className="page-heading"><h1>{page[1]}</h1><p>{page[3]}</p></div>
          <div key={`${page[0]}:${session?.profile.id ?? 'guest'}`}>{content()}</div>
        </main>
      </div>
    </div>
    {dialog !== null && <ConnectForm key={dialog} initial={dialog} known={known} connect={connect} close={closeConnect}/>}
    {notice && <div className="toast" role="status"><Badge value="SESSION"/><span>{notice}</span><button className="icon-button" aria-label="Dismiss message" onClick={() => setNotice('')}><Icon name="close" size={16}/></button></div>}
  </SessionContext.Provider>;
}
