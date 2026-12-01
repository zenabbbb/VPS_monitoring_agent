import { useEffect, useState, type ReactNode } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { api } from '../api';
import {
  CommandList,
  DiffView,
  ErrorBox,
  fmtTime,
  JevView,
  KeyValues,
  Loading,
  StatusBadge,
  useLoad,
  CopyButton,
} from '../components/ui';

const STATUSES = ['proposed', 'blocked', 'applied', 'failed', 'undone', 'withdrawn'];
const KINDS = ['config', 'code'];

export function useThresholds() {
  const [t, setT] = useState<Record<string, number> | undefined>();
  useEffect(() => {
    api
      .settingsCached()
      .then((s) => setT(s.config.jev?.thresholds))
      .catch(() => undefined);
  }, []);
  return t;
}

export function SuggestionsPage() {
  const [params, setParams] = useSearchParams();
  const status = params.get('status') ?? '';
  const kind = params.get('kind') ?? '';
  const navigate = useNavigate();
  const { data, error, loading, reload } = useLoad(() => api.suggestions(status, kind), [status, kind]);

  const setFilter = (key: string, value: string) => {
    const p = new URLSearchParams(params);
    if (value) p.set(key, value);
    else p.delete(key);
    setParams(p, { replace: true });
  };

  return (
    <div className="page">
      <div className="page-head">
        <h1>Log suggestions</h1>
        <a className="btn" href={api.suggestionsExportUrl} download="log-suggestions.md">
          Export markdown
        </a>
      </div>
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
          Kind
          <select value={kind} onChange={(e) => setFilter('kind', e.target.value)}>
            <option value="">All</option>
            {KINDS.map((s) => (
              <option key={s} value={s}>
                {s}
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
                <th>Title</th>
                <th>Kind</th>
                <th>Status</th>
                <th>Service</th>
                <th>Server</th>
                <th>Updated</th>
              </tr>
            </thead>
            <tbody>
              {data.length === 0 && (
                <tr>
                  <td colSpan={7} className="muted">
                    No suggestions match.
                  </td>
                </tr>
              )}
              {data.map((s) => (
                <tr key={s.id} onClick={() => navigate(`/suggestions/${s.id}`)}>
                  <td>{s.id}</td>
                  <td>
                    <Link to={`/suggestions/${s.id}`} onClick={(e) => e.stopPropagation()}>
                      {s.title}
                    </Link>
                  </td>
                  <td>{s.kind}</td>
                  <td>
                    <StatusBadge status={s.status} />
                  </td>
                  <td>{s.service}</td>
                  <td>{s.vps ?? '-'}</td>
                  <td className="nowrap">{fmtTime(s.updated_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export function Section({ title, children, actions }: { title: string; children: ReactNode; actions?: ReactNode }) {
  return (
    <section className="card">
      <div className="page-head">
        <h2>{title}</h2>
        {actions}
      </div>
      {children}
    </section>
  );
}

export function SuggestionDetailPage() {
  const { id = '' } = useParams();
  const thresholds = useThresholds();
  const { data: s, error, loading, reload } = useLoad(() => api.suggestion(id), [id]);

  return (
    <div className="page">
      <p>
        <Link to="/suggestions">← All log suggestions</Link>
      </p>
      <ErrorBox error={error} onRetry={reload} />
      {loading && !s && <Loading />}
      {s && (
        <>
          <div className="page-head">
            <h1>
              #{s.id} {s.title}
            </h1>
            <StatusBadge status={s.status} />
          </div>
          <dl className="kv card">
            <div className="kv-row">
              <dt>Kind</dt>
              <dd>{s.kind === 'code' ? 'code logging (git patch)' : 'service config'}</dd>
            </div>
            <div className="kv-row">
              <dt>Service</dt>
              <dd>{s.service}</dd>
            </div>
            <div className="kv-row">
              <dt>Server</dt>
              <dd>{s.vps ?? '-'}</dd>
            </div>
            <div className="kv-row">
              <dt>Created</dt>
              <dd>{fmtTime(s.created_at)}</dd>
            </div>
            <div className="kv-row">
              <dt>Updated</dt>
              <dd>{fmtTime(s.updated_at)}</dd>
            </div>
            {s.change_ids?.length > 0 && (
              <div className="kv-row">
                <dt>Changes</dt>
                <dd>
                  {s.change_ids.map((c, i) => (
                    <span key={c}>
                      {i > 0 && ', '}
                      <Link to={`/changes/${c}`}>#{c}</Link>
                    </span>
                  ))}
                </dd>
              </div>
            )}
          </dl>

          {s.block_reason && (
            <div className="alert alert-warn">
              <strong>Blocked:</strong> <span className="pre-line">{s.block_reason}</span>
            </div>
          )}

          {s.withdraw_reason && (
            <div className="alert">
              <strong>Withdrawn by the agent:</strong> <span className="pre-line">{s.withdraw_reason}</span>
            </div>
          )}

          <Section title="Why">
            <p className="pre-line">{s.reason || <span className="muted">No reason given.</span>}</p>
          </Section>

          {s.default_source && (
            <Section title="What it does today (and where that was checked)">
              <p className="pre-line">{s.default_source}</p>
            </Section>
          )}

          {s.explanation && (
            <Section title="Explanation">
              <p className="pre-line">{s.explanation}</p>
            </Section>
          )}

          {s.kind === 'config' && (
            <>
              <Section title="Commands">
                <CommandList commands={s.commands} />
              </Section>
              <Section title="What the commands do (parsed)">
                <KeyValues value={s.effects} />
              </Section>
              <Section title="Diff">
                <DiffView diff={s.diff} />
              </Section>
            </>
          )}

          {(s.kind === 'code' || s.patch) && (
            <Section
              title="Patch"
              actions={
                s.patch ? (
                  <div className="row">
                    <CopyButton text={s.patch} />
                    <a className="btn btn-small" href={api.suggestionPatchUrl(s.id)} download={`suggestion-${s.id}.patch`}>
                      Download .patch
                    </a>
                  </div>
                ) : undefined
              }
            >
              <DiffView diff={s.patch} />
            </Section>
          )}

          {s.kind === 'code' && s.diff && !s.patch && (
            <Section title="Diff">
              <DiffView diff={s.diff} />
            </Section>
          )}

          <Section title="Jev check">
            <JevView jev={s.jev} thresholds={thresholds} />
          </Section>
        </>
      )}
    </div>
  );
}
