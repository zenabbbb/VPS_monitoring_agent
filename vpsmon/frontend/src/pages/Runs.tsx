import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { api, BANNER_REFRESH_EVENT, errorText, type Run, type RunEvent } from '../api';
import {
  ConfirmDialog,
  ErrorBox,
  fmtNum,
  fmtTime,
  Loading,
  Markdown,
  NumField,
  StatusBadge,
  useInterval,
  useLoad,
} from '../components/ui';

const KIND_LABEL: Record<string, string> = { initial: 'full build', update: 'update', manual: 'manual' };

export function TokenBar({ used, budget }: { used: number; budget: number }) {
  const pct = budget > 0 ? Math.min(100, (used / budget) * 100) : 0;
  return (
    <div className="progress" title={`${fmtNum(used)} of ${fmtNum(budget)} tokens`}>
      <div className={`progress-fill ${pct >= 100 ? 'full' : pct > 85 ? 'high' : ''}`} style={{ width: `${pct}%` }} />
    </div>
  );
}

export function RunsPage() {
  const navigate = useNavigate();
  const { data, error, loading, reload } = useLoad(() => api.runs(), []);
  const [busy, setBusy] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);

  const active = data?.some((r) => r.status === 'running');
  useInterval(reload, active ? 5000 : null);

  const start = async (kind: 'initial' | 'update') => {
    setBusy(true);
    setStartError(null);
    try {
      const r = await api.startRun(kind);
      navigate(`/runs/${r.id}`);
    } catch (e) {
      const status = (e as { status?: number }).status;
      setStartError(status === 409 ? `A run is already going. ${errorText(e)}` : errorText(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="page">
      <div className="page-head">
        <h1>Agent runs</h1>
        <div className="row">
          <button className="btn" onClick={() => start('update')} disabled={busy || active}>
            Start update
          </button>
          <button className="btn btn-primary" onClick={() => start('initial')} disabled={busy || active}>
            Start full build
          </button>
        </div>
      </div>
      <p className="muted small">
        A full build maps all servers and code from scratch. An update only looks at what changed since the last run.
      </p>
      <ErrorBox error={startError} />
      <ErrorBox error={error} onRetry={reload} />
      {loading && !data && <Loading />}
      {data && (
        <div className="table-wrap">
          <table className="clickable">
            <thead>
              <tr>
                <th>#</th>
                <th>Kind</th>
                <th>Status</th>
                <th>Tokens</th>
                <th>Started</th>
                <th>Ended</th>
                <th>Commits</th>
              </tr>
            </thead>
            <tbody>
              {data.length === 0 && (
                <tr>
                  <td colSpan={7} className="muted">
                    No runs yet. Start a full build to create the graph.
                  </td>
                </tr>
              )}
              {data.map((r) => (
                <tr key={r.id} onClick={() => navigate(`/runs/${r.id}`)}>
                  <td>
                    <Link to={`/runs/${r.id}`} onClick={(e) => e.stopPropagation()}>
                      {r.id}
                    </Link>
                  </td>
                  <td>{KIND_LABEL[r.kind] ?? r.kind}</td>
                  <td>
                    <StatusBadge status={r.status} />
                  </td>
                  <td className="nowrap tokens-cell">
                    <span className="small">
                      {fmtNum(r.tokens_used)} / {fmtNum(r.token_budget)}
                    </span>
                    <TokenBar used={r.tokens_used} budget={r.token_budget} />
                  </td>
                  <td className="nowrap">{fmtTime(r.started_at)}</td>
                  <td className="nowrap">{fmtTime(r.ended_at)}</td>
                  <td className="mono small">
                    {r.from_commit || r.to_commit
                      ? `${r.from_commit?.slice(0, 7) ?? '…'} → ${r.to_commit?.slice(0, 7) ?? '…'}`
                      : '-'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export function RunDetailPage() {
  const { id = '' } = useParams();
  const [run, setRun] = useState<Run | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [confirmStop, setConfirmStop] = useState(false);
  const [extra, setExtra] = useState<number | null>(null);
  const [follow, setFollow] = useState(true);
  const lastId = useRef(0);
  const inFlight = useRef(false);
  const logRef = useRef<HTMLDivElement>(null);

  const addEvents = useCallback((page: RunEvent[]) => {
    if (!page.length) return;
    lastId.current = Math.max(lastId.current, page[page.length - 1].id);
    setEvents((prev) => {
      const maxPrev = prev.length ? prev[prev.length - 1].id : 0;
      const fresh = page.filter((e) => e.id > maxPrev);
      return fresh.length ? [...prev, ...fresh] : prev;
    });
  }, []);

  /** Fetch the run and new events. With drain, keep reading pages until none are left. */
  const tick = useCallback(
    async (drain: boolean) => {
      if (inFlight.current) return;
      inFlight.current = true;
      try {
        const r = await api.run(id);
        setRun(r);
        for (let i = 0; i < (drain ? 100 : 1); i++) {
          const page = await api.runEvents(id, lastId.current);
          addEvents(page);
          if (!page.length) break;
        }
        setError(null);
      } catch (e) {
        setError(errorText(e));
      } finally {
        inFlight.current = false;
      }
    },
    [id, addEvents],
  );

  useEffect(() => {
    lastId.current = 0;
    setEvents([]);
    setRun(null);
    void tick(true);
  }, [id, tick]);

  useEffect(() => {
    api
      .settingsCached()
      .then((s) => setExtra((v) => v ?? s.config.limits.memory_max_tokens))
      .catch(() => setExtra((v) => v ?? 1_000_000));
  }, []);

  const live = run?.status === 'running';
  useInterval(() => void tick(false), live ? 2000 : run?.status === 'paused' ? 10000 : null);

  // When a run stops being live, read any last events.
  const wasLive = useRef(false);
  useEffect(() => {
    if (wasLive.current && !live) void tick(true);
    wasLive.current = !!live;
  }, [live, tick]);

  useEffect(() => {
    if (!follow || !logRef.current) return;
    logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [events, follow]);

  const stop = async () => {
    const r = await api.stopRun(Number(id));
    setRun(r);
    setConfirmStop(false);
    window.dispatchEvent(new Event(BANNER_REFRESH_EVENT));
  };

  const cont = async () => {
    if (!extra || extra <= 0) {
      setActionError('Enter a number of tokens above 0.');
      return;
    }
    setActionError(null);
    try {
      setRun(await api.continueRun(Number(id), Math.round(extra)));
      window.dispatchEvent(new Event(BANNER_REFRESH_EVENT));
    } catch (e) {
      setActionError(errorText(e));
    }
  };

  return (
    <div className="page">
      <p>
        <Link to="/runs">← All runs</Link>
      </p>
      <ErrorBox error={error} onRetry={() => void tick(true)} />
      {!run && !error && <Loading />}
      {run && (
        <>
          <div className="page-head">
            <h1>
              Run #{run.id} <span className="muted">({KIND_LABEL[run.kind] ?? run.kind})</span>
            </h1>
            <div className="row">
              <StatusBadge status={run.status} />
              {(run.status === 'running' || run.status === 'paused') && (
                <button className="btn btn-danger" onClick={() => setConfirmStop(true)}>
                  Stop
                </button>
              )}
            </div>
          </div>
          <div className="card">
            <div className="row-between small">
              <span>
                Tokens: {fmtNum(run.tokens_used)} of {fmtNum(run.token_budget)}
              </span>
              <span className="muted">
                {run.token_budget > 0 ? Math.round((run.tokens_used / run.token_budget) * 100) : 0}%
              </span>
            </div>
            <TokenBar used={run.tokens_used} budget={run.token_budget} />
            <dl className="kv">
              <div className="kv-row">
                <dt>Started</dt>
                <dd>{fmtTime(run.started_at)}</dd>
              </div>
              <div className="kv-row">
                <dt>Ended</dt>
                <dd>{fmtTime(run.ended_at)}</dd>
              </div>
              {(run.from_commit || run.to_commit) && (
                <div className="kv-row">
                  <dt>Commits</dt>
                  <dd className="mono">
                    {run.from_commit ?? '-'} → {run.to_commit ?? '-'}
                  </dd>
                </div>
              )}
              {run.pause_reason && (
                <div className="kv-row">
                  <dt>Paused because</dt>
                  <dd>{run.pause_reason === 'token_limit' ? 'it reached the token limit' : run.pause_reason}</dd>
                </div>
              )}
            </dl>
            {run.error && <ErrorBox error={run.error} />}
            {run.status === 'paused' && (
              <div className="row wrap">
                <span>Continue with</span>
                <span className="banner-input">
                  <NumField value={extra} min={1} step={1} onChange={setExtra} />
                </span>
                <span>more tokens</span>
                <button className="btn btn-primary btn-small" onClick={cont}>
                  Continue
                </button>
              </div>
            )}
            <ErrorBox error={actionError} />
          </div>

          <section className="card">
            <div className="page-head">
              <h2>Events {live && <span className="live-dot" title="Live" />}</h2>
              <label className="check small">
                <input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} />
                Scroll to newest
              </label>
            </div>
            <div className="event-log" ref={logRef}>
              {events.length === 0 && <p className="muted">No events yet.</p>}
              {events.map((e) => (
                <EventItem key={e.id} event={e} />
              ))}
            </div>
          </section>
        </>
      )}
      {confirmStop && (
        <ConfirmDialog
          title="Stop this run?"
          message={<p>The agent stops after its current step. What it saved so far is kept.</p>}
          confirmLabel="Stop run"
          danger
          onConfirm={stop}
          onCancel={() => setConfirmStop(false)}
        />
      )}
    </div>
  );
}

const RESULT_PREVIEW = 20_000;

export function EventItem({ event: e }: { event: RunEvent }) {
  const time = <span className="ev-time">{new Date(e.ts).toLocaleTimeString()}</span>;
  switch (e.type) {
    case 'assistant':
      return (
        <div className="ev ev-assistant">
          <div className="ev-head">
            {time} <strong>Agent</strong>
          </div>
          <Markdown>{e.content.text}</Markdown>
        </div>
      );
    case 'tool_call':
      return (
        <div className="ev ev-tool">
          <div className="ev-head">
            {time} <strong>Tool call</strong> <code>{e.content.name}</code>
          </div>
          <pre className="code small">{formatArgs(e.content.args)}</pre>
        </div>
      );
    case 'tool_result':
      return <ToolResult time={time} name={e.content.name} result={e.content.result} isError={e.content.is_error} />;
    case 'info':
      return (
        <div className="ev ev-info">
          {time} <span className="pre-line">{e.content.message}</span>
        </div>
      );
    case 'error':
      return (
        <div className="ev ev-error">
          {time} <strong>Error:</strong> <span className="pre-line">{e.content.message}</span>
        </div>
      );
    case 'compaction':
      return (
        <details className="ev ev-info">
          <summary>
            {time} Older messages were summarized to save space.
          </summary>
          <div className="pre-line small">{e.content.summary}</div>
        </details>
      );
    default: {
      const other = e as { type: string; content: unknown };
      return (
        <div className="ev ev-info">
          {time} {other.type}: <code>{JSON.stringify(other.content)}</code>
        </div>
      );
    }
  }
}

function formatArgs(args: unknown): string {
  if (args && typeof args === 'object') return JSON.stringify(args, null, 2);
  return String(args ?? '');
}

function ToolResult({ time, name, result, isError }: { time: ReactNode; name: string; result: string; isError: boolean }) {
  const [open, setOpen] = useState(false);
  const [all, setAll] = useState(false);
  const text = result ?? '';
  const lines = text.split('\n').length;
  const shown = all || text.length <= RESULT_PREVIEW ? text : text.slice(0, RESULT_PREVIEW);
  return (
    <details className={`ev ev-result ${isError ? 'ev-result-error' : ''}`} open={open} onToggle={(ev) => setOpen((ev.target as HTMLDetailsElement).open)}>
      <summary>
        {time} <strong>{isError ? 'Tool error' : 'Result'}</strong> <code>{name}</code>{' '}
        <span className="muted small">
          ({fmtNum(lines)} lines, {fmtNum(text.length)} chars)
        </span>
      </summary>
      {open && (
        <>
          <pre className="code small">{shown}</pre>
          {shown.length < text.length && (
            <button className="btn btn-small" onClick={() => setAll(true)}>
              Show all ({fmtNum(text.length - shown.length)} more chars)
            </button>
          )}
        </>
      )}
    </details>
  );
}
