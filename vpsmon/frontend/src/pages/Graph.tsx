import { useEffect, useMemo, useState, type FormEvent } from 'react';
import { Link, NavLink, useParams, useSearchParams } from 'react-router-dom';
import { api, errorText, type GraphEdge, type GraphNode, type MapQuestion } from '../api';
import CyGraph, { TYPE_COLORS } from '../components/CyGraph';
import { Badge, ErrorBox, fmtTime, JsonBlock, Loading, Markdown, NodeFlags, useLoad } from '../components/ui';

export default function GraphPage() {
  const { service } = useParams();
  const [params, setParams] = useSearchParams();
  const nodeId = params.get('node');
  const services = useLoad(() => api.graphServices(), []);

  const openNode = (id: string) => {
    const p = new URLSearchParams(params);
    p.set('node', id);
    setParams(p);
  };
  const closeNode = () => {
    const p = new URLSearchParams(params);
    p.delete('node');
    setParams(p);
  };

  return (
    <div className="page">
      <div className="page-head">
        <h1>Graph</h1>
      </div>
      <SearchBox onOpen={openNode} />
      <ErrorBox error={services.error} onRetry={services.reload} />
      <nav className="tabs">
        <NavLink to="/graph" end className={({ isActive }) => (isActive ? 'active' : '')}>
          System
        </NavLink>
        {services.data?.map((s) => (
          <NavLink
            key={s.name}
            to={`/graph/service/${encodeURIComponent(s.name)}`}
            className={({ isActive }) => (isActive ? 'active' : '')}
            title={s.summary}
          >
            {s.name} <span className="muted small">{s.node_count}</span>
            {s.incomplete && <span className="dot-warn" title="incomplete" />}
          </NavLink>
        ))}
      </nav>
      {service ? (
        <ServiceTab key={service} name={service} info={services.data?.find((s) => s.name === service)} onOpen={openNode} />
      ) : (
        <SystemTab selected={nodeId} onOpen={openNode} />
      )}
      {nodeId && <NodeDrawer id={nodeId} onClose={closeNode} onOpen={openNode} />}
    </div>
  );
}

function SearchBox({ onOpen }: { onOpen: (id: string) => void }) {
  const [q, setQ] = useState('');
  const [results, setResults] = useState<GraphNode[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const search = async (e: FormEvent) => {
    e.preventDefault();
    if (!q.trim()) return;
    setBusy(true);
    setError(null);
    try {
      setResults(await api.graphSearch(q.trim()));
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="search">
      <form className="row" onSubmit={search}>
        <input type="search" placeholder="Search nodes, e.g. orders" value={q} onChange={(e) => setQ(e.target.value)} />
        <button className="btn" disabled={busy || !q.trim()}>
          {busy ? 'Searching…' : 'Search'}
        </button>
        {results && (
          <button
            type="button"
            className="btn btn-small"
            onClick={() => {
              setResults(null);
              setQ('');
            }}
          >
            Clear
          </button>
        )}
      </form>
      <ErrorBox error={error} />
      {results && (
        <div className="card">
          <p className="muted small">
            {results.length} result{results.length === 1 ? '' : 's'}
            {results.length >= 50 && ' (first 50)'}
          </p>
          {results.length > 0 && <NodeRows nodes={results} onOpen={onOpen} showService />}
        </div>
      )}
    </div>
  );
}

function Legend() {
  return (
    <div className="legend">
      {TYPE_COLORS.map((t) => (
        <span key={t}>
          <span className="swatch" style={{ background: `var(--c-${t})` }} /> {t}
        </span>
      ))}
      <span>
        <span className="swatch" style={{ background: 'var(--c-other)' }} /> other
      </span>
      <span>
        <span className="swatch swatch-ring-warn" /> incomplete
      </span>
      <span>
        <span className="swatch swatch-ring-bad" /> flagged
      </span>
    </div>
  );
}

function SystemTab({ selected, onOpen }: { selected: string | null; onOpen: (id: string) => void }) {
  const { data, error, loading, reload } = useLoad(() => api.graphSystem(), []);
  return (
    <>
      <ErrorBox error={error} onRetry={reload} />
      {loading && !data && <Loading />}
      {data && (
        <>
          {data.nodes.length ? (
            <section className="card">
              <div className="page-head">
                <h2>Level 1: system</h2>
                <button className="btn btn-small" onClick={reload} disabled={loading}>
                  Refresh
                </button>
              </div>
              <Legend />
              <CyGraph nodes={data.nodes} edges={data.edges} selected={selected} onSelect={onOpen} />
              <p className="muted small">Tap a node to see its details. Drag to move, scroll or pinch to zoom.</p>
            </section>
          ) : (
            <p className="muted">The graph is empty. Start a full build on the Agent runs page.</p>
          )}
          <section className="card">
            <h2>System description</h2>
            <Markdown>{data.markdown}</Markdown>
          </section>
          {data.nodes.length > 0 && (
            <section className="card">
              <h2>Nodes</h2>
              <NodeTable nodes={data.nodes} onOpen={onOpen} />
            </section>
          )}
        </>
      )}
    </>
  );
}

function ServiceTab({
  name,
  info,
  onOpen,
}: {
  name: string;
  info?: { summary: string; incomplete: boolean; own?: boolean };
  onOpen: (id: string) => void;
}) {
  const { data, error, loading, reload } = useLoad(() => api.graphService(name), [name]);
  return (
    <>
      <ErrorBox error={error} onRetry={reload} />
      {loading && !data && <Loading />}
      {data && (
        <>
          <section className="card">
            <div className="page-head">
              <h2>
                Service: {name}{' '}
                {info && (
                  <span
                    className="muted small"
                    title="Your code: mapped from the repository. Third-party: mapped from its config on the server."
                  >
                    {info.own ? 'your code' : 'third-party'}
                  </span>
                )}{' '}
                {info?.incomplete && <Badge tone="warn">incomplete</Badge>}
              </h2>
              <button className="btn btn-small" onClick={reload} disabled={loading}>
                Refresh
              </button>
            </div>
            <Markdown>{data.markdown}</Markdown>
          </section>
          {data.questions && <MapQuestions questions={data.questions} />}
          <section className="card">
            <h2>Nodes ({data.nodes.length})</h2>
            <NodeTable nodes={data.nodes} onOpen={onOpen} />
          </section>
        </>
      )}
    </>
  );
}

function MapQuestions({ questions }: { questions: MapQuestion[] }) {
  const open = questions.filter((q) => q.state === 'open');
  const none = questions.filter((q) => q.state === 'none');
  if (!open.length && !none.length) return null;
  return (
    <section className="card">
      <h2>Map questions</h2>
      {open.length > 0 && (
        <>
          <p className="alert">
            Not answered: {open.map((q) => q.question).join(' · ')}. This part of the map may have gaps.
          </p>
          <ul className="small">
            {open.map((q) => (
              <li key={q.id}>
                <b>{q.question}</b> <span className="muted">({q.why})</span>
              </li>
            ))}
          </ul>
        </>
      )}
      {none.length > 0 && (
        <>
          <h3>Ruled out</h3>
          <ul className="small">
            {none.map((q) => (
              <li key={q.id}>
                <b>{q.question}</b> None found. Checked: <span className="muted">{q.why}</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

function NodeTable({ nodes, onOpen }: { nodes: GraphNode[]; onOpen: (id: string) => void }) {
  const [type, setType] = useState('');
  const [kind, setKind] = useState('');
  const [text, setText] = useState('');
  const types = useMemo(() => [...new Set(nodes.map((n) => n.type))].sort(), [nodes]);
  const kinds = useMemo(
    () => [...new Set(nodes.filter((n) => !type || n.type === type).map((n) => n.kind))].filter(Boolean).sort(),
    [nodes, type],
  );
  useEffect(() => {
    if (kind && !kinds.includes(kind)) setKind('');
  }, [kinds, kind]);

  const t = text.trim().toLowerCase();
  const shown = nodes.filter(
    (n) =>
      (!type || n.type === type) &&
      (!kind || n.kind === kind) &&
      (!t || n.name.toLowerCase().includes(t) || n.id.toLowerCase().includes(t) || (n.summary ?? '').toLowerCase().includes(t)),
  );

  return (
    <>
      <div className="filters">
        <label>
          Type
          <select value={type} onChange={(e) => setType(e.target.value)}>
            <option value="">All</option>
            {types.map((x) => (
              <option key={x}>{x}</option>
            ))}
          </select>
        </label>
        <label>
          Kind
          <select value={kind} onChange={(e) => setKind(e.target.value)}>
            <option value="">All</option>
            {kinds.map((x) => (
              <option key={x}>{x}</option>
            ))}
          </select>
        </label>
        <label>
          Name
          <input value={text} placeholder="Filter" onChange={(e) => setText(e.target.value)} />
        </label>
        <span className="muted small">
          {shown.length} of {nodes.length}
        </span>
      </div>
      <NodeRows nodes={shown} onOpen={onOpen} />
    </>
  );
}

function NodeRows({ nodes, onOpen, showService }: { nodes: GraphNode[]; onOpen: (id: string) => void; showService?: boolean }) {
  return (
    <div className="table-wrap">
      <table className="clickable">
        <thead>
          <tr>
            <th>Name</th>
            <th>Type</th>
            <th>Kind</th>
            {showService && <th>Service</th>}
            <th>Summary</th>
            <th>Source</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          {nodes.map((n) => (
            <tr key={n.id} onClick={() => onOpen(n.id)}>
              <td>
                <button type="button" className="link-btn" onClick={(e) => (e.stopPropagation(), onOpen(n.id))}>
                  {n.name}
                </button>
                <div className="muted small mono">{n.id}</div>
              </td>
              <td>{n.type}</td>
              <td>{n.kind}</td>
              {showService && <td>{n.service ?? (n.level === 1 ? 'system' : '-')}</td>}
              <td className="summary-cell">{n.summary}</td>
              <td className="mono small">{sourceText(n)}</td>
              <td className="nowrap">
                <NodeFlags flagged={n.flagged} incomplete={n.incomplete} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function sourceText(n: GraphNode): string {
  if (!n.source_file) return '';
  return n.source_line ? `${n.source_file}:${n.source_line}` : n.source_file;
}

function NodeDrawer({ id, onClose, onOpen }: { id: string; onClose: () => void; onOpen: (id: string) => void }) {
  const { data, error, loading, reload } = useLoad(() => api.graphNode(id), [id]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const n = data?.node;
  return (
    <>
      <div className="drawer-backdrop" onClick={onClose} />
      <aside className="drawer" aria-label="Node details">
        <div className="drawer-head">
          <h2>{n?.name ?? id}</h2>
          <button className="btn btn-small" onClick={onClose}>
            Close
          </button>
        </div>
        <ErrorBox error={error} onRetry={reload} />
        {loading && !data && <Loading />}
        {n && data && (
          <>
            <p>
              <NodeFlags flagged={n.flagged} incomplete={n.incomplete} />
            </p>
            <dl className="kv">
              <div className="kv-row">
                <dt>ID</dt>
                <dd className="mono">{n.id}</dd>
              </div>
              <div className="kv-row">
                <dt>Type / kind</dt>
                <dd>
                  {n.type} / {n.kind}
                </dd>
              </div>
              <div className="kv-row">
                <dt>Level</dt>
                <dd>{n.level}</dd>
              </div>
              {n.service && (
                <div className="kv-row">
                  <dt>Service</dt>
                  <dd>
                    <Link to={`/graph/service/${encodeURIComponent(n.service)}?node=${encodeURIComponent(n.id)}`}>{n.service}</Link>
                  </dd>
                </div>
              )}
              {n.source_file && (
                <div className="kv-row">
                  <dt>Source</dt>
                  <dd className="mono">{sourceText(n)}</dd>
                </div>
              )}
              <div className="kv-row">
                <dt>Updated</dt>
                <dd>{fmtTime(n.updated_at)}</dd>
              </div>
            </dl>
            {n.summary && <p className="pre-line">{n.summary}</p>}
            <h3>Details</h3>
            <JsonBlock value={n.details} />
            <h3>Outgoing edges ({data.edges_out.length})</h3>
            <EdgeList edges={data.edges_out} dir="out" onOpen={onOpen} />
            <h3>Incoming edges ({data.edges_in.length})</h3>
            <EdgeList edges={data.edges_in} dir="in" onOpen={onOpen} />
          </>
        )}
      </aside>
    </>
  );
}

function EdgeList({ edges, dir, onOpen }: { edges: GraphEdge[]; dir: 'in' | 'out'; onOpen: (id: string) => void }) {
  if (!edges.length) return <p className="muted">None.</p>;
  return (
    <ul className="edge-list">
      {edges.map((e) => {
        const other = dir === 'out' ? e.dst : e.src;
        const hasDetails = !!e.details && typeof e.details === 'object' && Object.keys(e.details as object).length > 0;
        return (
          <li key={e.id}>
            {dir === 'in' && (
              <>
                <button type="button" className="link-btn mono" onClick={() => onOpen(other)}>
                  {other}
                </button>{' '}
              </>
            )}
            <Badge tone="info">{e.type}</Badge>
            {dir === 'out' && (
              <>
                {' '}
                <button type="button" className="link-btn mono" onClick={() => onOpen(other)}>
                  {other}
                </button>
              </>
            )}
            {hasDetails && (
              <details className="small">
                <summary>details</summary>
                <JsonBlock value={e.details} />
              </details>
            )}
          </li>
        );
      })}
    </ul>
  );
}
