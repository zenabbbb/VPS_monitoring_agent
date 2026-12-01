import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
import {
  api,
  DEFAULT_MONITOR,
  errorText,
  type Config,
  type McpTokenCreated,
  type SecretsSet,
  type SecretsUpdate,
  type VpsConfig,
} from '../api';
import {
  AccessModeChoice,
  Badge,
  ConfirmDialog,
  CopyButton,
  ErrorBox,
  Field,
  fmtTime,
  ListEditor,
  Loading,
  Modal,
  NumField,
  useLoad,
} from '../components/ui';

const THRESHOLD_LABELS: Record<string, string> = {
  read_only_min: 'Read command: only reads (at least)',
  read_harmful_max: 'Read command: could be harmful (at most)',
  risky_max: 'Risky or destructive (at most)',
  outside_scope_max: "Touches things outside the service's logging (at most)",
  code_changes_behavior_max: 'Code patch changes behavior (at most)',
  code_logs_sensitive_max: 'Code patch logs secrets or personal data (at most)',
};

export default function SettingsPage({ username }: { username: string }) {
  return (
    <div className="page">
      <div className="page-head">
        <h1>Settings</h1>
      </div>
      <nav className="tabs">
        <a href="#config">Config</a>
        <a href="#secrets">Secrets</a>
        <a href="#alertmanager">Alertmanager</a>
        <a href="#users">Users</a>
        <a href="#mcp">MCP tokens</a>
      </nav>
      <ConfigSection />
      <AlertmanagerSection />
      <UsersSection username={username} />
      <McpSection />
    </div>
  );
}

// ---- config + secrets -----------------------------------------------------

/** Fill in blocks an older backend may not send yet. */
function normalize(c: Config): Config {
  const out = structuredClone(c);
  out.monitor = { ...DEFAULT_MONITOR, ...(c.monitor ?? {}) };
  return out;
}

function ConfigSection() {
  const { data, error, loading, reload } = useLoad(() => api.settings(), []);
  const [cfg, setCfg] = useState<Config | null>(null);
  const [secretsSet, setSecretsSet] = useState<SecretsSet | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [confirmRw, setConfirmRw] = useState(false);

  useEffect(() => {
    if (data) {
      setCfg(normalize(data.config));
      setSecretsSet(data.secrets_set);
    }
  }, [data]);

  const update = (fn: (c: Config) => void) => {
    setSaved(false);
    setCfg((prev) => {
      if (!prev) return prev;
      const c = structuredClone(prev);
      fn(c);
      return c;
    });
  };

  const dirty = !!(cfg && data && JSON.stringify(cfg) !== JSON.stringify(normalize(data.config)));

  const doSave = async () => {
    if (!cfg) return;
    setSaving(true);
    setSaveError(null);
    try {
      const clean = structuredClone(cfg);
      clean.repo.extra_excludes = clean.repo.extra_excludes.map((x) => x.trim()).filter(Boolean);
      clean.ssh.extra_read_commands = clean.ssh.extra_read_commands.map((x) => x.trim()).filter(Boolean);
      clean.llm.base_url = clean.llm.base_url?.trim() || null;
      clean.monitor.model = clean.monitor.model?.trim() || null;
      clean.monitor.base_url = clean.monitor.base_url?.trim() || null;
      const s = await api.saveSettings(clean);
      setCfg(normalize(s.config));
      setSecretsSet(s.secrets_set);
      await reload();
      setSaved(true);
    } catch (e) {
      setSaveError(errorText(e));
    } finally {
      setSaving(false);
    }
  };

  const save = (e: FormEvent) => {
    e.preventDefault();
    if (cfg?.access_mode === 'read_write' && data?.config.access_mode !== 'read_write') setConfirmRw(true);
    else void doSave();
  };

  if (loading && !data) return <Loading />;
  if (error) return <ErrorBox error={error} onRetry={reload} />;
  if (!cfg) return null;

  const vpsNames = cfg.vps.map((v) => v.name).filter(Boolean);

  return (
    <>
      <form id="config" onSubmit={save} className="settings-form">
        <Card title="General">
          <Field label="Codebase path" htmlFor="cfg-code">
            <input id="cfg-code" className="mono" value={cfg.codebase_path} onChange={(e) => update((c) => (c.codebase_path = e.target.value))} />
          </Field>
          <Field label="Prometheus URL" htmlFor="cfg-prom">
            <input id="cfg-prom" className="mono" value={cfg.prometheus_url} onChange={(e) => update((c) => (c.prometheus_url = e.target.value))} />
          </Field>
        </Card>

        <Card title="Access mode">
          <AccessModeChoice value={cfg.access_mode} onChange={(m) => update((c) => (c.access_mode = m))} />
        </Card>

        <Card title="Servers">
          <p className="help">SSH keys are set in the Secrets section below. If you rename a server, set its key again.</p>
          {cfg.vps.map((v, i) => (
            <fieldset key={i} className="server-row">
              <legend>{v.name || `Server ${i + 1}`}</legend>
              <div className="grid-3">
                <Field label="Name">
                  <input value={v.name} onChange={(e) => update((c) => (c.vps[i].name = e.target.value))} />
                </Field>
                <Field label="IP">
                  <input className="mono" value={v.ip} onChange={(e) => update((c) => (c.vps[i].ip = e.target.value))} />
                </Field>
                <Field label="Port">
                  <NumField value={v.port} min={1} max={65535} onChange={(n) => update((c) => (c.vps[i].port = n ?? 22))} />
                </Field>
                <Field label="SSH user">
                  <input value={v.user} onChange={(e) => update((c) => (c.vps[i].user = e.target.value))} />
                </Field>
                <Field label="Notes">
                  <input value={v.notes ?? ''} onChange={(e) => update((c) => (c.vps[i].notes = e.target.value))} />
                </Field>
              </div>
              <Field
                label="App folders under /home (one per line)"
                help="Home folders are readable by the agents only where the app lives. vpsmon finds those folders by itself (programs listening on a port, supervisord and systemd services). Add any it can't find, e.g. /home/deploy/app."
              >
                <textarea
                  className="mono"
                  rows={2}
                  value={(v.app_folders ?? []).join('\n')}
                  onChange={(e) => update((c) => (c.vps[i].app_folders = e.target.value.split('\n')))}
                />
              </Field>
              <button type="button" className="btn btn-small" onClick={() => update((c) => c.vps.splice(i, 1))}>
                Remove server
              </button>
            </fieldset>
          ))}
          <button
            type="button"
            className="btn btn-small"
            onClick={() => update((c) => c.vps.push({ name: '', ip: '', port: 22, user: '', notes: '' } as VpsConfig))}
          >
            Add server
          </button>
        </Card>

        <Card title="LLM">
          <Field
            label="Model"
            help="Default openai/qwen/qwen3.8-27b with base URL https://openrouter.ai/api/v1 (OpenRouter). Others: anthropic/claude-opus-5-5, openai/gpt-5, ollama/qwen3."
            htmlFor="cfg-model"
          >
            <input id="cfg-model" className="mono" value={cfg.llm.model} onChange={(e) => update((c) => (c.llm.model = e.target.value))} />
          </Field>
          <Field label="Base URL (optional)" htmlFor="cfg-base">
            <input
              id="cfg-base"
              className="mono"
              value={cfg.llm.base_url ?? ''}
              onChange={(e) => update((c) => (c.llm.base_url = e.target.value || null))}
            />
          </Field>
          <Field label="Context window (optional)" help="Leave empty to use the model's default." htmlFor="cfg-ctx">
            <NumField id="cfg-ctx" value={cfg.llm.context_window} min={1} onChange={(n) => update((c) => (c.llm.context_window = n))} />
          </Field>
          <Field
            label="OpenRouter providers"
            help="Only used with OpenRouter: the providers that may serve the model, in order, separated by commas. Modal and River keep the agents' tool calls intact. Empty: OpenRouter picks."
            htmlFor="cfg-providers"
          >
            <input
              id="cfg-providers"
              className="mono"
              value={(cfg.llm.providers ?? []).join(', ')}
              onChange={(e) =>
                update((c) => (c.llm.providers = e.target.value.split(',').map((x) => x.trim()).filter(Boolean)))
              }
            />
          </Field>
          <label className="check">
            <input
              type="checkbox"
              checked={!!cfg.llm.allow_fallbacks}
              onChange={(e) => update((c) => (c.llm.allow_fallbacks = e.target.checked))}
            />{' '}
            Let OpenRouter use other providers when these are down (they may break tool calls)
          </label>
        </Card>

        <Card title="Investigations">
          <p className="help">The monitoring agent that looks into problems and writes reports.</p>
          <Field label="Model (optional)" help="Leave empty to use the same model as above." htmlFor="cfg-mon-model">
            <input
              id="cfg-mon-model"
              className="mono"
              value={cfg.monitor.model ?? ''}
              placeholder={cfg.llm.model}
              onChange={(e) => update((c) => (c.monitor.model = e.target.value || null))}
            />
          </Field>
          <Field label="Base URL (optional)" htmlFor="cfg-mon-base">
            <input
              id="cfg-mon-base"
              className="mono"
              value={cfg.monitor.base_url ?? ''}
              onChange={(e) => update((c) => (c.monitor.base_url = e.target.value || null))}
            />
          </Field>
          <div className="grid-2">
            <Field label="Context window (optional)" help="Leave empty to use the model's default." htmlFor="cfg-mon-ctx">
              <NumField
                id="cfg-mon-ctx"
                value={cfg.monitor.context_window}
                min={1}
                onChange={(n) => update((c) => (c.monitor.context_window = n))}
              />
            </Field>
            <Field label="Investigations at the same time" help="More start waiting in a queue." htmlFor="cfg-mon-par">
              <NumField
                id="cfg-mon-par"
                value={cfg.monitor.max_parallel}
                min={1}
                step={1}
                onChange={(n) => update((c) => (c.monitor.max_parallel = n ?? 1))}
              />
            </Field>
          </div>
          <p className="help">The key for this model is set in Secrets below.</p>
        </Card>

        <Card title="Limits">
          <div className="grid-2">
            <Field label="Max tokens per investigation">
              <NumField
                value={cfg.limits.investigation_max_tokens}
                min={1}
                step={1}
                onChange={(n) => update((c) => (c.limits.investigation_max_tokens = n ?? 0))}
              />
            </Field>
            <Field label="Max tokens for graph and summaries" help="Also the default for “continue” on a paused build.">
              <NumField
                value={cfg.limits.memory_max_tokens}
                min={1}
                step={1}
                onChange={(n) => update((c) => (c.limits.memory_max_tokens = n ?? 0))}
              />
            </Field>
          </div>
        </Card>

        <Card title="Jev">
          <label className="check">
            <input type="checkbox" checked={cfg.jev.enabled !== false}
              onChange={(e) => update((c) => (c.jev.enabled = e.target.checked))} /> Check commands with Jev (recommended)
          </label>
          {cfg.jev.enabled === false && (
            <p className="alert">Jev is off: server commands are checked by vpsmon's code only.</p>
          )}
          <p className="help">
            Jev checks every code-log patch and every server change. For read commands, vpsmon's own rules decide;
            Jev is asked only about programs those rules don't know (it may allow them) and commands allowed by your
            extra read patterns. It can never allow a command the rules refuse outright.
          </p>
          <label className="check">
            <input
              type="checkbox"
              checked={cfg.jev.check_all_reads ?? false}
              disabled={cfg.jev.enabled === false}
              onChange={(e) => update((c) => (c.jev.check_all_reads = e.target.checked))}
            />
            Also check every other read command with Jev (slower; more false alarms)
          </label>
          <Field label="Jev URL" htmlFor="cfg-jev">
            <input id="cfg-jev" className="mono" value={cfg.jev.url} onChange={(e) => update((c) => (c.jev.url = e.target.value))} />
          </Field>
          <p className="help">Scores go from 0 to 1. A change or patch passes only if every score is inside its limit.</p>
          <div className="grid-2">
            {Object.keys(cfg.jev.thresholds ?? {}).map((k) => (
              <Field key={k} label={THRESHOLD_LABELS[k] ?? k.replace(/_/g, ' ')}>
                <NumField
                  value={cfg.jev.thresholds[k]}
                  min={0}
                  max={1}
                  step="any"
                  onChange={(n) => update((c) => (c.jev.thresholds[k] = n ?? 0))}
                />
              </Field>
            ))}
            <Field label="Max attempts" help="How many times a blocked proposal may be retried.">
              <NumField value={cfg.jev.max_attempts} min={1} onChange={(n) => update((c) => (c.jev.max_attempts = n ?? 1))} />
            </Field>
          </div>
        </Card>

        <Card title="Code copy">
          <div className="grid-2">
            <Field label="Quiet minutes before copy">
              <NumField value={cfg.repo.quiet_minutes} min={0} onChange={(n) => update((c) => (c.repo.quiet_minutes = n ?? 0))} />
            </Field>
            <Field label="Max file size (KB)">
              <NumField value={cfg.repo.max_file_size_kb} min={1} onChange={(n) => update((c) => (c.repo.max_file_size_kb = n ?? 0))} />
            </Field>
          </div>
          <Field label="Folders to skip" help="node_modules, venv, dist, build, .git, caches and secret files are always skipped.">
            <ListEditor value={cfg.repo.extra_excludes} onChange={(v) => update((c) => (c.repo.extra_excludes = v))} placeholder="data/" />
          </Field>
        </Card>

        <Card title="SSH">
          <Field label="Command timeout (seconds)">
            <NumField value={cfg.ssh.command_timeout_s} min={1} onChange={(n) => update((c) => (c.ssh.command_timeout_s = n ?? 30))} />
          </Field>
          <Field
            label="Extra allowed read commands"
            help={
              <>
                Regexes matched against a whole simple command, e.g. <code>^redis-cli INFO$</code>. Keep them narrow:
                anything that matches can run.
              </>
            }
          >
            <ListEditor
              value={cfg.ssh.extra_read_commands}
              onChange={(v) => update((c) => (c.ssh.extra_read_commands = v))}
              placeholder="^redis-cli INFO$"
            />
          </Field>
        </Card>

        <Card title="Agent">
          <div className="grid-3">
            <Field label="Summarize when context is this full" help="0 to 1. 0.75 means 75%.">
              <NumField
                value={cfg.agent.compaction_threshold}
                min={0}
                max={1}
                step="any"
                onChange={(n) => update((c) => (c.agent.compaction_threshold = n ?? 0.75))}
              />
            </Field>
            <Field label="system.md max characters">
              <NumField value={cfg.agent.system_md_max_chars} min={1} onChange={(n) => update((c) => (c.agent.system_md_max_chars = n ?? 0))} />
            </Field>
            <Field label="Script timeout (seconds)">
              <NumField value={cfg.agent.script_timeout_s} min={1} onChange={(n) => update((c) => (c.agent.script_timeout_s = n ?? 60))} />
            </Field>
            <Field
              label="Show coverage every N turns"
              help="vpsmon shows the agent which services and code folders it has not mapped yet. 0 turns it off."
            >
              <NumField
                value={cfg.agent.coverage_every_turns ?? 5}
                min={0}
                onChange={(n) => update((c) => (c.agent.coverage_every_turns = n ?? 5))}
              />
            </Field>
          </div>
          <label className="check">
            <input
              type="checkbox"
              checked={cfg.agent.staged_builds ?? true}
              onChange={(e) => update((c) => (c.agent.staged_builds = e.target.checked))}
            />
            Build in stages: discovery, then one stage per service with a fresh conversation, then a wrap-up
            (recommended, especially for big systems and smaller models)
          </label>
        </Card>

        <div className="save-bar">
          <ErrorBox error={saveError} />
          <div className="row">
            {saved && !dirty && <span className="text-ok">Saved.</span>}
            {dirty && <span className="muted">Unsaved changes</span>}
            <button type="button" className="btn" disabled={!dirty || saving} onClick={() => data && setCfg(normalize(data.config))}>
              Discard
            </button>
            <button className="btn btn-primary" disabled={!dirty || saving}>
              {saving ? 'Saving…' : 'Save config'}
            </button>
          </div>
        </div>
      </form>

      {secretsSet && <SecretsSection secretsSet={secretsSet} vpsNames={vpsNames} onSaved={setSecretsSet} />}

      {confirmRw && (
        <ConfirmDialog
          title="Turn on read and write mode?"
          message={
            <p>
              The agent will apply config log changes on your servers by itself, with no human approval, when the command
              check and Jev both pass. The SSH users need sudo. Every change is logged and can be undone.
            </p>
          }
          confirmLabel="Save with read and write"
          danger
          onConfirm={async () => {
            setConfirmRw(false);
            await doSave();
          }}
          onCancel={() => setConfirmRw(false)}
        />
      )}
    </>
  );
}

function Card({ title, children, id }: { title: string; children: ReactNode; id?: string }) {
  return (
    <section className="card" id={id}>
      <h2>{title}</h2>
      {children}
    </section>
  );
}

function SetBadge({ set }: { set: boolean | undefined }) {
  return set ? <Badge tone="ok">set</Badge> : <Badge>not set</Badge>;
}

function SecretsSection({
  secretsSet,
  vpsNames,
  onSaved,
}: {
  secretsSet: SecretsSet;
  vpsNames: string[];
  onSaved: (s: SecretsSet) => void;
}) {
  const [llm, setLlm] = useState('');
  const [monLlm, setMonLlm] = useState('');
  const [brave, setBrave] = useState('');
  const [jev, setJev] = useState('');
  const [keys, setKeys] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [toDelete, setToDelete] = useState<{ label: string; body: SecretsUpdate } | null>(null);

  const allNames = [...new Set([...vpsNames, ...Object.keys(secretsSet.ssh_keys ?? {})])];

  const send = async (body: SecretsUpdate) => {
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      const r = await api.saveSecrets(body);
      onSaved(r.secrets_set);
      setSaved(true);
      return true;
    } catch (e) {
      setError(errorText(e));
      return false;
    } finally {
      setBusy(false);
    }
  };

  const save = async (e: FormEvent) => {
    e.preventDefault();
    const body: SecretsUpdate = {};
    if (llm.trim()) body.llm_api_key = llm.trim();
    if (monLlm.trim()) body.monitor_llm_api_key = monLlm.trim();
    if (brave.trim()) body.brave_api_key = brave.trim();
    if (jev.trim()) body.jev_token = jev.trim();
    const ssh: Record<string, string> = {};
    for (const [k, v] of Object.entries(keys)) if (v.trim()) ssh[k] = v.trim() + '\n';
    if (Object.keys(ssh).length) body.ssh_keys = ssh;
    if (!Object.keys(body).length) {
      setError('Nothing to save. Type a new value first.');
      return;
    }
    if (await send(body)) {
      setLlm('');
      setMonLlm('');
      setBrave('');
      setJev('');
      setKeys({});
    }
  };

  const delBtn = (label: string, body: SecretsUpdate, isSet: boolean | undefined) =>
    isSet ? (
      <button type="button" className="btn btn-small" onClick={() => setToDelete({ label, body })}>
        Delete
      </button>
    ) : null;

  return (
    <form id="secrets" className="card" onSubmit={save}>
      <h2>Secrets</h2>
      <p className="help">Stored encrypted. Values are never shown. Type a new value to replace one.</p>
      <SecretRow label="LLM API key" set={secretsSet.llm_api_key} del={delBtn('LLM API key', { llm_api_key: '' }, secretsSet.llm_api_key)}>
        <input type="password" autoComplete="off" value={llm} onChange={(e) => setLlm(e.target.value)} placeholder="New value" />
      </SecretRow>
      <SecretRow
        label="LLM key for investigations (optional)"
        set={secretsSet.monitor_llm_api_key}
        del={delBtn('LLM key for investigations', { monitor_llm_api_key: '' }, secretsSet.monitor_llm_api_key)}
      >
        <input
          type="password"
          autoComplete="off"
          value={monLlm}
          onChange={(e) => setMonLlm(e.target.value)}
          placeholder="Empty = use the LLM API key above"
        />
      </SecretRow>
      <SecretRow
        label="Brave Search API key"
        set={secretsSet.brave_api_key}
        del={delBtn('Brave Search API key', { brave_api_key: '' }, secretsSet.brave_api_key)}
      >
        <input type="password" autoComplete="off" value={brave} onChange={(e) => setBrave(e.target.value)} placeholder="New value" />
      </SecretRow>
      <SecretRow label="Jev token" set={secretsSet.jev_token} del={delBtn('Jev token', { jev_token: '' }, secretsSet.jev_token)}>
        <input type="password" autoComplete="off" value={jev} onChange={(e) => setJev(e.target.value)} placeholder="New value" />
      </SecretRow>
      <h3>SSH private keys</h3>
      {allNames.length === 0 && <p className="muted">No servers.</p>}
      {allNames.map((name) => (
        <SecretRow
          key={name}
          label={vpsNames.includes(name) ? name : `${name} (not in config)`}
          set={secretsSet.ssh_keys?.[name]}
          del={delBtn(`SSH key for ${name}`, { ssh_keys: { [name]: '' } }, secretsSet.ssh_keys?.[name])}
        >
          <textarea
            className="mono"
            rows={3}
            spellCheck={false}
            placeholder="-----BEGIN OPENSSH PRIVATE KEY-----"
            value={keys[name] ?? ''}
            onChange={(e) => setKeys((k) => ({ ...k, [name]: e.target.value }))}
          />
        </SecretRow>
      ))}
      <ErrorBox error={error} />
      <div className="row-end">
        {saved && <span className="text-ok">Saved.</span>}
        <button className="btn btn-primary" disabled={busy}>
          {busy ? 'Saving…' : 'Save secrets'}
        </button>
      </div>
      {toDelete && (
        <ConfirmDialog
          title={`Delete ${toDelete.label}?`}
          message={<p>The stored value is removed. Features that need it stop working until you set it again.</p>}
          confirmLabel="Delete"
          danger
          onConfirm={async () => {
            await send(toDelete.body);
            setToDelete(null);
          }}
          onCancel={() => setToDelete(null)}
        />
      )}
    </form>
  );
}

function SecretRow({ label, set, del, children }: { label: string; set: boolean | undefined; del: ReactNode; children: ReactNode }) {
  return (
    <div className="secret-row">
      <div className="secret-label">
        <strong>{label}</strong> <SetBadge set={set} /> {del}
      </div>
      {children}
    </div>
  );
}

// ---- alertmanager -------------------------------------------------------------

function alertmanagerYaml(url: string, token: string): string {
  return [
    'receivers:',
    '  - name: vpsmon',
    '    webhook_configs:',
    `      - url: ${url}`,
    '        http_config:',
    '          authorization:',
    `            credentials: ${token}`,
    '        send_resolved: true',
    '',
  ].join('\n');
}

function AlertmanagerSection() {
  const { data, error, loading, reload } = useLoad(() => api.alertmanagerInfo(), []);
  const [token, setToken] = useState<string | null>(null);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const url = `${location.origin}${data?.url || '/api/alertmanager'}`;
  const yaml = alertmanagerYaml(url, token ?? '<token>');

  const create = async () => {
    setBusy(true);
    setCreateError(null);
    try {
      const r = await api.createAlertmanagerToken();
      setToken(r.token);
      setConfirm(false);
      await reload();
    } catch (e) {
      setCreateError(errorText(e));
      setConfirm(false);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section id="alertmanager" className="card">
      <h2>Alertmanager</h2>
      <p className="help">
        Prometheus Alertmanager can start an investigation for each alert. Add the receiver below to your Alertmanager
        config.
      </p>
      <ErrorBox error={error} onRetry={reload} />
      {loading && !data && <Loading />}
      {data && (
        <div className="row wrap">
          <span>
            Token: {data.token_set ? <Badge tone="ok">set</Badge> : <Badge>not set</Badge>}
          </span>
          <button
            type="button"
            className="btn btn-small btn-primary"
            disabled={busy}
            onClick={() => (data.token_set ? setConfirm(true) : void create())}
          >
            {busy ? 'Creating…' : 'Create new token'}
          </button>
        </div>
      )}
      <ErrorBox error={createError} />
      {token && (
        <>
          <p>Copy the token now. It is shown only once.</p>
          <div className="copy-row">
            <code className="token">{token}</code>
            <CopyButton text={token} />
          </div>
        </>
      )}
      <h3>Alertmanager config</h3>
      {!token && (
        <p className="help">
          Put your token in place of <code>&lt;token&gt;</code>. Create a new one if you lost it.
        </p>
      )}
      <pre className="code small">{yaml}</pre>
      <CopyButton text={yaml} label="Copy config" />
      {confirm && (
        <ConfirmDialog
          title="Create a new token?"
          message={<p>The old token stops working right away. Update your Alertmanager config with the new one.</p>}
          confirmLabel="Create new token"
          danger
          onConfirm={create}
          onCancel={() => setConfirm(false)}
        />
      )}
    </section>
  );
}

// ---- users ----------------------------------------------------------------

function UsersSection({ username }: { username: string }) {
  const { data, error, loading, reload } = useLoad(() => api.users(), []);
  const [newName, setNewName] = useState('');
  const [newPass, setNewPass] = useState('');
  const [addError, setAddError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [deleting, setDeleting] = useState<{ id: number; username: string } | null>(null);
  const [pwFor, setPwFor] = useState<{ id: number; username: string } | null>(null);

  const add = async (e: FormEvent) => {
    e.preventDefault();
    if (newPass.length < 10) {
      setAddError('The password needs at least 10 characters.');
      return;
    }
    setBusy(true);
    setAddError(null);
    try {
      await api.addUser(newName.trim(), newPass);
      setNewName('');
      setNewPass('');
      await reload();
    } catch (err) {
      setAddError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section id="users" className="card">
      <h2>Users</h2>
      <p className="help">All users have the same rights.</p>
      <ErrorBox error={error} onRetry={reload} />
      {loading && !data && <Loading />}
      {data && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Username</th>
                <th>Created</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {data.map((u) => (
                <tr key={u.id}>
                  <td>
                    {u.username} {u.username === username && <span className="muted">(you)</span>}
                  </td>
                  <td className="nowrap">{fmtTime(u.created_at)}</td>
                  <td className="nowrap">
                    <div className="row">
                      <button className="btn btn-small" onClick={() => setPwFor(u)}>
                        Change password
                      </button>
                      <button
                        className="btn btn-small btn-danger"
                        disabled={u.username === username}
                        title={u.username === username ? 'You cannot delete yourself' : undefined}
                        onClick={() => setDeleting(u)}
                      >
                        Delete
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <form className="inline-form" onSubmit={add}>
        <h3>Add user</h3>
        <div className="grid-3">
          <Field label="Username">
            <input value={newName} autoComplete="off" onChange={(e) => setNewName(e.target.value)} />
          </Field>
          <Field label="Password" help="At least 10 characters.">
            <input type="password" autoComplete="new-password" value={newPass} onChange={(e) => setNewPass(e.target.value)} />
          </Field>
          <div className="field field-end">
            <button className="btn btn-primary" disabled={busy || !newName.trim() || !newPass}>
              Add user
            </button>
          </div>
        </div>
        <ErrorBox error={addError} />
      </form>
      {deleting && (
        <ConfirmDialog
          title={`Delete user ${deleting.username}?`}
          message={<p>They can no longer log in.</p>}
          confirmLabel="Delete user"
          danger
          onConfirm={async () => {
            await api.deleteUser(deleting.id);
            setDeleting(null);
            await reload();
          }}
          onCancel={() => setDeleting(null)}
        />
      )}
      {pwFor && <PasswordDialog user={pwFor} onClose={() => setPwFor(null)} />}
    </section>
  );
}

function PasswordDialog({ user, onClose }: { user: { id: number; username: string }; onClose: () => void }) {
  const [pw, setPw] = useState('');
  const [pw2, setPw2] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (pw.length < 10) return setError('The password needs at least 10 characters.');
    if (pw !== pw2) return setError('The two passwords do not match.');
    setBusy(true);
    setError(null);
    try {
      await api.setPassword(user.id, pw);
      setDone(true);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title={`New password for ${user.username}`} onClose={onClose}>
      {done ? (
        <>
          <p className="text-ok">Password changed.</p>
          <div className="row-end">
            <button className="btn btn-primary" onClick={onClose}>
              Close
            </button>
          </div>
        </>
      ) : (
        <form onSubmit={submit}>
          <Field label="New password" help="At least 10 characters.">
            <input type="password" autoComplete="new-password" value={pw} onChange={(e) => setPw(e.target.value)} autoFocus />
          </Field>
          <Field label="New password again">
            <input type="password" autoComplete="new-password" value={pw2} onChange={(e) => setPw2(e.target.value)} />
          </Field>
          <ErrorBox error={error} />
          <div className="row-end">
            <button type="button" className="btn" onClick={onClose} disabled={busy}>
              Cancel
            </button>
            <button className="btn btn-primary" disabled={busy}>
              {busy ? 'Saving…' : 'Change password'}
            </button>
          </div>
        </form>
      )}
    </Modal>
  );
}

// ---- MCP tokens -------------------------------------------------------------

function McpSection() {
  const { data, error, loading, reload } = useLoad(() => api.mcpTokens(), []);
  const [name, setName] = useState('');
  const [canApprove, setCanApprove] = useState(false);
  const [busy, setBusy] = useState(false);
  const [addError, setAddError] = useState<string | null>(null);
  const [created, setCreated] = useState<McpTokenCreated | null>(null);
  const [deleting, setDeleting] = useState<{ id: number; name: string } | null>(null);
  const mcpUrl = `${location.origin}/mcp`;

  const create = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setAddError(null);
    try {
      const t = await api.createMcpToken(name.trim(), canApprove);
      setCreated(t);
      setName('');
      setCanApprove(false);
      await reload();
    } catch (err) {
      setAddError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section id="mcp" className="card">
      <h2>MCP tokens</h2>
      <p className="help">
        Agents connect to <code>{mcpUrl}</code> with the header <code>Authorization: Bearer &lt;token&gt;</code>.
      </p>
      <ErrorBox error={error} onRetry={reload} />
      {loading && !data && <Loading />}
      {data && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Name</th>
                <th>Can approve continuing</th>
                <th>Created</th>
                <th>Last used</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {data.length === 0 && (
                <tr>
                  <td colSpan={5} className="muted">
                    No tokens.
                  </td>
                </tr>
              )}
              {data.map((t) => (
                <tr key={t.id}>
                  <td>{t.name}</td>
                  <td>{t.can_approve_continue ? <Badge tone="warn">yes</Badge> : 'no'}</td>
                  <td className="nowrap">{fmtTime(t.created_at)}</td>
                  <td className="nowrap">{t.last_used_at ? fmtTime(t.last_used_at) : 'never'}</td>
                  <td>
                    <button className="btn btn-small btn-danger" onClick={() => setDeleting(t)}>
                      Delete
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <form className="inline-form" onSubmit={create}>
        <h3>New token</h3>
        <Field label="Name" help="Something to recognize it by, e.g. alice laptop.">
          <input value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        <label className="check">
          <input type="checkbox" checked={canApprove} onChange={(e) => setCanApprove(e.target.checked)} />
          Can approve continuing paused builds
        </label>
        <p className="help">This lets the agent using this token spend more tokens on graph builds without asking you.</p>
        <ErrorBox error={addError} />
        <button className="btn btn-primary" disabled={busy || !name.trim()}>
          {busy ? 'Creating…' : 'Create token'}
        </button>
      </form>
      {created && (
        <Modal title="Token created" onClose={() => setCreated(null)}>
          <p>Copy it now. It is shown only once.</p>
          <div className="copy-row">
            <code className="token">{created.token}</code>
            <CopyButton text={created.token} />
          </div>
          <p>MCP URL:</p>
          <div className="copy-row">
            <code className="token">{mcpUrl}</code>
            <CopyButton text={mcpUrl} />
          </div>
          <p className="help">
            Send the header <code>Authorization: Bearer {created.token.slice(0, 8)}…</code>
          </p>
          <div className="row-end">
            <button className="btn btn-primary" onClick={() => setCreated(null)}>
              Done
            </button>
          </div>
        </Modal>
      )}
      {deleting && (
        <ConfirmDialog
          title={`Delete token ${deleting.name}?`}
          message={<p>Agents using it lose access right away.</p>}
          confirmLabel="Delete token"
          danger
          onConfirm={async () => {
            await api.deleteMcpToken(deleting.id);
            setDeleting(null);
            await reload();
          }}
          onCancel={() => setDeleting(null)}
        />
      )}
    </section>
  );
}
