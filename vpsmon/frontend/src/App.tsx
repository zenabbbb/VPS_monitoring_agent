import { lazy, Suspense, useCallback, useEffect, useState } from 'react';
import { Link, Navigate, NavLink, Route, Routes, useNavigate } from 'react-router-dom';
import { api, BANNER_REFRESH_EVENT, errorText, SETUP_REQUIRED_EVENT, UNAUTHORIZED_EVENT, type Run } from './api';
import { ErrorBox, fmtNum, Loading, NumField, useInterval } from './components/ui';
import SetupWizard from './pages/Setup';
import Login from './pages/Login';
import Servers from './pages/Servers';
import Summaries from './pages/Summaries';
import { SuggestionDetailPage, SuggestionsPage } from './pages/Suggestions';
import { ChangeDetailPage, ChangesPage } from './pages/Changes';
import { RunDetailPage, RunsPage } from './pages/Runs';
import SettingsPage from './pages/Settings';
import { InvestigationDetailPage, InvestigationsPage } from './pages/Investigations';
import CheatsheetPage from './pages/Cheatsheet';

// The graph page pulls in cytoscape, so load it only when needed.
const GraphPage = lazy(() => import('./pages/Graph'));

type AuthState = { kind: 'loading' } | { kind: 'error'; error: string } | { kind: 'setup' } | { kind: 'login' } | { kind: 'ok'; username: string };

export default function App() {
  const [auth, setAuth] = useState<AuthState>({ kind: 'loading' });

  const check = useCallback(async () => {
    setAuth({ kind: 'loading' });
    try {
      const s = await api.setupStatus();
      if (s.needs_setup) {
        setAuth({ kind: 'setup' });
        return;
      }
      const me = await api.me();
      setAuth({ kind: 'ok', username: me.username });
    } catch (e) {
      const status = (e as { status?: number }).status;
      if (status === 401) setAuth({ kind: 'login' });
      else if (status === 409) setAuth({ kind: 'setup' });
      else setAuth({ kind: 'error', error: errorText(e) });
    }
  }, []);

  useEffect(() => {
    void check();
  }, [check]);

  useEffect(() => {
    const toSetup = () => setAuth({ kind: 'setup' });
    const toLogin = () => setAuth((a) => (a.kind === 'setup' ? a : { kind: 'login' }));
    window.addEventListener(SETUP_REQUIRED_EVENT, toSetup);
    window.addEventListener(UNAUTHORIZED_EVENT, toLogin);
    return () => {
      window.removeEventListener(SETUP_REQUIRED_EVENT, toSetup);
      window.removeEventListener(UNAUTHORIZED_EVENT, toLogin);
    };
  }, []);

  switch (auth.kind) {
    case 'loading':
      return (
        <div className="center-page">
          <Loading />
        </div>
      );
    case 'error':
      return (
        <div className="center-page">
          <ErrorBox error={auth.error} onRetry={check} />
        </div>
      );
    case 'setup':
      return <SetupWizard onDone={check} />;
    case 'login':
      return <Login onLogin={(username) => setAuth({ kind: 'ok', username })} />;
    case 'ok':
      return <Shell username={auth.username} onLogout={() => setAuth({ kind: 'login' })} />;
  }
}

const NAV = [
  { to: '/', label: 'Servers', end: true },
  { to: '/graph', label: 'Graph' },
  { to: '/summaries', label: 'Summaries' },
  { to: '/suggestions', label: 'Log suggestions' },
  { to: '/changes', label: 'Activity' },
  { to: '/runs', label: 'Agent runs' },
  { to: '/investigations', label: 'Investigations' },
  { to: '/cheatsheet', label: 'Cheatsheet' },
  { to: '/settings', label: 'Settings' },
];

function Shell({ username, onLogout }: { username: string; onLogout: () => void }) {
  const navigate = useNavigate();
  const logout = async () => {
    try {
      await api.logout();
    } catch {
      // Ignore: we drop the session on our side anyway.
    }
    onLogout();
    navigate('/');
  };
  return (
    <div className="app">
      <header className="topbar">
        <div className="topbar-row">
          <Link to="/" className="brand">
            VPS Monitor
          </Link>
          <div className="user">
            <span className="muted">{username}</span>
            <button className="btn btn-small" onClick={logout}>
              Log out
            </button>
          </div>
        </div>
        <nav className="nav">
          {NAV.map((n) => (
            <NavLink key={n.to} to={n.to} end={n.end} className={({ isActive }) => (isActive ? 'active' : '')}>
              {n.label}
            </NavLink>
          ))}
        </nav>
      </header>
      <PausedBanner />
      <main className="main">
        <Suspense fallback={<Loading />}>
          <Routes>
            <Route path="/" element={<Servers />} />
            <Route path="/graph" element={<GraphPage />} />
            <Route path="/graph/service/:service" element={<GraphPage />} />
            <Route path="/summaries" element={<Summaries />} />
            <Route path="/summaries/:scope" element={<Summaries />} />
            <Route path="/suggestions" element={<SuggestionsPage />} />
            <Route path="/suggestions/:id" element={<SuggestionDetailPage />} />
            <Route path="/changes" element={<ChangesPage />} />
            <Route path="/changes/:id" element={<ChangeDetailPage />} />
            <Route path="/runs" element={<RunsPage />} />
            <Route path="/runs/:id" element={<RunDetailPage />} />
            <Route path="/investigations" element={<InvestigationsPage />} />
            <Route path="/investigations/:id" element={<InvestigationDetailPage />} />
            <Route path="/cheatsheet" element={<CheatsheetPage />} />
            <Route path="/settings" element={<SettingsPage username={username} />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </Suspense>
      </main>
    </div>
  );
}



function PausedBanner() {
  const [runs, setRuns] = useState<Run[]>([]);
  const [defaultExtra, setDefaultExtra] = useState<number>(1_000_000);

  const load = useCallback(async () => {
    try {
      const b = await api.banner();
      setRuns(b.paused_runs ?? []);
    } catch {
      // The banner is optional; keep the last state.
    }
  }, []);

  useEffect(() => {
    void load();
    api
      .settingsCached()
      .then((s) => setDefaultExtra(s.config.limits.memory_max_tokens))
      .catch(() => undefined);
    const onRefresh = () => void load();
    window.addEventListener(BANNER_REFRESH_EVENT, onRefresh);
    return () => window.removeEventListener(BANNER_REFRESH_EVENT, onRefresh);
  }, [load]);

  useInterval(load, 15_000);

  if (!runs.length) return null;
  return (
    <div className="banner-stack">
      {runs.map((r) => (
        <BannerRow key={r.id} run={r} defaultExtra={defaultExtra} onDone={load} />
      ))}
    </div>
  );
}

function BannerRow({ run, defaultExtra, onDone }: { run: Run; defaultExtra: number; onDone: () => void }) {
  const [extra, setExtra] = useState<number | null>(defaultExtra);
  const [touched, setTouched] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!touched) setExtra(defaultExtra);
  }, [defaultExtra, touched]);

  const go = async () => {
    if (!extra || extra <= 0) {
      setError('Enter a number of tokens above 0.');
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api.continueRun(run.id, Math.round(extra));
      onDone();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="banner">
      <span>
        Graph build <Link to={`/runs/${run.id}`}>#{run.id}</Link> paused at {fmtNum(run.tokens_used)} of{' '}
        {fmtNum(run.token_budget)} tokens. Continue with
      </span>
      <span className="banner-input">
        <NumField
          value={extra}
          min={1}
          step={100000}
          onChange={(v) => {
            setTouched(true);
            setExtra(v);
          }}
        />
      </span>
      <span>more tokens?</span>
      <button className="btn btn-primary btn-small" onClick={go} disabled={busy}>
        {busy ? 'Continuing…' : 'Continue'}
      </button>
      {error && <span className="text-bad">{error}</span>}
    </div>
  );
}
