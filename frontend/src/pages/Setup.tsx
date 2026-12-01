import { useState, type ReactNode } from 'react';
import { api, errorText, type AccessMode, type SetupPayload } from '../api';
import {
  ACCESS_TEXT,
  AccessModeChoice,
  ErrorBox,
  Field,
  fmtNum,
  ListEditor,
  NumField,
  TestResultView,
  type TestState,
} from '../components/ui';

interface ServerRow {
  key: number;
  name: string;
  ip: string;
  port: number | null;
  user: string;
  private_key: string;
  notes: string;
  test: TestState | null;
}

let rowKey = 1;
const newRow = (): ServerRow => ({
  key: rowKey++,
  name: '',
  ip: '',
  port: 22,
  user: '',
  private_key: '',
  notes: '',
  test: null,
});

const STEPS = [
  'Admin account',
  'Codebase',
  'Servers',
  'LLM',
  'Limits',
  'Prometheus',
  'Brave Search',
  'Jev',
  'Folders to skip',
  'Read commands',
  'Access mode',
  'Review',
] as const;

const OPENROUTER_URL = 'https://openrouter.ai/api/v1';
const DEFAULT_MODEL = 'openai/qwen/qwen3.8-27b';
const MODEL_EXAMPLES: { model: string; base: string }[] = [
  { model: DEFAULT_MODEL, base: OPENROUTER_URL },
  { model: 'anthropic/claude-opus-5-5', base: '' },
  { model: 'openai/gpt-5', base: '' },
  { model: 'ollama/qwen3', base: 'http://localhost:11434' },
];

function badRegex(s: string): string | null {
  try {
    new RegExp(s);
    return null;
  } catch (e) {
    return errorText(e);
  }
}

export default function SetupWizard({ onDone }: { onDone: () => void }) {
  const [step, setStep] = useState(0);
  const [maxStep, setMaxStep] = useState(0);
  const [stepError, setStepError] = useState<string | null>(null);

  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [password2, setPassword2] = useState('');
  const [codebase, setCodebase] = useState('');
  const [servers, setServers] = useState<ServerRow[]>([newRow()]);
  const [model, setModel] = useState(DEFAULT_MODEL);
  const [llmKey, setLlmKey] = useState('');
  const [llmBase, setLlmBase] = useState(OPENROUTER_URL);
  const [llmTest, setLlmTest] = useState<TestState | null>(null);
  const [monModel, setMonModel] = useState('');
  const [monKey, setMonKey] = useState('');
  const [monBase, setMonBase] = useState('');
  const [monTest, setMonTest] = useState<TestState | null>(null);
  const [monParallel, setMonParallel] = useState<number | null>(1);
  const [invMax, setInvMax] = useState<number | null>(2_000_000);
  const [memMax, setMemMax] = useState<number | null>(3_000_000);
  const [promUrl, setPromUrl] = useState('');
  const [promTest, setPromTest] = useState<TestState | null>(null);
  const [braveKey, setBraveKey] = useState('');
  const [jevUrl, setJevUrl] = useState('');
  const [jevOn, setJevOn] = useState(true);
  const [jevToken, setJevToken] = useState('');
  const [jevTest, setJevTest] = useState<TestState | null>(null);
  const [codeTest, setCodeTest] = useState<TestState | null>(null);
  const [excludes, setExcludes] = useState<string[]>([]);
  const [readCmds, setReadCmds] = useState<string[]>([]);
  const [mode, setMode] = useState<AccessMode | null>(null);
  const [rwAck, setRwAck] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);

  const updateRow = (key: number, patch: Partial<ServerRow>) =>
    setServers((rows) => rows.map((r) => (r.key === key ? { ...r, ...patch } : r)));

  async function runTest(set: (t: TestState) => void, fn: () => Promise<import('../api').TestResult>) {
    set({ busy: true });
    try {
      set({ busy: false, result: await fn() });
    } catch (e) {
      set({ busy: false, error: errorText(e) });
    }
  }

  function validate(i: number): string | null {
    switch (STEPS[i]) {
      case 'Admin account':
        if (!username.trim()) return 'Enter a username.';
        if (password.length < 10) return 'The password needs at least 10 characters.';
        if (password !== password2) return 'The two passwords do not match.';
        return null;
      case 'Codebase':
        if (!codebase.trim().startsWith('/')) return 'Enter the full path, starting with /.';
        return null;
      case 'Servers': {
        if (!servers.length) return 'Add at least one server.';
        const names = new Set<string>();
        for (const [n, s] of servers.entries()) {
          const label = s.name.trim() || `row ${n + 1}`;
          if (!s.name.trim()) return `Server ${n + 1}: enter a name.`;
          if (names.has(s.name.trim())) return `Two servers are named "${s.name.trim()}". Names must be unique.`;
          names.add(s.name.trim());
          if (!s.ip.trim()) return `${label}: enter the IP.`;
          if (!s.port || s.port < 1 || s.port > 65535 || !Number.isInteger(s.port)) return `${label}: port must be 1-65535.`;
          if (!s.user.trim()) return `${label}: enter the SSH user.`;
          if (!s.private_key.trim()) return `${label}: paste the private key.`;
        }
        return null;
      }
      case 'LLM':
        if (!model.trim()) return 'Enter a model.';
        if (!model.includes('/')) return `Use the form provider/model, for example ${DEFAULT_MODEL}.`;
        if (monModel.trim() && !monModel.includes('/'))
          return 'Model for investigations: use the form provider/model, or leave it empty.';
        return null;
      case 'Limits':
        if (!invMax || invMax <= 0 || !Number.isInteger(invMax)) return 'Investigation max tokens must be a whole number above 0.';
        if (!memMax || memMax <= 0 || !Number.isInteger(memMax)) return 'Memory and graph max tokens must be a whole number above 0.';
        if (!monParallel || monParallel < 1 || !Number.isInteger(monParallel))
          return 'Investigations at the same time must be a whole number, 1 or more.';
        return null;
      case 'Prometheus':
        if (!/^https?:\/\/\S+$/.test(promUrl.trim())) return 'Enter the Prometheus URL, starting with http:// or https://.';
        return null;
      case 'Jev':
        if (!jevOn) return null;
        if (!jevUrl.trim()) return 'Jev is on, so it needs a URL. Turn Jev off if you do not want it.';
        if (!/^https?:\/\/\S+$/.test(jevUrl.trim())) return 'The Jev URL must start with http:// or https://.';
        return null;
      case 'Read commands':
        for (const r of readCmds.filter((x) => x.trim())) {
          const bad = badRegex(r);
          if (bad) return `Not a valid regex: ${r} (${bad})`;
        }
        return null;
      case 'Access mode':
        if (!mode) return 'Pick an access mode.';
        if (mode === 'read_write' && !rwAck) return 'Tick the box to confirm you understand read and write mode.';
        return null;
      default:
        return null;
    }
  }

  const goTo = (i: number) => {
    // Allow jumping back, or forward only through valid steps.
    if (i > step) {
      for (let s = step; s < i; s++) {
        const err = validate(s);
        if (err) {
          setStep(s);
          setStepError(err);
          return;
        }
      }
    }
    setStepError(null);
    setStep(i);
    setMaxStep((m) => Math.max(m, i));
    window.scrollTo(0, 0);
  };

  const submit = async () => {
    for (let s = 0; s < STEPS.length - 1; s++) {
      const err = validate(s);
      if (err) {
        setStep(s);
        setStepError(err);
        return;
      }
    }
    const sshKeys: Record<string, string> = {};
    for (const s of servers) sshKeys[s.name.trim()] = s.private_key.trim() + '\n';
    const payload: SetupPayload = {
      admin: { username: username.trim(), password },
      config: {
        codebase_path: codebase.trim(),
        access_mode: mode!,
        vps: servers.map((s) => ({
          name: s.name.trim(),
          ip: s.ip.trim(),
          port: s.port ?? 22,
          user: s.user.trim(),
          notes: s.notes.trim(),
        })),
        llm: { model: model.trim(), base_url: llmBase.trim() || null, context_window: null },
        limits: { investigation_max_tokens: invMax!, memory_max_tokens: memMax! },
        prometheus_url: promUrl.trim(),
        jev: { enabled: jevOn, url: jevOn ? jevUrl.trim() : null },
        repo: { extra_excludes: excludes.map((x) => x.trim()).filter(Boolean) },
        ssh: { extra_read_commands: readCmds.map((x) => x.trim()).filter(Boolean) },
      },
      secrets: { ssh_keys: sshKeys },
    };
    if (llmKey.trim()) payload.secrets.llm_api_key = llmKey.trim();
    if (monKey.trim()) payload.secrets.monitor_llm_api_key = monKey.trim();
    // Send the monitor block only when something differs from the defaults.
    if (monModel.trim() || monBase.trim() || (monParallel ?? 1) !== 1) {
      payload.config.monitor = {
        model: monModel.trim() || null,
        base_url: monBase.trim() || null,
        context_window: null,
        max_parallel: monParallel ?? 1,
      };
    }
    if (braveKey.trim()) payload.secrets.brave_api_key = braveKey.trim();
    if (jevToken.trim()) payload.secrets.jev_token = jevToken.trim();

    setSubmitting(true);
    setSubmitError(null);
    try {
      await api.setup(payload);
      onDone();
    } catch (e) {
      setSubmitError(errorText(e));
      setSubmitting(false);
    }
  };

  let body: ReactNode;
  switch (STEPS[step]) {
    case 'Admin account':
      body = (
        <>
          <p>Create the first login. You can add more users later. All users have the same rights.</p>
          <Field label="Username" htmlFor="s-user">
            <input id="s-user" autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} />
          </Field>
          <Field label="Password" help="At least 10 characters." htmlFor="s-pass">
            <input id="s-pass" type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} />
          </Field>
          <Field label="Password again" htmlFor="s-pass2">
            <input id="s-pass2" type="password" autoComplete="new-password" value={password2} onChange={(e) => setPassword2(e.target.value)} />
          </Field>
        </>
      );
      break;
    case 'Codebase':
      body = (
        <>
          <p>The folder on this server that holds your app's code. It is copied into a local git repo and never changed.</p>
          <Field label="Codebase path" htmlFor="s-code">
            <input id="s-code" className="mono" placeholder="/srv/app" value={codebase} onChange={(e) => setCodebase(e.target.value)} />
          </Field>
          <div className="row">
            <button
              type="button"
              className="btn btn-small"
              disabled={!codebase.trim() || codeTest?.busy}
              onClick={() => runTest(setCodeTest, () => api.testCodebase(codebase.trim()))}
            >
              Check
            </button>
            {codeTest && <TestResultView result={codeTest} />}
          </div>
        </>
      );
      break;
    case 'Servers':
      body = (
        <>
          <p>
            The servers to watch. Each needs an SSH user and a private key. Keys are stored encrypted, not in the config
            file.
          </p>
          {servers.map((s, n) => (
            <fieldset key={s.key} className="server-row">
              <legend>Server {n + 1}</legend>
              <div className="grid-3">
                <Field label="Name">
                  <input value={s.name} placeholder="vps-1" onChange={(e) => updateRow(s.key, { name: e.target.value })} />
                </Field>
                <Field label="IP">
                  <input className="mono" value={s.ip} placeholder="1.2.3.4" onChange={(e) => updateRow(s.key, { ip: e.target.value })} />
                </Field>
                <Field label="Port">
                  <NumField value={s.port} min={1} max={65535} onChange={(v) => updateRow(s.key, { port: v })} />
                </Field>
                <Field label="SSH user">
                  <input value={s.user} placeholder="monitor" onChange={(e) => updateRow(s.key, { user: e.target.value })} />
                </Field>
                <Field label="Notes">
                  <input value={s.notes} placeholder="db server" onChange={(e) => updateRow(s.key, { notes: e.target.value })} />
                </Field>
              </div>
              <Field label="Private key">
                <textarea
                  className="mono"
                  rows={5}
                  spellCheck={false}
                  placeholder="-----BEGIN OPENSSH PRIVATE KEY-----"
                  value={s.private_key}
                  onChange={(e) => updateRow(s.key, { private_key: e.target.value })}
                />
              </Field>
              <div className="row">
                <button
                  type="button"
                  className="btn btn-small"
                  disabled={!s.ip.trim() || !s.user.trim() || !s.private_key.trim() || s.test?.busy}
                  onClick={() =>
                    runTest(
                      (t) => updateRow(s.key, { test: t }),
                      () => api.testSsh({ ip: s.ip.trim(), port: s.port ?? 22, user: s.user.trim(), private_key: s.private_key.trim() + '\n' }),
                    )
                  }
                >
                  Test connection
                </button>
                {servers.length > 1 && (
                  <button type="button" className="btn btn-small" onClick={() => setServers((r) => r.filter((x) => x.key !== s.key))}>
                    Remove server
                  </button>
                )}
              </div>
              {s.test && (
                <div className="test-result">
                  <TestResultView result={s.test} />
                  {s.test.result?.ok && s.test.result.docker_access === false && (
                    <p className="help">
                      If this server runs Docker, add the sudoers rule from the setup docs so the agent can run docker ps,
                      inspect and logs.
                    </p>
                  )}
                </div>
              )}
            </fieldset>
          ))}
          <button type="button" className="btn" onClick={() => setServers((r) => [...r, newRow()])}>
            Add server
          </button>
        </>
      );
      break;
    case 'LLM':
      body = (
        <>
          <p>
            The model the agents use. The default is Qwen3.8 27B through OpenRouter: put your OpenRouter API key below.
            Any model that LiteLLM supports works.
          </p>
          <Field
            label="Model"
            htmlFor="s-model"
            help={
              <>
                Examples:{' '}
                {MODEL_EXAMPLES.map((m, i) => (
                  <span key={m.model}>
                    {i > 0 && ', '}
                    <button
                      type="button"
                      className="link-btn mono"
                      onClick={() => {
                        setModel(m.model);
                        setLlmBase(m.base);
                      }}
                    >
                      {m.model}
                    </button>
                  </span>
                ))}
              </>
            }
          >
            <input id="s-model" className="mono" value={model} placeholder={DEFAULT_MODEL} onChange={(e) => setModel(e.target.value)} />
          </Field>
          <Field label="API key" help="Leave empty for local models that need no key." htmlFor="s-llmkey">
            <input id="s-llmkey" type="password" autoComplete="off" value={llmKey} onChange={(e) => setLlmKey(e.target.value)} />
          </Field>
          <Field
            label="Base URL (optional)"
            help={`${OPENROUTER_URL} for OpenRouter (the default). Empty for providers LiteLLM reaches directly; your own address for self-hosted models.`}
            htmlFor="s-llmbase"
          >
            <input id="s-llmbase" className="mono" value={llmBase} onChange={(e) => setLlmBase(e.target.value)} />
          </Field>
          <div className="row">
            <button
              type="button"
              className="btn btn-small"
              disabled={!model.trim() || llmTest?.busy}
              onClick={() => runTest(setLlmTest, () => api.testLlm(model.trim(), llmKey.trim(), llmBase.trim() || null))}
            >
              Test
            </button>
            {llmTest && <TestResultView result={llmTest} />}
          </div>
          <h3>Investigations (optional)</h3>
          <p className="help">
            The monitoring agent looks into problems and writes reports. It can use a different model. Leave these empty
            to use the model and key above.
          </p>
          <Field label="Model for investigations" htmlFor="s-monmodel">
            <input
              id="s-monmodel"
              className="mono"
              value={monModel}
              placeholder={model.trim() || 'same as above'}
              onChange={(e) => setMonModel(e.target.value)}
            />
          </Field>
          <Field label="API key for investigations" help="Empty = use the key above." htmlFor="s-monkey">
            <input id="s-monkey" type="password" autoComplete="off" value={monKey} onChange={(e) => setMonKey(e.target.value)} />
          </Field>
          <Field label="Base URL for investigations (optional)" htmlFor="s-monbase">
            <input id="s-monbase" className="mono" value={monBase} onChange={(e) => setMonBase(e.target.value)} />
          </Field>
          {monModel.trim() && (
            <div className="row">
              <button
                type="button"
                className="btn btn-small"
                disabled={monTest?.busy}
                onClick={() =>
                  runTest(setMonTest, () =>
                    api.testLlm(monModel.trim(), monKey.trim() || llmKey.trim(), monBase.trim() || null),
                  )
                }
              >
                Test
              </button>
              {monTest && <TestResultView result={monTest} />}
            </div>
          )}
        </>
      );
      break;
    case 'Limits':
      body = (
        <>
          <p>Token limits stop the agent from spending too much.</p>
          <Field label="Max tokens per investigation" htmlFor="s-inv">
            <NumField id="s-inv" value={invMax} min={1} step={1} onChange={setInvMax} />
          </Field>
          <Field
            label="Max tokens for graph and summaries"
            help="When a graph build reaches this, it pauses and asks you whether to continue."
            htmlFor="s-mem"
          >
            <NumField id="s-mem" value={memMax} min={1} step={1} onChange={setMemMax} />
          </Field>
          <Field
            label="Investigations at the same time"
            help="More investigations wait in a queue until one finishes."
            htmlFor="s-monpar"
          >
            <NumField id="s-monpar" value={monParallel} min={1} step={1} onChange={setMonParallel} />
          </Field>
        </>
      );
      break;
    case 'Prometheus':
      body = (
        <>
          <p>Required. The agent reads server and service health from Prometheus.</p>
          <Field label="Prometheus URL" htmlFor="s-prom">
            <input id="s-prom" className="mono" placeholder="http://10.0.0.5:9090" value={promUrl} onChange={(e) => setPromUrl(e.target.value)} />
          </Field>
          <div className="row">
            <button
              type="button"
              className="btn btn-small"
              disabled={!promUrl.trim() || promTest?.busy}
              onClick={() => runTest(setPromTest, () => api.testPrometheus(promUrl.trim()))}
            >
              Test
            </button>
            {promTest && <TestResultView result={promTest} />}
          </div>
        </>
      );
      break;
    case 'Brave Search':
      body = (
        <>
          <p>The agent uses web search to find default config files, so it can tell which log settings you changed.</p>
          <Field label="Brave Search API key" htmlFor="s-brave">
            <input id="s-brave" type="password" autoComplete="off" value={braveKey} onChange={(e) => setBraveKey(e.target.value)} />
          </Field>
        </>
      );
      break;
    case 'Jev':
      body = (
        <>
          <p>
            Jev is a second safety check. When it is on, every command the agent wants to run on a server (reads and
            changes) and every code patch must get Jev's OK, on top of vpsmon's own code checks.
          </p>
          <label className="check">
            <input type="checkbox" checked={jevOn} onChange={(e) => setJevOn(e.target.checked)} /> Check commands with Jev
            (recommended)
          </label>
          {!jevOn && (
            <p className="alert">
              Without Jev, commands are checked by vpsmon's code only (allowlist, command parser, dry run, backup,
              test and automatic restore). In read and write mode, config changes are still applied automatically.
            </p>
          )}
          {jevOn && (<>
          <Field label="Jev URL" htmlFor="s-jev">
            <input id="s-jev" className="mono" placeholder="http://gpu:3000" value={jevUrl} onChange={(e) => setJevUrl(e.target.value)} />
          </Field>
          <Field label="Jev token" htmlFor="s-jevtok">
            <input id="s-jevtok" type="password" autoComplete="off" value={jevToken} onChange={(e) => setJevToken(e.target.value)} />
          </Field>
          <div className="row">
            <button
              type="button"
              className="btn btn-small"
              disabled={!jevUrl.trim() || jevTest?.busy}
              onClick={() => runTest(setJevTest, () => api.testJev(jevUrl.trim(), jevToken.trim()))}
            >
              Test
            </button>
            {jevTest && <TestResultView result={jevTest} />}
          </div>
          </>)}
        </>
      );
      break;
    case 'Folders to skip':
      body = (
        <>
          <p>
            Folders in the codebase that should not be copied, for example <code>data/</code>. These are always skipped:
            node_modules, venv, dist, build, .git, caches, and secret files like .env and *.pem.
          </p>
          <ListEditor value={excludes} onChange={setExcludes} placeholder="data/" addLabel="Add folder" />
        </>
      );
      break;
    case 'Read commands':
      body = (
        <>
          <p>
            In read-only mode the agent can only run a built-in list of read commands on your servers. Add more here.
            Each entry is a regex that must match the whole command, for example <code>^redis-cli INFO$</code>. Keep them
            narrow: anything that matches can run.
          </p>
          <ListEditor value={readCmds} onChange={setReadCmds} placeholder="^redis-cli INFO$" addLabel="Add command" />
        </>
      );
      break;
    case 'Access mode':
      body = (
        <>
          <p>One setting for all servers. You can change it later in Settings.</p>
          <AccessModeChoice
            value={mode}
            onChange={(m) => {
              setMode(m);
              setRwAck(false);
            }}
          />
          {mode === 'read_write' && (
            <label className="check">
              <input type="checkbox" checked={rwAck} onChange={(e) => setRwAck(e.target.checked)} />I understand that changes
              will run on my servers without my approval.
            </label>
          )}
        </>
      );
      break;
    case 'Review':
      body = (
        <>
          <p>Check everything, then finish setup.</p>
          <dl className="kv">
            <ReviewRow label="Admin" value={username} onEdit={() => goTo(0)} />
            <ReviewRow label="Codebase path" value={<code>{codebase}</code>} onEdit={() => goTo(1)} />
            <ReviewRow
              label="Servers"
              value={
                <ul className="plain-list">
                  {servers.map((s) => (
                    <li key={s.key}>
                      {s.name} · <code>{s.user}@{s.ip}:{s.port}</code>
                      {s.notes && <span className="muted"> · {s.notes}</span>}
                      {s.test?.result?.ok && <span className="text-ok"> · tested</span>}
                    </li>
                  ))}
                </ul>
              }
              onEdit={() => goTo(2)}
            />
            <ReviewRow
              label="LLM"
              value={
                <>
                  <code>{model}</code>
                  {llmBase && <> at <code>{llmBase}</code></>}
                  {' · key '}
                  {llmKey ? 'set' : 'not set'}
                </>
              }
              onEdit={() => goTo(3)}
            />
            <ReviewRow
              label="Investigations model"
              value={
                monModel.trim() ? (
                  <>
                    <code>{monModel.trim()}</code>
                    {monBase.trim() && <> at <code>{monBase.trim()}</code></>}
                    {' · key '}
                    {monKey ? 'set' : 'same as above'}
                  </>
                ) : (
                  <>
                    same as above
                    {monBase.trim() && <> · at <code>{monBase.trim()}</code></>}
                    {monKey && ' · own key set'}
                  </>
                )
              }
              onEdit={() => goTo(3)}
            />
            <ReviewRow
              label="Limits"
              value={`${fmtNum(invMax)} tokens per investigation, ${fmtNum(memMax)} for graph and summaries, ${fmtNum(monParallel)} investigation${monParallel === 1 ? '' : 's'} at the same time`}
              onEdit={() => goTo(4)}
            />
            <ReviewRow label="Prometheus" value={<code>{promUrl}</code>} onEdit={() => goTo(5)} />
            <ReviewRow label="Brave Search key" value={braveKey ? 'set' : 'not set'} onEdit={() => goTo(6)} />
            <ReviewRow
              label="Jev"
              value={
                !jevOn ? (
                  'off (code checks only)'
                ) : (
                  <>
                    <code>{jevUrl}</code> · token {jevToken ? 'set' : 'not set'}
                  </>
                )
              }
              onEdit={() => goTo(7)}
            />
            <ReviewRow
              label="Folders to skip"
              value={excludes.filter((x) => x.trim()).join(', ') || 'none'}
              onEdit={() => goTo(8)}
            />
            <ReviewRow
              label="Extra read commands"
              value={readCmds.filter((x) => x.trim()).length ? (
                <ul className="plain-list">
                  {readCmds.filter((x) => x.trim()).map((r, i) => (
                    <li key={i}>
                      <code>{r}</code>
                    </li>
                  ))}
                </ul>
              ) : (
                'none'
              )}
              onEdit={() => goTo(9)}
            />
            <ReviewRow
              label="Access mode"
              value={mode ? <><strong>{ACCESS_TEXT[mode].title}.</strong> {ACCESS_TEXT[mode].text}</> : 'not chosen'}
              onEdit={() => goTo(10)}
            />
          </dl>
          {mode === 'read_write' && (
            <div className="alert alert-warn">
              Read and write mode is on. The agent will change log settings on your servers without asking.
            </div>
          )}
          <ErrorBox error={submitError} />
        </>
      );
      break;
  }

  const last = step === STEPS.length - 1;
  return (
    <div className="setup">
      <header className="setup-head">
        <h1>VPS Monitor setup</h1>
        <p className="muted">
          Step {step + 1} of {STEPS.length}
        </p>
      </header>
      <div className="setup-body">
        <ol className="steps">
          {STEPS.map((s, i) => (
            <li key={s} className={i === step ? 'current' : i <= maxStep ? 'seen' : ''}>
              <button type="button" className="link-btn" disabled={i > maxStep} onClick={() => goTo(i)}>
                {s}
              </button>
            </li>
          ))}
        </ol>
        <form
          className="card setup-card"
          onSubmit={(e) => {
            e.preventDefault();
            if (last) void submit();
            else goTo(step + 1);
          }}
        >
          <h2>{STEPS[step]}</h2>
          {body}
          <ErrorBox error={stepError} />
          <div className="row-between">
            <button type="button" className="btn" disabled={step === 0} onClick={() => goTo(step - 1)}>
              Back
            </button>
            <button type="submit" className="btn btn-primary" disabled={submitting}>
              {last ? (submitting ? 'Saving…' : 'Finish setup') : 'Next'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

function ReviewRow({ label, value, onEdit }: { label: string; value: ReactNode; onEdit: () => void }) {
  return (
    <div className="kv-row">
      <dt>{label}</dt>
      <dd className="row-between">
        <span>{value}</span>
        <button type="button" className="link-btn" onClick={onEdit}>
          Edit
        </button>
      </dd>
    </div>
  );
}
