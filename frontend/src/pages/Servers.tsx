import { useState } from 'react';
import { api, errorText, type RepoStatus } from '../api';
import { Badge, ErrorBox, fmtTime, Loading, useLoad } from '../components/ui';

export default function Servers() {
  const { data, setData, error, loading, reload } = useLoad(() => api.vps(), []);
  const [checking, setChecking] = useState<Record<string, boolean>>({});
  const [checkError, setCheckError] = useState<string | null>(null);

  const check = async (name: string) => {
    setChecking((c) => ({ ...c, [name]: true }));
    setCheckError(null);
    try {
      const v = await api.checkVps(name);
      setData((list) => (list ? list.map((x) => (x.name === name ? v : x)) : list));
    } catch (e) {
      setCheckError(`${name}: ${errorText(e)}`);
    } finally {
      setChecking((c) => ({ ...c, [name]: false }));
    }
  };

  const checkAll = () => data?.forEach((v) => void check(v.name));

  return (
    <div className="page">
      <div className="page-head">
        <h1>Servers</h1>
        <div className="row">
          <button className="btn" onClick={reload} disabled={loading}>
            Refresh
          </button>
          <button className="btn btn-primary" onClick={checkAll} disabled={!data?.length || Object.values(checking).some(Boolean)}>
            Check all now
          </button>
        </div>
      </div>
      <ErrorBox error={error} onRetry={reload} />
      <ErrorBox error={checkError} />
      {loading && !data && <Loading />}
      {data && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Name</th>
                <th>IP</th>
                <th>SSH</th>
                <th>Prometheus</th>
                <th>OS</th>
                <th>Last check</th>
                <th>Last discovery</th>
                <th>Notes</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {data.length === 0 && (
                <tr>
                  <td colSpan={9} className="muted">
                    No servers. Add them in Settings.
                  </td>
                </tr>
              )}
              {data.map((v) => (
                <tr key={v.name}>
                  <td>
                    <strong>{v.name}</strong>
                  </td>
                  <td className="mono">{v.ip}</td>
                  <td>
                    {v.ssh_ok === null || v.ssh_ok === undefined ? (
                      <Badge>not checked</Badge>
                    ) : v.ssh_ok ? (
                      <Badge tone="ok">reachable</Badge>
                    ) : (
                      <>
                        <Badge tone="bad">failed</Badge>
                        {v.ssh_error && <div className="small text-bad">{v.ssh_error}</div>}
                      </>
                    )}
                  </td>
                  <td>
                    {v.prometheus_up ? (
                      <>
                        <Badge tone={v.prometheus_up.down > 0 ? 'warn' : 'ok'}>
                          {v.prometheus_up.up} up · {v.prometheus_up.down} down
                        </Badge>
                      </>
                    ) : (
                      <span className="muted">-</span>
                    )}
                  </td>
                  <td>{v.os ?? '-'}</td>
                  <td className="nowrap">{fmtTime(v.checked_at)}</td>
                  <td className="nowrap">{fmtTime(v.last_discovery)}</td>
                  <td>{v.notes}</td>
                  <td>
                    <button className="btn btn-small" onClick={() => check(v.name)} disabled={checking[v.name]}>
                      {checking[v.name] ? 'Checking…' : 'Check now'}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <RepoCard />
    </div>
  );
}

function RepoCard() {
  const { data, setData, error, loading, reload } = useLoad<RepoStatus>(() => api.repoStatus(), []);
  const [busy, setBusy] = useState(false);
  const [syncError, setSyncError] = useState<string | null>(null);

  const sync = async () => {
    setBusy(true);
    setSyncError(null);
    try {
      setData(await api.repoSync());
    } catch (e) {
      setSyncError(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card">
      <div className="page-head">
        <h2>Code copy</h2>
        <button className="btn" onClick={sync} disabled={busy}>
          {busy ? 'Syncing…' : 'Sync now'}
        </button>
      </div>
      <p className="muted small">
        Changed files are copied into a local git repo after 5 quiet minutes. The graph is then updated.
      </p>
      <ErrorBox error={error} onRetry={reload} />
      <ErrorBox error={syncError} />
      {loading && !data && <Loading />}
      {data && (
        <dl className="kv">
          <div className="kv-row">
            <dt>Watching</dt>
            <dd>{data.watching ? <Badge tone="ok">yes</Badge> : <Badge tone="warn">no</Badge>}</dd>
          </div>
          <div className="kv-row">
            <dt>Last commit</dt>
            <dd>
              {data.last_commit ? (
                <>
                  <code>{data.last_commit.sha.slice(0, 10)}</code> {data.last_commit.message}{' '}
                  <span className="muted">({fmtTime(data.last_commit.time)})</span>
                </>
              ) : (
                <span className="muted">none yet</span>
              )}
            </dd>
          </div>
          <div className="kv-row">
            <dt>Last sync</dt>
            <dd>{fmtTime(data.last_sync)}</dd>
          </div>
          <div className="kv-row">
            <dt>Changes waiting</dt>
            <dd>{data.pending_since ? `since ${fmtTime(data.pending_since)}` : 'none'}</dd>
          </div>
        </dl>
      )}
    </section>
  );
}
