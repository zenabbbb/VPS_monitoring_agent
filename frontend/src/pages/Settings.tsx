import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
import {
  api,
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
  matches_explanation_min: 'Does only what the explanation says (at least)',
  risky_max: 'Risky or destructive (at most)',
  outside_scope_max: "Touches things outside the service's logging (at most)",
  code_only_logging_min: 'Code patch only adds logging (at least)',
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
        <a href="#users">Users</a>
        <a href="#mcp">MCP tokens</a>
      </nav>
      <ConfigSection />
      <UsersSection username={username} />
      <McpSection />
    </div>
  );
}

// ---- config + secrets -----------------------------------------------------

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
      setCfg(structuredClone(data.config));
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

  const dirty = !!(cfg && data && JSON.stringify(cfg) !== JSON.stringify(data.config));

  const doSave = async () => {
    if (!cfg) return;
    setSaving(true);
    setSaveError(null);
    try {
      const clean = structuredClone(cfg);
      clean.repo.extra_excludes = clean.repo.extra_excludes.map((x) => x.trim()).filter(Boolean);
      clean.ssh.extra_read_commands = clean.ssh.extra_read_commands.map((x) => x.trim()).filter(Boolean);
      clean.llm.base_url = clean.llm.base_url?.trim() || null;
      const s = await api.saveSettings(clean);
      setCfg(structuredClone(s.config));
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
          <Field label="Model" help="For example anthropic/claude-opus-5-5, openai/gpt-5, ollama/qwen3." htmlFor="cfg-model">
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
        </Card>

        <Card title="Limits">
          <div className="grid-2">
            <Field label="Max tokens per investigation">
              <NumField
                value={cfg.limits.investigation_max_tokens}
                min={1}
                step={100000}
                onChange={(n) => update((c) => (c.limits.investigation_max_tokens = n ?? 0))}
              />
            </Field>
            <Field label="Max tokens for graph and summaries" help="Also the default for “continue” on a paused build.">
              <NumField
                value={cfg.limits.memory_max_tokens}
                min={1}
                step={100000}
                onChange={(n) => update((c) => (c.limits.memory_max_tokens = n ?? 0))}
              />
            </Field>
          </div>
        </Card>

        <Card title="Jev">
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
                  step={0.01}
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
                step={0.05}
                onChange={(n) => update((c) => (c.agent.compaction_threshold = n ?? 0.75))}
              />
            </Field>
            <Field label="system.md max characters">
              <NumField value={cfg.agent.system_md_max_chars} min={1} onChange={(n) => update((c) => (c.agent.system_md_max_chars = n ?? 0))} />
            </Field>
            <Field label="Script timeout (seconds)">
              <NumField value={cfg.agent.script_timeout_s} min={1} onChange={(n) => update((c) => (c.agent.script_timeout_s = n ?? 60))} />
            </Field>
          </div>
        </Card>

        <div className="save-bar">
          <ErrorBox error={saveError} />
          <div className="row">
            {saved && !dirty && <span className="text-ok">Saved.</span>}
            {dirty && <span className="muted">Unsaved changes</span>}
            <button type="button" className="btn" disabled={!dirty || saving} onClick={() => data && setCfg(structuredClone(data.config))}>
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
