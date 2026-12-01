import { useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { api, errorText } from '../api';
import {
  CommandList,
  ConfirmDialog,
  DiffView,
  ErrorBox,
  fmtTime,
  JevView,
  KeyValues,
  Loading,
  StatusBadge,
  useLoad,
} from '../components/ui';
import { Section, useThresholds } from './Suggestions';

export function ChangesPage() {
  const navigate = useNavigate();
  const { data, error, loading, reload } = useLoad(() => api.changes(), []);
  return (
    <div className="page">
      <div className="page-head">
        <h1>Activity</h1>
        <button className="btn" onClick={reload} disabled={loading}>
          Refresh
        </button>
      </div>
      <p className="muted">Every change the agent made on a server. Each can be undone.</p>
      <ErrorBox error={error} onRetry={reload} />
      {loading && !data && <Loading />}
      {data && (
        <div className="table-wrap">
          <table className="clickable">
            <thead>
              <tr>
                <th>#</th>
                <th>When</th>
                <th>Summary</th>
                <th>Server</th>
                <th>Service</th>
                <th>Status</th>
                <th>Suggestion</th>
              </tr>
            </thead>
            <tbody>
              {data.length === 0 && (
                <tr>
                  <td colSpan={7} className="muted">
                    No changes yet.
                  </td>
                </tr>
              )}
              {data.map((c) => (
                <tr key={c.id} onClick={() => navigate(`/changes/${c.id}`)}>
                  <td>{c.id}</td>
                  <td className="nowrap">{fmtTime(c.created_at)}</td>
                  <td>
                    <Link to={`/changes/${c.id}`} onClick={(e) => e.stopPropagation()}>
                      {c.summary}
                    </Link>
                  </td>
                  <td>{c.vps}</td>
                  <td>{c.service}</td>
                  <td>
                    <StatusBadge status={c.status} />
                  </td>
                  <td>
                    {c.suggestion_id ? (
                      <Link to={`/suggestions/${c.suggestion_id}`} onClick={(e) => e.stopPropagation()}>
                        #{c.suggestion_id}
                      </Link>
                    ) : (
                      '-'
                    )}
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

export function ChangeDetailPage() {
  const { id = '' } = useParams();
  const thresholds = useThresholds();
  const { data: c, setData, error, loading, reload } = useLoad(() => api.change(id), [id]);
  const [confirm, setConfirm] = useState(false);
  const [restoreErr, setRestoreErr] = useState<string | null>(null);
  const [restoring, setRestoring] = useState(false);

  const restore = async () => {
    setRestoring(true);
    setRestoreErr(null);
    try {
      const updated = await api.restoreChange(id);
      setData((prev) => (prev ? { ...prev, ...updated } : prev));
      void reload();
    } catch (e) {
      setRestoreErr(errorText(e));
    } finally {
      setRestoring(false);
    }
  };

  const undo = async () => {
    const updated = await api.undoChange(id);
    setConfirm(false);
    setData((prev) => (prev ? { ...prev, ...updated } : prev));
    void reload();
  };

  return (
    <div className="page">
      <p>
        <Link to="/changes">← All activity</Link>
      </p>
      <ErrorBox error={error} onRetry={reload} />
      {loading && !c && <Loading />}
      {c && (
        <>
          <div className="page-head">
            <h1>
              Change #{c.id}
            </h1>
            <div className="row">
              <StatusBadge status={c.status} />
              {c.status === 'applied' && (
                <button className="btn btn-danger" onClick={() => setConfirm(true)}>
                  Undo
                </button>
              )}
              {(c.status === 'interrupted' || c.status === 'failed') && (
                <button className="btn btn-danger" disabled={restoring} onClick={() => void restore()}>
                  {restoring ? 'Restoring…' : 'Restore'}
                </button>
              )}
            </div>
          </div>
          {c.status === 'interrupted' && (
            <p className="alert">
              vpsmon stopped in the middle of this change, so the server may be half-changed. Restore puts back the
              backed-up files, removes files vpsmon created, and reloads the service.
            </p>
          )}
          <ErrorBox error={restoreErr} />
          <p>{c.summary}</p>
          <dl className="kv card">
            <div className="kv-row">
              <dt>Server</dt>
              <dd>{c.vps}</dd>
            </div>
            <div className="kv-row">
              <dt>Service</dt>
              <dd>{c.service}</dd>
            </div>
            <div className="kv-row">
              <dt>When</dt>
              <dd>{fmtTime(c.created_at)}</dd>
            </div>
            {c.undone_at && (
              <div className="kv-row">
                <dt>Undone</dt>
                <dd>{fmtTime(c.undone_at)}</dd>
              </div>
            )}
            {c.suggestion_id && (
              <div className="kv-row">
                <dt>Suggestion</dt>
                <dd>
                  <Link to={`/suggestions/${c.suggestion_id}`}>#{c.suggestion_id}</Link>
                </dd>
              </div>
            )}
          </dl>

          <Section title="Commands">
            <CommandList commands={c.commands} />
          </Section>
          <Section title="What the commands do (parsed)">
            <KeyValues value={c.effects} />
          </Section>
          <Section title="Diff">
            <DiffView diff={c.diff} />
          </Section>
          <Section title="Jev check">
            <JevView jev={c.jev} thresholds={thresholds} />
          </Section>
          <Section title="Output">
            {c.output ? <pre className="code">{c.output}</pre> : <p className="muted">No output.</p>}
          </Section>
          <Section title="Backups">
            {c.backups && Object.keys(c.backups).length ? (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>File</th>
                      <th>Backup</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(c.backups).map(([f, b]) => (
                      <tr key={f}>
                        <td className="mono">{f}</td>
                        <td className="mono">{b}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="muted">No backups.</p>
            )}
          </Section>
          {c.undo_output && (
            <Section title="Undo output">
              <pre className="code">{c.undo_output}</pre>
            </Section>
          )}
        </>
      )}
      {confirm && c && (
        <ConfirmDialog
          title={`Undo change #${c.id}?`}
          message={
            <>
              <p>
                This puts back the files from before the change on <strong>{c.vps}</strong> ({c.service}).
                The result is logged here.
              </p>
              {c.backups && Object.keys(c.backups).length > 0 && (
                <ul>
                  {Object.keys(c.backups).map((f) => (
                    <li key={f} className="mono">
                      {f}
                    </li>
                  ))}
                </ul>
              )}
            </>
          }
          confirmLabel="Undo change"
          danger
          onConfirm={undo}
          onCancel={() => setConfirm(false)}
        />
      )}
    </div>
  );
}
