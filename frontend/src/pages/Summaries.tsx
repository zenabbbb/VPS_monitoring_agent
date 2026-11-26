import { NavLink, useParams } from 'react-router-dom';
import { api } from '../api';
import { ErrorBox, fmtTime, Loading, Markdown, useLoad } from '../components/ui';

export default function Summaries() {
  const { scope } = useParams();
  const { data, error, loading, reload } = useLoad(async () => {
    const list = await api.summaries();
    // system.md first, then services by name.
    return [...list].sort((a, b) =>
      a.scope === 'system' ? -1 : b.scope === 'system' ? 1 : a.scope.localeCompare(b.scope),
    );
  }, []);

  const current = data?.find((s) => s.scope === (scope ?? 'system')) ?? data?.[0];

  return (
    <div className="page">
      <div className="page-head">
        <h1>Summaries</h1>
        <button className="btn" onClick={reload} disabled={loading}>
          Refresh
        </button>
      </div>
      <ErrorBox error={error} onRetry={reload} />
      {loading && !data && <Loading />}
      {data && data.length === 0 && <p className="muted">No summaries yet. They are written during a graph build.</p>}
      {data && data.length > 0 && (
        <div className="split">
          <nav className="side-list">
            {data.map((s) => (
              <NavLink
                key={s.scope}
                to={`/summaries/${encodeURIComponent(s.scope)}`}
                className={() => (current?.scope === s.scope ? 'active' : '')}
              >
                {s.scope === 'system' ? 'system.md' : s.scope}
              </NavLink>
            ))}
          </nav>
          {current && (
            <article className="card split-main">
              <div className="muted small">
                {current.scope === 'system' ? 'system.md' : `Service: ${current.scope}`} · updated {fmtTime(current.updated_at)}
              </div>
              <Markdown>{current.content}</Markdown>
            </article>
          )}
        </div>
      )}
    </div>
  );
}
