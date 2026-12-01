import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { errorText, type AccessMode, type Jev } from '../api';

// ---- hooks ---------------------------------------------------------------

export function useLoad<T>(fn: () => Promise<T>, deps: unknown[]) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const seq = useRef(0);
  const run = useCallback(fn, deps);

  const reload = useCallback(async () => {
    const my = ++seq.current;
    setLoading(true);
    try {
      const d = await run();
      if (my === seq.current) {
        setData(d);
        setError(null);
      }
    } catch (e) {
      if (my === seq.current) setError(errorText(e));
    } finally {
      if (my === seq.current) setLoading(false);
    }
  }, [run]);

  useEffect(() => {
    void reload();
  }, [reload]);

  return { data, setData, error, loading, reload };
}

export function useInterval(cb: () => void, ms: number | null) {
  const ref = useRef(cb);
  ref.current = cb;
  useEffect(() => {
    if (ms === null) return;
    const t = window.setInterval(() => ref.current(), ms);
    return () => window.clearInterval(t);
  }, [ms]);
}

// ---- formatting ----------------------------------------------------------

const numFmt = new Intl.NumberFormat();
export const fmtNum = (n: number | null | undefined) => (n === null || n === undefined ? '-' : numFmt.format(n));

export function fmtTime(iso: string | null | undefined): string {
  if (!iso) return '-';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

// ---- small pieces --------------------------------------------------------

export function Loading({ text = 'Loading…' }: { text?: string }) {
  return <p className="muted">{text}</p>;
}

export function ErrorBox({ error, onRetry }: { error: string | null | undefined; onRetry?: () => void }) {
  if (!error) return null;
  return (
    <div className="alert alert-error" role="alert">
      <span className="pre-line">{error}</span>
      {onRetry && (
        <button className="btn btn-small" onClick={onRetry}>
          Retry
        </button>
      )}
    </div>
  );
}

export type Tone = 'ok' | 'bad' | 'warn' | 'info' | 'muted';

export function Badge({ tone = 'muted', children, title }: { tone?: Tone; children: ReactNode; title?: string }) {
  return (
    <span className={`badge badge-${tone}`} title={title}>
      {children}
    </span>
  );
}

const statusTones: Record<string, Tone> = {
  proposed: 'info',
  blocked: 'warn',
  applied: 'ok',
  failed: 'bad',
  undone: 'muted',
  restored: 'warn',
  running: 'info',
  paused: 'warn',
  done: 'ok',
  stopped: 'muted',
  applying: 'info',
  interrupted: 'bad',
  queued: 'info',
  firing: 'bad',
  resolved: 'ok',
  withdrawn: 'muted',
};

export function StatusBadge({ status }: { status: string }) {
  return <Badge tone={statusTones[status] ?? 'muted'}>{status}</Badge>;
}

export function NodeFlags({ flagged, incomplete }: { flagged?: boolean; incomplete?: boolean }) {
  return (
    <>
      {incomplete && (
        <Badge tone="warn" title="The agent has not finished this part">
          incomplete
        </Badge>
      )}
      {flagged && (
        <Badge tone="bad" title="The agent marked this for a closer look">
          flagged
        </Badge>
      )}
    </>
  );
}

export function Markdown({ children }: { children: string | null | undefined }) {
  if (!children || !children.trim()) return <p className="muted">Nothing here yet.</p>;
  return (
    <div className="markdown">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          // GFM turns names like postgresql@16-main.service into mailto: links; show those as plain code instead
          a: ({ href, children: kids, ...rest }) =>
            href && href.startsWith('mailto:') ? <code>{kids}</code> : <a href={href} {...rest}>{kids}</a>,
        }}
      >
        {children}
      </ReactMarkdown>
    </div>
  );
}

export function DiffView({ diff }: { diff: string | null | undefined }) {
  if (!diff) return <p className="muted">No diff.</p>;
  const lines = diff.replace(/\n$/, '').split('\n');
  return (
    <pre className="diff">
      {lines.map((l, i) => {
        let cls = '';
        if (l.startsWith('+++') || l.startsWith('---')) cls = 'd-file';
        else if (l.startsWith('@@')) cls = 'd-hunk';
        else if (l.startsWith('+')) cls = 'd-add';
        else if (l.startsWith('-')) cls = 'd-del';
        else if (/^(diff |index |new file|deleted file|similarity|rename |From |Subject:|Date:)/.test(l)) cls = 'd-meta';
        return (
          <span key={i} className={`d-line ${cls}`}>
            {l || ' '}
            {'\n'}
          </span>
        );
      })}
    </pre>
  );
}

export function JsonBlock({ value }: { value: unknown }) {
  if (value === null || value === undefined) return <p className="muted">None.</p>;
  return <pre className="code">{JSON.stringify(value, null, 2)}</pre>;
}

/** Shows a parsed object as a key list, falling back to JSON for nested values. */
export function KeyValues({ value }: { value: unknown }) {
  if (value === null || value === undefined) return <p className="muted">None.</p>;
  if (typeof value !== 'object' || Array.isArray(value)) return <JsonBlock value={value} />;
  const entries = Object.entries(value as Record<string, unknown>);
  if (!entries.length) return <p className="muted">None.</p>;
  return (
    <dl className="kv">
      {entries.map(([k, v]) => (
        <div key={k} className="kv-row">
          <dt>{k.replace(/_/g, ' ')}</dt>
          <dd>
            {Array.isArray(v) && v.every((x) => typeof x !== 'object' || x === null) ? (
              v.length ? (
                <ul className="plain-list">
                  {v.map((x, i) => (
                    <li key={i}>
                      <code>{String(x)}</code>
                    </li>
                  ))}
                </ul>
              ) : (
                <span className="muted">none</span>
              )
            ) : typeof v === 'object' && v !== null ? (
              <pre className="code">{JSON.stringify(v, null, 2)}</pre>
            ) : typeof v === 'boolean' ? (
              v ? 'yes' : 'no'
            ) : (
              <code>{String(v)}</code>
            )}
          </dd>
        </div>
      ))}
    </dl>
  );
}

export function CommandList({ commands }: { commands: string[] | null | undefined }) {
  if (!commands || !commands.length) return <p className="muted">No commands.</p>;
  return <pre className="code">{commands.map((c) => '$ ' + c).join('\n')}</pre>;
}

export function JevView({ jev, thresholds }: { jev: Jev | null | undefined; thresholds?: Record<string, number> }) {
  if (!jev) return <p className="muted">Not checked by Jev.</p>;
  return (
    <div>
      <p>
        {jev.passed ? <Badge tone="ok">passed</Badge> : <Badge tone="bad">failed</Badge>}
      </p>
      {Object.keys(jev.scores ?? {}).length > 0 && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Question</th>
                <th>Score</th>
                <th>Limit</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(jev.scores).map(([k, v]) => {
                const min = thresholds?.[`${k}_min`];
                const max = thresholds?.[`${k}_max`];
                let limit = '-';
                let ok: boolean | null = null;
                if (min !== undefined) {
                  limit = `≥ ${min}`;
                  ok = v >= min;
                } else if (max !== undefined) {
                  limit = `≤ ${max}`;
                  ok = v <= max;
                }
                return (
                  <tr key={k}>
                    <td>{k.replace(/_/g, ' ')}</td>
                    <td className={ok === null ? '' : ok ? 'text-ok' : 'text-bad'}>
                      {typeof v === 'number' ? v.toFixed(2) : String(v)}
                    </td>
                    <td className="muted">{limit}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {jev.reasons?.length > 0 && (
        <ul>
          {jev.reasons.map((r, i) => (
            <li key={i}>{r}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function CopyButton({ text, label = 'Copy' }: { text: string; label?: string }) {
  const [done, setDone] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      // Fallback for non-secure contexts (plain http).
      const ta = document.createElement('textarea');
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
    }
    setDone(true);
    window.setTimeout(() => setDone(false), 1500);
  };
  return (
    <button type="button" className="btn btn-small" onClick={copy}>
      {done ? 'Copied' : label}
    </button>
  );
}

export function Modal({
  title,
  children,
  onClose,
  wide,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
  wide?: boolean;
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);
  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className={`modal ${wide ? 'modal-wide' : ''}`} role="dialog" aria-modal="true" aria-label={title}>
        <h2>{title}</h2>
        {children}
      </div>
    </div>
  );
}

export function ConfirmDialog(props: {
  title: string;
  message: ReactNode;
  confirmLabel: string;
  danger?: boolean;
  onConfirm: () => Promise<void> | void;
  onCancel: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const confirm = async () => {
    setBusy(true);
    setError(null);
    try {
      await props.onConfirm();
    } catch (e) {
      setError(errorText(e));
      setBusy(false);
    }
  };
  return (
    <Modal title={props.title} onClose={() => !busy && props.onCancel()}>
      <div className="modal-body">{props.message}</div>
      <ErrorBox error={error} />
      <div className="row-end">
        <button className="btn" onClick={props.onCancel} disabled={busy}>
          Cancel
        </button>
        <button className={`btn ${props.danger ? 'btn-danger' : 'btn-primary'}`} onClick={confirm} disabled={busy}>
          {busy ? 'Working…' : props.confirmLabel}
        </button>
      </div>
    </Modal>
  );
}

/** Editable list of strings (folders, regexes). */
export function ListEditor({
  value,
  onChange,
  placeholder,
  addLabel = 'Add',
  mono = true,
}: {
  value: string[];
  onChange: (v: string[]) => void;
  placeholder?: string;
  addLabel?: string;
  mono?: boolean;
}) {
  return (
    <div className="list-editor">
      {value.map((item, i) => (
        <div key={i} className="list-row">
          <input
            className={mono ? 'mono' : ''}
            value={item}
            placeholder={placeholder}
            onChange={(e) => onChange(value.map((x, j) => (j === i ? e.target.value : x)))}
          />
          <button type="button" className="btn btn-small" onClick={() => onChange(value.filter((_, j) => j !== i))}>
            Remove
          </button>
        </div>
      ))}
      <button type="button" className="btn btn-small" onClick={() => onChange([...value, ''])}>
        {addLabel}
      </button>
    </div>
  );
}

/** Number input that lets the user clear the field while typing. */
export function NumField({
  value,
  onChange,
  step,
  min,
  max,
  id,
}: {
  value: number | null;
  onChange: (v: number | null) => void;
  step?: number | 'any';
  min?: number;
  max?: number;
  id?: string;
}) {
  const [text, setText] = useState(value === null || value === undefined ? '' : String(value));
  useEffect(() => {
    const parsed = text.trim() === '' ? null : Number(text);
    if (parsed !== value) setText(value === null || value === undefined ? '' : String(value));
  }, [value]);
  return (
    <input
      id={id}
      type="number"
      inputMode="decimal"
      step={step}
      min={min}
      max={max}
      value={text}
      onChange={(e) => {
        setText(e.target.value);
        const t = e.target.value.trim();
        if (t === '') onChange(null);
        else if (!isNaN(Number(t))) onChange(Number(t));
      }}
    />
  );
}

export function Field({
  label,
  help,
  children,
  htmlFor,
}: {
  label: string;
  help?: ReactNode;
  children: ReactNode;
  htmlFor?: string;
}) {
  return (
    <div className="field">
      <label htmlFor={htmlFor}>{label}</label>
      {children}
      {help && <div className="help">{help}</div>}
    </div>
  );
}

export function TestResultView({ result }: { result: TestState }) {
  if (result.busy) return <span className="muted">Testing…</span>;
  if (result.error) return <span className="text-bad pre-line">Failed: {result.error}</span>;
  const r = result.result;
  if (!r) return null;
  if (!r.ok) return <span className="text-bad pre-line">Failed: {r.error ?? 'unknown error'}</span>;
  return (
    <span className="text-ok">
      OK
      {r.targets !== undefined && ` · ${r.targets} targets`}
      {r.version && ` · version ${r.version}`}
      {r.docker_access !== undefined && (
        <>
          {' · Docker access: '}
          {r.docker_access ? 'yes' : <span className="text-warn">no</span>}
        </>
      )}
      {r.output && <pre className="code small">{r.output}</pre>}
    </span>
  );
}

export interface TestState {
  busy: boolean;
  error?: string;
  result?: import('../api').TestResult;
}

export const ACCESS_TEXT: Record<AccessMode, { title: string; text: string }> = {
  read_only: {
    title: 'Read only',
    text: 'The agent only looks. Log suggestions are shown, never applied.',
  },
  read_write: {
    title: 'Read and write',
    text: 'The agent may apply config log changes on servers by itself, with no human approval, if our command check and Jev both pass. The SSH user then needs sudo. Every change is logged and can be undone.',
  },
};

export function AccessModeChoice({ value, onChange }: { value: AccessMode | null; onChange: (v: AccessMode) => void }) {
  return (
    <div className="choice-list">
      {(['read_only', 'read_write'] as AccessMode[]).map((m) => (
        <label key={m} className={`choice ${value === m ? 'selected' : ''}`}>
          <input type="radio" name="access_mode" checked={value === m} onChange={() => onChange(m)} />
          <span>
            <strong>{ACCESS_TEXT[m].title}</strong>
            <span className="choice-text">{ACCESS_TEXT[m].text}</span>
          </span>
        </label>
      ))}
      {value === 'read_write' && (
        <div className="alert alert-warn">
          <strong>Warning:</strong> in this mode, commands run on your servers with no person checking them first. Only
          the command check and Jev stand in the way. Give the SSH user sudo only if you accept this.
        </div>
      )}
    </div>
  );
}

export function Collapsible({
  summary,
  children,
  defaultOpen = false,
}: {
  summary: ReactNode;
  children: ReactNode;
  defaultOpen?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <details className="collapsible" open={open} onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}>
      <summary>{summary}</summary>
      {open && <div className="collapsible-body">{children}</div>}
    </details>
  );
}
