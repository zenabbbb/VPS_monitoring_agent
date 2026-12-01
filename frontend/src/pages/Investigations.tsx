import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import {
  api,
  errorText,
  type InvestigationDetail,
  type InvestigationStatus,
  type RunEvent,
  type Verdict,
} from '../api';
import {
  Badge,
  ConfirmDialog,
  ErrorBox,
  Field,
  fmtNum,
  fmtTime,
  Loading,
  Markdown,
  Modal,
  NumField,
  StatusBadge,
  useInterval,
  useLoad,
  type Tone,
} from '../components/ui';
import { EventItem, TokenBar } from './Runs';
import { Section } from './Suggestions';

const STATUSES: InvestigationStatus[] = ['queued', 'running', 'done', 'failed', 'stopped'];
const TRIGGERS = ['manual', 'alertmanager'];
const TRIGGER_LABEL: Record<string, string> = { manual: 'a person', alertmanager: 'Alertmanager' };

export const VERDICT_LABEL: Record<Verdict, string> = {
  root_cause: 'Root cause found',
  likely_cause: 'Likely cause',
  insufficient_evidence: 'Not enough evidence',
  infrastructure: 'Looks like infrastructure (hand off)',
};
const VERDICT_TONE: Record<Verdict, Tone> = {
  root_cause: 'ok',
  likely_cause: 'info',
  insufficient_evidence: 'muted',
  infrastructure: 'warn',
};

export function VerdictBadge({ verdict }: { verdict: Verdict | null }) {
  if (!verdict) return <span className="muted">-</span>;
  return <Badge tone={VERDICT_TONE[verdict] ?? 'muted'}>{VERDICT_LABEL[verdict] ?? verdict}</Badge>;
}

const pct = (c: number | null) => (c === null || c === undefined ? '-' : `${Math.round(c * 100)}%`);
const isLive = (s: string | undefined) => s === 'queued' || s === 'running';

function duration(start: string | null, end: string | null): string {
  if (!start) return '-';
  const ms = (end ? new Date(end) : new Date()).getTime() - new Date(start).getTime();
  if (isNaN(ms) || ms < 0) return '-';
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min ${s % 60} s`;
  return `${Math.floor(m / 60)} h ${m % 60} min`;
}

// ---- list -------------------------------------------------------------------

export function InvestigationsPage() {
  const [params, setParams] = useSearchParams();
  const status = params.get('status') ?? '';
  const trigger = params.get('trigger') ?? '';
  const navigate = useNavigate();
  const { data, error, loading, reload } = useLoad(() => api.investigations(status, trigger), [status, trigger]);
  const [showNew, setShowNew] = useState(false);

  const active = data?.some((i) => isLive(i.status));
  useInterval(reload, active ? 5000 : null);

  const setFilter = (key: string, value: string) => {
    const p = new URLSearchParams(params);
    if (value) p.set(key, value);
    else p.delete(key);
    setParams(p, { replace: true });
  };

  return (
    <div className="page">
      <div className="page-head">
        <h1>Investigations</h1>
        <button className="btn btn-primary" onClick={() => setShowNew(true)}>
          New investigation
        </button>
      </div>
      <p className="muted small">
        The monitoring agent looks into a problem on your servers and writes a report. It only reads, it never changes
        anything. Alerts from Alertmanager start one too.
      </p>
      <div className="filters">
        <label>
          Status
          <select value={status} onChange={(e) => setFilter('status', e.target.value)}>
            <option value="">All</option>
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </label>
        <label>
          Started by
          <select value={trigger} onChange={(e) => setFilter('trigger', e.target.value)}>
            <option value="">All</option>
            {TRIGGERS.map((s) => (
              <option key={s} value={s}>
                {TRIGGER_LABEL[s]}
              </option>
            ))}
          </select>
        </label>
        <button className="btn btn-small" onClick={reload} disabled={loading}>
          Refresh
        </button>
      </div>
      <ErrorBox error={error} onRetry={reload} />
      {loading && !data && <Loading />}
      {data && (
        <div className="table-wrap">
          <table className="clickable">
            <thead>
              <tr>
                <th>#</th>
                <th>Status</th>
                <th>Verdict</th>
                <th>Confidence</th>
                <th>Started by</th>
                <th>Title</th>
                <th>Services</th>
                <th>Created</th>
              </tr>
            </thead>
            <tbody>
              {data.length === 0 && (
                <tr>
                  <td colSpan={8} className="muted">
                    {status || trigger ? 'No investigations match.' : 'No investigations yet.'}
                  </td>
                </tr>
              )}
              {data.map((i) => (
                <tr key={i.id} onClick={() => navigate(`/investigations/${i.id}`)}>
                  <td>
                    <Link to={`/investigations/${i.id}`} onClick={(e) => e.stopPropagation()}>
                      {i.id}
                    </Link>
                  </td>
                  <td>
                    <StatusBadge status={i.status} />
                  </td>
                  <td>
                    <VerdictBadge verdict={i.verdict} />
                  </td>
                  <td>{pct(i.confidence)}</td>
                  <td className="nowrap">
                    {TRIGGER_LABEL[i.trigger] ?? i.trigger}
                    {i.alert_count > 0 && <span className="muted small"> ({i.alert_count})</span>}
                  </td>
                  <td className="summary-cell">
                    <Link to={`/investigations/${i.id}`} onClick={(e) => e.stopPropagation()}>
                      {i.title || i.question || `Investigation #${i.id}`}
                    </Link>
                    {i.feedback?.wrong && (
                      <>
                        {' '}
                        <Badge tone="bad">marked wrong</Badge>
                      </>
                    )}
                  </td>
                  <td>{i.services?.length ? i.services.join(', ') : '-'}</td>
                  <td className="nowrap">{fmtTime(i.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {showNew && <NewInvestigationDialog onClose={() => setShowNew(false)} onCreated={(id) => navigate(`/investigations/${id}`)} />}
    </div>
  );
}

function NewInvestigationDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (id: number) => void }) {
  const [question, setQuestion] = useState('');
  const [maxTokens, setMaxTokens] = useState<number | null>(null);
  const [touched, setTouched] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .settings()
      .then((s) => {
        if (!touched) setMaxTokens(s.config.limits.investigation_max_tokens);
      })
      .catch(() => undefined);
  }, []);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!question.trim()) return setError('Write what the agent should look into.');
    if (maxTokens !== null && (maxTokens <= 0 || !Number.isInteger(maxTokens)))
      return setError('Max tokens must be a whole number above 0.');
    setBusy(true);
    setError(null);
    try {
      const inv = await api.startInvestigation(question.trim(), maxTokens);
      onCreated(inv.id);
    } catch (err) {
      setError(errorText(err));
      setBusy(false);
    }
  };

  return (
    <Modal title="New investigation" onClose={() => !busy && onClose()}>
      <form onSubmit={submit}>
        <Field label="Question" htmlFor="inv-q" help="What is wrong, and since when, if you know.">
          <textarea
            id="inv-q"
            rows={5}
            required
            autoFocus
            value={question}
            placeholder="Why is /api/v1/items slow since 14:00?"
            onChange={(e) => setQuestion(e.target.value)}
          />
        </Field>
        <Field label="Max tokens" htmlFor="inv-max" help="The agent stops when it reaches this.">
          <NumField
            id="inv-max"
            value={maxTokens}
            min={1}
            step={1}
            onChange={(v) => {
              setTouched(true);
              setMaxTokens(v);
            }}
          />
        </Field>
        <ErrorBox error={error} />
        <div className="row-end">
          <button type="button" className="btn" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button className="btn btn-primary" disabled={busy || !question.trim()}>
            {busy ? 'Starting…' : 'Start'}
          </button>
        </div>
      </form>
    </Modal>
  );
}

// ---- detail (the report) -------------------------------------------------------

export function InvestigationDetailPage() {
  const { id = '' } = useParams();
  const navigate = useNavigate();
  const [inv, setInv] = useState<InvestigationDetail | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [confirmStop, setConfirmStop] = useState(false);
  const [retrying, setRetrying] = useState(false);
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

  /** Fetch the investigation and new events. With drain, keep reading pages until none are left. */
  const tick = useCallback(
    async (drain: boolean) => {
      if (inFlight.current) return;
      inFlight.current = true;
      try {
        setInv(await api.investigation(id));
        for (let i = 0; i < (drain ? 100 : 1); i++) {
          const page = await api.investigationEvents(id, lastId.current);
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
    setInv(null);
    setActionError(null);
    void tick(true);
  }, [id, tick]);

  const live = isLive(inv?.status);
  useInterval(() => void tick(false), live ? 2000 : null);

  // When it stops being live, read any last events and the final report.
  const wasLive = useRef(false);
  useEffect(() => {
    if (wasLive.current && !live) void tick(true);
    wasLive.current = live;
  }, [live, tick]);

  useEffect(() => {
    if (!follow || !logRef.current) return;
    logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [events, follow]);

  const stop = async () => {
    const r = await api.stopInvestigation(id);
    setInv((prev) => (prev ? { ...prev, ...r } : prev));
    setConfirmStop(false);
    void tick(true);
  };

  const retry = async () => {
    setRetrying(true);
    setActionError(null);
    try {
      const r = await api.retryInvestigation(id);
      navigate(`/investigations/${r.id}`);
    } catch (e) {
      setActionError(errorText(e));
    } finally {
      setRetrying(false);
    }
  };

  return (
    <div className="page">
      <p>
        <Link to="/investigations">← All investigations</Link>
      </p>
      <ErrorBox error={error} onRetry={() => void tick(true)} />
      {!inv && !error && <Loading />}
      {inv && (
        <>
          <div className="page-head">
            <h1>
              #{inv.id} {inv.title || `Investigation #${inv.id}`}
            </h1>
            <div className="row">
              <StatusBadge status={inv.status} />
              {live && (
                <button className="btn btn-danger" onClick={() => setConfirmStop(true)}>
                  Stop
                </button>
              )}
              {(inv.status === 'done' || inv.status === 'failed' || inv.status === 'stopped') && (
                <button className="btn" onClick={retry} disabled={retrying} title="Start a new investigation with the same question and alerts">
                  {retrying ? 'Starting…' : 'Retry'}
                </button>
              )}
            </div>
          </div>
          <ErrorBox error={actionError} />

          <div className="card">
            <div className="row wrap">
              <VerdictBadge verdict={inv.verdict} />
              {inv.confidence !== null && <span>Confidence: {pct(inv.confidence)}</span>}
              {live && <span className="muted">Working on it…</span>}
            </div>
            <dl className="kv">
              {inv.question && (
                <div className="kv-row">
                  <dt>Question</dt>
                  <dd className="pre-line">{inv.question}</dd>
                </div>
              )}
              <div className="kv-row">
                <dt>Services</dt>
                <dd>{inv.services?.length ? inv.services.join(', ') : '-'}</dd>
              </div>
              <div className="kv-row">
                <dt>Started by</dt>
                <dd>
                  {inv.trigger === 'alertmanager'
                    ? `Alertmanager (${inv.alert_count} alert${inv.alert_count === 1 ? '' : 's'})`
                    : 'a person'}
                </dd>
              </div>
              <div className="kv-row">
                <dt>Created</dt>
                <dd>{fmtTime(inv.created_at)}</dd>
              </div>
              <div className="kv-row">
                <dt>Ran</dt>
                <dd>
                  {inv.started_at ? (
                    <>
                      {fmtTime(inv.started_at)} → {inv.ended_at ? fmtTime(inv.ended_at) : 'now'}
                      <span className="muted"> ({duration(inv.started_at, inv.ended_at)})</span>
                    </>
                  ) : (
                    'not started yet'
                  )}
                </dd>
              </div>
            </dl>
            <div className="row-between small">
              <span>
                Tokens: {fmtNum(inv.tokens_used)} of {fmtNum(inv.token_budget)}
              </span>
              <span className="muted">
                {inv.token_budget > 0 ? Math.round((inv.tokens_used / inv.token_budget) * 100) : 0}%
              </span>
            </div>
            <TokenBar used={inv.tokens_used} budget={inv.token_budget} />
            {inv.error && <ErrorBox error={inv.error} />}
          </div>

          <Section title="Summary">
            <Markdown>{inv.summary}</Markdown>
          </Section>

          <Section title="Evidence">
            {!inv.evidence?.length ? (
              <p className="muted">No evidence yet.</p>
            ) : (
              <ul className="plain-list evidence-list">
                {inv.evidence.map((ev, n) => (
                  <li key={n} className="evidence">
                    <div className="row wrap">
                      <Badge tone="info">{ev.kind}</Badge>
                      {ev.checked !== undefined && (
                        <Badge tone={ev.checked ? 'ok' : 'warn'}>{ev.checked ? 'checked' : 'not checked'}</Badge>
                      )}
                      {ev.ref && <span className="muted small mono">{ev.ref}</span>}
                      <code className="small">{ev.source}</code>
                    </div>
                    {ev.detail && <pre className="code small">{ev.detail}</pre>}
                    {ev.quote && (
                      <p className="small">
                        Quote{ev.quote_found === false ? ' (not found in that output)' : ''}: <code>{ev.quote}</code>
                      </p>
                    )}
                    {ev.supports && <p className="evidence-supports">{ev.supports}</p>}
                    {ev.note && <p className="muted small">{ev.note}</p>}
                  </li>
                ))}
              </ul>
            )}
          </Section>

          {inv.checks && (
            <Section title="Checks">
              <p className="small">
                Playbooks used:{' '}
                {inv.checks.playbooks.length ? (
                  inv.checks.playbooks.map((p) => (
                    <code key={p} className="small">
                      {p}{' '}
                    </code>
                  ))
                ) : (
                  <span className="muted">none{inv.checks.no_playbook_reason ? `: ${inv.checks.no_playbook_reason}` : ''}</span>
                )}
              </p>
              {inv.checks.plan.length > 0 && (
                <ul className="plain-list evidence-list">
                  {inv.checks.plan.map((c, n) => (
                    <li key={n} className="evidence">
                      <div className="row wrap">
                        <Badge tone={c.status === 'ruled_out' ? 'muted' : 'info'}>
                          {c.status === 'ruled_out' ? 'ruled out' : 'done'}
                        </Badge>
                        <Badge tone={c.checked ? 'ok' : 'warn'}>{c.checked ? 'checked' : 'not checked'}</Badge>
                        {c.ref && <span className="muted small mono">{c.ref}</span>}
                        <span>{c.step}</span>
                      </div>
                      {c.source && <code className="small">{c.source}</code>}
                      {c.note && <p className="muted small">{c.note}</p>}
                    </li>
                  ))}
                </ul>
              )}
            </Section>
          )}

          <Section title="Recommendation">
            <Markdown>{inv.recommendation}</Markdown>
          </Section>

          {inv.alerts?.length > 0 && (
            <Section title="Alerts">
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Name</th>
                      <th>Status</th>
                      <th>Labels</th>
                      <th>Starts</th>
                      <th>Ends</th>
                    </tr>
                  </thead>
                  <tbody>
                    {inv.alerts.map((a) => (
                      <tr key={a.id}>
                        <td>
                          {a.name}
                          {a.annotations?.summary && <div className="muted small">{a.annotations.summary}</div>}
                        </td>
                        <td>
                          <StatusBadge status={a.status} />
                        </td>
                        <td className="small">
                          {Object.entries(a.labels ?? {}).map(([k, v]) => (
                            <code key={k} className="label-chip">
                              {k}={String(v)}
                            </code>
                          ))}
                        </td>
                        <td className="nowrap">{fmtTime(a.starts_at)}</td>
                        <td className="nowrap">{a.ends_at ? fmtTime(a.ends_at) : '-'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Section>
          )}

          {inv.status === 'done' && <FeedbackSection inv={inv} onSaved={setInv} />}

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
          title="Stop this investigation?"
          message={<p>The agent stops after its current step. You can retry it later.</p>}
          confirmLabel="Stop"
          danger
          onConfirm={stop}
          onCancel={() => setConfirmStop(false)}
        />
      )}
    </div>
  );
}

// ---- feedback -------------------------------------------------------------------

function FeedbackSection({ inv, onSaved }: { inv: InvestigationDetail; onSaved: (d: InvestigationDetail) => void }) {
  const [editing, setEditing] = useState(!inv.feedback);
  const [wrong, setWrong] = useState(inv.feedback?.wrong ?? true);
  const [comment, setComment] = useState(inv.feedback?.comment ?? '');
  const [ticked, setTicked] = useState<string[]>(savedEntries(inv));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setEditing(!inv.feedback);
    // Reset only when we move to another investigation.
  }, [inv.id]);

  const toggle = (entryId: string) =>
    setTicked((t) => (t.includes(entryId) ? t.filter((x) => x !== entryId) : [...t, entryId]));

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!wrong && !comment.trim() && !ticked.length) return setError('Write a comment or tick something first.');
    setBusy(true);
    setError(null);
    try {
      const d = await api.investigationFeedback(inv.id, { wrong, comment: comment.trim(), wrong_entries: ticked });
      onSaved(d);
      setEditing(false);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  const memory = inv.memory_used ?? [];

  if (!editing && inv.feedback) {
    const entries = savedEntries(inv);
    return (
      <Section
        title="Your feedback"
        actions={
          <button className="btn btn-small" onClick={() => setEditing(true)}>
            Change
          </button>
        }
      >
        <dl className="kv">
          <div className="kv-row">
            <dt>Report is wrong</dt>
            <dd>{inv.feedback.wrong ? <Badge tone="bad">yes</Badge> : 'no'}</dd>
          </div>
          <div className="kv-row">
            <dt>Comment</dt>
            <dd className="pre-line">{inv.feedback.comment || <span className="muted">none</span>}</dd>
          </div>
          {entries.length > 0 && (
            <div className="kv-row">
              <dt>Marked as wrong</dt>
              <dd>
                <ul className="plain-list">
                  {entries.map((id) => {
                    const m = memory.find((x) => x.id === id);
                    return (
                      <li key={id}>
                        {m ? m.label : ''} <code className="small">{id}</code>
                      </li>
                    );
                  })}
                </ul>
              </dd>
            </div>
          )}
          <div className="kv-row">
            <dt>Sent</dt>
            <dd>{fmtTime(inv.feedback.at)}</dd>
          </div>
        </dl>
      </Section>
    );
  }

  return (
    <section className="card">
      <form onSubmit={submit}>
        <h2>Is this report wrong?</h2>
        <p className="help">Tell us what is wrong. Ticked items get flagged in the graph or cheatsheet so they are checked again.</p>
        <label className="check">
          <input type="checkbox" checked={wrong} onChange={(e) => setWrong(e.target.checked)} />
          The report is wrong
        </label>
        <Field label="Comment" htmlFor="fb-comment">
          <textarea
            id="fb-comment"
            rows={4}
            value={comment}
            placeholder="What is really going on?"
            onChange={(e) => setComment(e.target.value)}
          />
        </Field>
        {memory.length > 0 && (
          <div className="field">
            <label>What the agent used from memory. Tick what is wrong:</label>
            <div className="memory-list">
              {memory.map((m) => (
                <label key={`${m.kind}:${m.id}`} className="check">
                  <input type="checkbox" checked={ticked.includes(m.id)} onChange={() => toggle(m.id)} />
                  <span>
                    {m.label} <Badge>{m.kind}</Badge> <code className="small">{m.id}</code>
                  </span>
                </label>
              ))}
            </div>
          </div>
        )}
        <ErrorBox error={error} />
        <div className="row-end">
          {inv.feedback && (
            <button type="button" className="btn" onClick={() => setEditing(false)} disabled={busy}>
              Cancel
            </button>
          )}
          <button className="btn btn-primary" disabled={busy}>
            {busy ? 'Sending…' : 'Send feedback'}
          </button>
        </div>
      </form>
    </section>
  );
}

/** The API's saved feedback may or may not echo the ticked entries back. */
function savedEntries(inv: InvestigationDetail): string[] {
  const w = inv.feedback?.wrong_entries;
  return Array.isArray(w) ? w.filter((x): x is string => typeof x === 'string') : [];
}
