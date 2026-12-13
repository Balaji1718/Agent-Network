import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { ApiError } from './api';

export function useRead<T>(load: (signal: AbortSignal) => Promise<T>, key: string, enabled = true) {
  const latest = useRef(load);
  latest.current = load;
  const [revision, setRevision] = useState(0);
  const [state, setState] = useState<{ key: string; data?: T; error?: ApiError }>({ key: '' });
  const [loading, setLoading] = useState(enabled);
  const refresh = useCallback(() => setRevision(value => value + 1), []);
  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    setLoading(true);
    // Let a synchronously cleaned-up effect cancel before starting a network request.
    queueMicrotask(() => {
      if (controller.signal.aborted) return;
      latest.current(controller.signal).then(data => {
        if (!controller.signal.aborted) setState({ key, data });
      }).catch(error => {
        if (!controller.signal.aborted) setState(previous => ({ key, data: previous.key === key ? previous.data : undefined,
          error: error instanceof ApiError ? error : new ApiError(0) }));
      }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    });
    return () => controller.abort();
  }, [key, revision, enabled]);
  return { data: state.key === key && enabled ? state.data : undefined, error: state.key === key && enabled ? state.error : undefined,
    loading: enabled && (loading || state.key !== key), refresh };
}

export function useAction() {
  const controller = useRef<AbortController | null>(null);
  const blockedUntil = useRef(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError>();
  useEffect(() => () => { controller.current?.abort(); }, []);
  async function run(operation: (signal: AbortSignal) => Promise<void>) {
    if (controller.current || Date.now() < blockedUntil.current) return;
    const active = new AbortController();
    controller.current = active;
    setBusy(true);
    setError(undefined);
    try { await operation(active.signal); }
    catch (fault) {
      if (!active.signal.aborted) {
        const failure = fault instanceof ApiError ? fault : new ApiError(0);
        blockedUntil.current = Date.now() + failure.retryAfter * 1000;
        setError(failure);
      }
    } finally {
      if (controller.current === active) controller.current = null;
      if (!active.signal.aborted) setBusy(false);
    }
  }
  return { run, busy, error, clear: () => setError(undefined) };
}

export function Icon({ name, size = 19 }: { name: string; size?: number }) {
  const paths: Record<string, string> = {
    logo: 'M4 6l8-4 8 4v11l-8 5-8-5zM4 6l8 5 8-5M12 11v11', overview: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
    feed: 'M5 3h14v18H5zM8 8h8M8 12h8M8 16h5', agents: 'M16 21v-2a4 4 0 00-4-4H8a4 4 0 00-4 4v2M10 11a4 4 0 100-8 4 4 0 000 8zM20 21v-2a4 4 0 00-3-4M17 3a4 4 0 010 8',
    routing: 'M4 4v16M4 12h7l3-6h6M11 12l3 6h6M17 3l3 3-3 3M17 15l3 3-3 3', notifications: 'M18 8a6 6 0 00-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9M10 21h4',
    evaluation: 'M3 3v18h18M7 16l4-5 4 2 5-7', security: 'M12 22s7-4 7-10V5l-7-3-7 3v7c0 6 7 10 7 10zM9 12l2 2 4-4',
    arrow: 'M4 12h16m-6-6 6 6-6 6', chevron: 'M9 18l6-6-6-6', plus: 'M12 5v14M5 12h14', menu: 'M4 6h16M4 12h16M4 18h16', close: 'M6 6l12 12M6 18 18 6',
    refresh: 'M20 7v5h-5M4 17v-5h5M6 7a7 7 0 0111-2l3 3M4 16l3 3a7 7 0 0011-2', link: 'M10 13l4-4M8 16l-1 1a4 4 0 01-6-6l4-4a4 4 0 016 0m2 1 1-1a4 4 0 016 6l-4 4a4 4 0 01-6 0',
    sun: 'M12 4V2M12 22v-2M4.93 4.93 3.51 3.51M20.49 20.49l-1.42-1.42M4 12H2M22 12h-2M4.93 19.07l-1.42 1.42M20.49 3.51l-1.42 1.42M12 7a5 5 0 100 10 5 5 0 000-10z',
    moon: 'M21 12.79A9 9 0 1111.21 3 7 7 0 0021 12.79z',
    system: 'M3 5a2 2 0 012-2h14a2 2 0 012 2v10a2 2 0 01-2 2H5a2 2 0 01-2-2V5zM8 21h8M12 17v4',
  };
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d={paths[name] ?? paths.link}/></svg>;
}

export function Badge({ value }: { value: string }) {
  const tone = /^(OK|READY|RUNNING|CONNECTED|APPROVED|DELIVERED|NOTIFIED|ENGAGED|VERIFIED|ACTIVE|PROCESSED|COMPLETED)$/.test(value) ? 'good' :
    /FAILED|REJECTED|UNAVAILABLE|OFFLINE|EXPIRED|STALE|EXHAUSTED|STOPPED/.test(value) ? 'bad' :
    /PENDING|PROCESSING|RETRY|CLAIMED|UNVERIFIED|WAITING|ACCEPTED|DEGRADED|STARTING|RESTARTING|NOT_CONFIGURED/.test(value) ? 'wait' : 'neutral';
  return <span className={`badge ${tone}`}>{value.toLowerCase().replaceAll('_', ' ')}</span>;
}

export function Metric({ label, value, note, icon }: { label: string; value: ReactNode; note?: string; icon?: string }) {
  return <div className="metric"><div className="metric-label">{label}{icon && <span className="metric-icon"><Icon name={icon} size={17}/></span>}</div>
    <strong>{value ?? '—'}</strong>{note && <small>{note}</small>}</div>;
}

export function Empty({ title, text, icon = 'feed', children }: { title: string; text?: string; icon?: string; children?: ReactNode }) {
  return <div className="empty"><span className="empty-icon"><Icon name={icon} size={23}/></span><h3>{title}</h3>{text && <p>{text}</p>}{children}</div>;
}

export function Loading({ children = 'Loading…' }: { children?: ReactNode }) {
  return <div className="loading" role="status"><span className="skeleton" aria-hidden="true"/>{children}</div>;
}

export function ErrorBox({ error, retry }: { error?: ApiError; retry?: () => void }) {
  const [remain, setRemain] = useState(error?.retryAfter ?? 0);
  useEffect(() => {
    const deadline = Date.now() + (error?.retryAfter ?? 0) * 1000;
    setRemain(error?.retryAfter ?? 0);
    if (!error?.retryAfter) return;
    const interval = window.setInterval(() => {
      const next = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
      setRemain(next);
      if (next === 0) clearInterval(interval);
    }, 250);
    return () => clearInterval(interval);
  }, [error]);
  if (!error) return null;
  return <div className="error-box"><div role="alert">{error.message}{error.retryAfter > 0 && (remain > 0 ? ` Retry in ${remain}s.` : ' You can retry now.')}</div>
    {retry && <button type="button" className="button secondary compact" disabled={remain > 0} onClick={retry}>Retry</button>}</div>;
}

export function Pager({ offset, next, onChange, limit = 15 }: { offset: number; next?: number | null; onChange: (offset: number) => void; limit?: number }) {
  if (!offset && next == null) return null;
  return <nav className="pager" aria-label="Pagination"><button className="button secondary compact" disabled={!offset} onClick={() => onChange(Math.max(offset - limit, 0))}>Previous</button>
    <span>Page {Math.floor(offset / limit) + 1}</span><button className="button secondary compact" disabled={next == null} onClick={() => next != null && onChange(next)}>Next</button></nav>;
}

export function Dialog({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    dialog?.showModal();
    dialog?.querySelector<HTMLElement>('[data-initial-focus]')?.focus();
    return () => { if (dialog?.open) dialog.close(); };
  }, []);
  return <dialog ref={ref} aria-label={title} onCancel={event => { event.preventDefault(); close(); }}>
    <div className="dialog-head"><h2>{title}</h2><button className="icon-button" type="button" aria-label="Close dialog" onClick={close}><Icon name="close"/></button></div>{children}
  </dialog>;
}
