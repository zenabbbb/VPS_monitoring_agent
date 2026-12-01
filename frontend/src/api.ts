// Typed client for the VPS Monitor HTTP API (see docs/API.md).

export type AccessMode = 'read_only' | 'read_write';

export interface VpsConfig {
  name: string;
  ip: string;
  port: number;
  user: string;
  notes: string;
  app_folders?: string[];
  [key: string]: unknown;
}

export interface Config {
  codebase_path: string;
  access_mode: AccessMode;
  vps: VpsConfig[];
  llm: {
    model: string;
    base_url: string | null;
    context_window: number | null;
    providers?: string[];
    allow_fallbacks?: boolean;
  };
  limits: { investigation_max_tokens: number; memory_max_tokens: number };
  prometheus_url: string;
  jev: {
    enabled?: boolean;
    url: string;
    thresholds: Record<string, number>;
    max_attempts: number;
    check_all_reads?: boolean;
  };
  repo: { quiet_minutes: number; extra_excludes: string[]; max_file_size_kb: number };
  ssh: { extra_read_commands: string[]; command_timeout_s: number };
  agent: {
    compaction_threshold: number;
    system_md_max_chars: number;
    script_timeout_s: number;
    staged_builds?: boolean;
    coverage_every_turns?: number;
  };
  monitor: MonitorConfig;
  [key: string]: unknown;
}

/** Monitoring agent (investigations). model null = same as the memory agent. */
export interface MonitorConfig {
  model: string | null;
  base_url: string | null;
  context_window: number | null;
  max_parallel: number;
}

export const DEFAULT_MONITOR: MonitorConfig = { model: null, base_url: null, context_window: null, max_parallel: 1 };

export interface SecretsSet {
  llm_api_key: boolean;
  brave_api_key: boolean;
  jev_token: boolean;
  monitor_llm_api_key?: boolean;
  ssh_keys: Record<string, boolean>;
}

export interface Settings {
  config: Config;
  secrets_set: SecretsSet;
}

export interface SecretsUpdate {
  llm_api_key?: string;
  brave_api_key?: string;
  jev_token?: string;
  monitor_llm_api_key?: string;
  ssh_keys?: Record<string, string>;
}

export interface SetupPayload {
  admin: { username: string; password: string };
  config: {
    codebase_path: string;
    access_mode: AccessMode;
    vps: { name: string; ip: string; port: number; user: string; notes: string }[];
    llm: {
    model: string;
    base_url: string | null;
    context_window: number | null;
    providers?: string[];
    allow_fallbacks?: boolean;
  };
    limits: { investigation_max_tokens: number; memory_max_tokens: number };
    prometheus_url: string;
    jev: { enabled: boolean; url: string | null };
    repo: { extra_excludes: string[] };
    ssh: { extra_read_commands: string[] };
    monitor?: MonitorConfig;
  };
  secrets: SecretsUpdate;
}

export interface TestResult {
  ok: boolean;
  error?: string;
  output?: string;
  docker_access?: boolean;
  targets?: number;
  version?: string;
}

export interface User {
  id: number;
  username: string;
  created_at: string;
}

export interface Vps {
  name: string;
  ip: string;
  notes: string | null;
  ssh_ok: boolean | null;
  ssh_error: string | null;
  checked_at: string | null;
  prometheus_up: { up: number; down: number } | null;
  os: string | null;
  last_discovery: string | null;
}

export interface GraphNode {
  id: string;
  level: number;
  service: string | null;
  type: string;
  kind: string;
  name: string;
  summary: string;
  details: unknown;
  source_file: string | null;
  source_line: number | null;
  flagged: boolean;
  incomplete: boolean;
  updated_at: string;
}

export interface GraphEdge {
  id: number;
  src: string;
  dst: string;
  type: string;
  details: unknown;
}

export interface GraphView {
  markdown: string;
  nodes: GraphNode[];
  edges: GraphEdge[];
  questions?: MapQuestion[] | null;
}

export interface MapQuestion {
  id: string;
  question: string;
  state: 'nodes' | 'none' | 'open';
  why: string;
}

export interface ServiceInfo {
  name: string;
  summary: string;
  node_count: number;
  incomplete: boolean;
  own?: boolean;
}

export interface NodeDetail {
  node: GraphNode;
  edges_out: GraphEdge[];
  edges_in: GraphEdge[];
}

export interface Summary {
  scope: string;
  content: string;
  updated_at: string;
}

export type SuggestionStatus = 'proposed' | 'blocked' | 'applied' | 'failed' | 'undone';
export type SuggestionKind = 'config' | 'code';

export interface Jev {
  scores: Record<string, number>;
  passed: boolean;
  reasons: string[];
}

export interface Suggestion {
  id: number;
  kind: SuggestionKind;
  status: SuggestionStatus;
  title: string;
  vps: string | null;
  service: string;
  reason: string;
  created_at: string;
  updated_at: string;
}

export interface SuggestionDetail extends Suggestion {
  commands: string[] | null;
  explanation: string;
  effects: unknown;
  diff: string | null;
  patch: string | null;
  jev: Jev | null;
  block_reason: string | null;
  default_source?: string | null;
  withdraw_reason?: string | null;
  change_ids: number[];
}

export type ChangeStatus = 'applying' | 'applied' | 'failed' | 'restored' | 'undone' | 'interrupted';

export interface Change {
  id: number;
  suggestion_id: number | null;
  vps: string;
  service: string;
  status: ChangeStatus;
  created_at: string;
  undone_at: string | null;
  summary: string;
}

export interface ChangeDetail extends Change {
  commands: string[] | null;
  effects: unknown;
  diff: string | null;
  jev: Jev | null;
  output: string | null;
  backups: Record<string, string> | null;
  undo_output: string | null;
}

export type RunStatus = 'running' | 'paused' | 'done' | 'failed' | 'stopped';

export interface Run {
  id: number;
  kind: 'initial' | 'update' | 'manual';
  status: RunStatus;
  tokens_used: number;
  token_budget: number;
  started_at: string;
  ended_at: string | null;
  from_commit: string | null;
  to_commit: string | null;
  error: string | null;
  pause_reason: string | null;
}

export type RunEvent =
  | { id: number; ts: string; type: 'assistant'; content: { text: string } }
  | { id: number; ts: string; type: 'tool_call'; content: { name: string; args: unknown } }
  | { id: number; ts: string; type: 'tool_result'; content: { name: string; result: string; is_error: boolean } }
  | { id: number; ts: string; type: 'info' | 'error'; content: { message: string } }
  | { id: number; ts: string; type: 'compaction'; content: { summary: string } };

export interface RepoStatus {
  last_commit: { sha: string; message: string; time: string } | null;
  last_sync: string | null;
  pending_since: string | null;
  watching: boolean;
}

export interface McpToken {
  id: number;
  name: string;
  can_approve_continue: boolean;
  created_at: string;
  last_used_at: string | null;
}

export interface McpTokenCreated extends McpToken {
  token: string;
}

export type InvestigationStatus = 'queued' | 'running' | 'done' | 'failed' | 'stopped';
export type InvestigationTrigger = 'manual' | 'alertmanager';
export type Verdict = 'root_cause' | 'likely_cause' | 'insufficient_evidence' | 'infrastructure';

export interface InvestigationFeedback {
  wrong: boolean;
  comment: string;
  at: string;
  [key: string]: unknown;
}

export interface Investigation {
  id: number;
  title: string;
  trigger: InvestigationTrigger;
  question: string | null;
  status: InvestigationStatus;
  verdict: Verdict | null;
  confidence: number | null;
  summary: string | null;
  services: string[];
  tokens_used: number;
  token_budget: number;
  created_at: string;
  started_at: string | null;
  ended_at: string | null;
  error: string | null;
  alert_count: number;
  feedback: InvestigationFeedback | null;
}

export interface Evidence {
  kind: 'log' | 'metric' | 'code' | 'command' | 'config' | 'graph' | string;
  source: string;
  detail: string;
  supports: string;
  ref?: string; // the tool result it points to (E7); vpsmon filled in the source from it
  checked?: boolean; // false: the ref was not a result of this investigation (or a web hint)
  note?: string;
  quote?: string;
  quote_found?: boolean;
}

export interface PlanCheck {
  step: string;
  status: 'done' | 'ruled_out' | string;
  note: string;
  ref: string;
  checked: boolean; // the ref is a result of this investigation
  source: string;
}

export interface InvestigationChecks {
  playbooks: string[];
  no_playbook_reason: string;
  plan: PlanCheck[];
}

export interface InvestigationAlert {
  id: number;
  name: string;
  status: 'firing' | 'resolved' | string;
  labels: Record<string, string>;
  annotations: Record<string, string>;
  starts_at: string | null;
  ends_at: string | null;
}

export interface MemoryUsed {
  kind: 'node' | 'service' | 'summary' | 'cheatsheet' | string;
  id: string;
  label: string;
}

export interface InvestigationDetail extends Investigation {
  evidence: Evidence[];
  checks?: InvestigationChecks | null;
  recommendation: string | null;
  alerts: InvestigationAlert[];
  memory_used: MemoryUsed[];
}

export interface FeedbackPayload {
  wrong: boolean;
  comment: string;
  wrong_entries: string[];
}

export interface CheatsheetNote {
  id: number;
  title: string;
  body: string;
  services: string[];
  investigation_id: number | null;
  flagged: boolean;
  created_at: string;
  updated_at: string;
}

export interface AlertmanagerInfo {
  url: string;
  token_set: boolean;
}

// ---------------------------------------------------------------------------

export class ApiError extends Error {
  status: number;
  data: unknown;
  constructor(status: number, message: string, data?: unknown) {
    super(message);
    this.status = status;
    this.data = data;
  }
}

export const SETUP_REQUIRED_EVENT = 'vpsmon:setup-required';
export const UNAUTHORIZED_EVENT = 'vpsmon:unauthorized';
/** Fire after a run changes so the paused-run banner reloads now. */
export const BANNER_REFRESH_EVENT = 'vpsmon:banner-refresh';

function detailText(data: unknown, fallback: string): string {
  if (data && typeof data === 'object' && 'detail' in data) {
    const d = (data as { detail: unknown }).detail;
    if (typeof d === 'string') return d;
    // FastAPI validation errors: [{loc: [...], msg: "..."}]
    if (Array.isArray(d)) {
      return d
        .map((e) => {
          if (e && typeof e === 'object') {
            const o = e as { loc?: unknown[]; msg?: string };
            const loc = Array.isArray(o.loc) ? o.loc.filter((p) => p !== 'body').join('.') : '';
            return loc ? `${loc}: ${o.msg ?? ''}` : String(o.msg ?? '');
          }
          return String(e);
        })
        .join('\n');
    }
    return JSON.stringify(d);
  }
  if (typeof data === 'string' && data.trim()) return data.slice(0, 300);
  return fallback;
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch('/api' + path, {
      method,
      credentials: 'same-origin',
      headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new ApiError(0, 'Cannot reach the server.');
  }
  const text = await res.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }
  if (!res.ok) {
    const detail = detailText(data, `${res.status} ${res.statusText}`);
    if (res.status === 409 && detail === 'setup_required') {
      window.dispatchEvent(new Event(SETUP_REQUIRED_EVENT));
    } else if (res.status === 401 && !path.startsWith('/auth/login') && !path.startsWith('/setup')) {
      window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
    }
    throw new ApiError(res.status, detail, data);
  }
  return data as T;
}

const get = <T>(path: string) => request<T>('GET', path);
const post = <T>(path: string, body?: unknown) => request<T>('POST', path, body ?? {});
const put = <T>(path: string, body: unknown) => request<T>('PUT', path, body);
const del = <T>(path: string) => request<T>('DELETE', path);

function qs(params: Record<string, string | number | undefined>): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== '') p.set(k, String(v));
  }
  const s = p.toString();
  return s ? '?' + s : '';
}

const enc = encodeURIComponent;

let settingsCache: Promise<Settings> | null = null;

export const api = {
  // setup
  setupStatus: () => get<{ needs_setup: boolean }>('/setup/status'),
  testSsh: (b: { ip: string; port: number; user: string; private_key: string }) =>
    post<TestResult>('/setup/test-ssh', b),
  testPrometheus: (url: string) => post<TestResult>('/setup/test-prometheus', { url }),
  testJev: (url: string, token: string) => post<TestResult>('/setup/test-jev', { url, token }),
  testCodebase: (path: string) => post<TestResult>('/setup/test-codebase', { path }),
  testLlm: (model: string, api_key: string, base_url: string | null) =>
    post<TestResult>('/setup/test-llm', { model, api_key, base_url }),
  setup: (payload: SetupPayload) => post<{ ok: boolean }>('/setup', payload),

  // auth and users
  login: (username: string, password: string) => post<{ username: string }>('/auth/login', { username, password }),
  logout: () => post<{ ok: boolean }>('/auth/logout'),
  me: () => get<{ username: string }>('/auth/me'),
  users: () => get<User[]>('/users'),
  addUser: (username: string, password: string) => post<User>('/users', { username, password }),
  deleteUser: (id: number) => del<{ ok: boolean }>(`/users/${id}`),
  setPassword: (id: number, password: string) => post<{ ok: boolean }>(`/users/${id}/password`, { password }),

  // settings
  settings: () => get<Settings>('/settings'),
  /** Cached settings, for things like the default number of extra tokens. */
  settingsCached: (force = false) => {
    if (!settingsCache || force) {
      settingsCache = get<Settings>('/settings');
      settingsCache.catch(() => {
        settingsCache = null;
      });
    }
    return settingsCache;
  },
  saveSettings: async (config: Config) => {
    const s = await put<Settings>('/settings', { config });
    settingsCache = Promise.resolve(s);
    return s;
  },
  saveSecrets: (secrets: SecretsUpdate) => put<{ secrets_set: SecretsSet }>('/settings/secrets', secrets),

  // servers
  vps: () => get<Vps[]>('/vps'),
  checkVps: (name: string) => post<Vps>(`/vps/${enc(name)}/check`),

  // graph
  graphSystem: () => get<GraphView>('/graph/system'),
  graphServices: () => get<ServiceInfo[]>('/graph/services'),
  graphService: (name: string) => get<GraphView>(`/graph/services/${enc(name)}`),
  graphNode: (id: string) => get<NodeDetail>(`/graph/nodes/${enc(id)}`),
  graphSearch: (q: string) => get<GraphNode[]>(`/graph/search${qs({ q })}`),

  // summaries
  summaries: () => get<Summary[]>('/summaries'),

  // log suggestions
  suggestions: (status?: string, kind?: string) =>
    get<Suggestion[]>(`/log-suggestions${qs({ status, kind })}`),
  suggestion: (id: number | string) => get<SuggestionDetail>(`/log-suggestions/${id}`),
  suggestionsExportUrl: '/api/log-suggestions/export.md',
  suggestionPatchUrl: (id: number | string) => `/api/log-suggestions/${id}/patch`,

  // changes
  changes: () => get<Change[]>('/changes'),
  change: (id: number | string) => get<ChangeDetail>(`/changes/${id}`),
  undoChange: (id: number | string) => post<Change>(`/changes/${id}/undo`),
  restoreChange: (id: number | string) => post<Change>(`/changes/${id}/restore`),

  // runs
  runs: () => get<Run[]>('/runs'),
  run: (id: number | string) => get<Run>(`/runs/${id}`),
  runEvents: (id: number | string, after: number) => get<RunEvent[]>(`/runs/${id}/events${qs({ after })}`),
  startRun: (kind: 'initial' | 'update') => post<Run>('/runs', { kind }),
  continueRun: (id: number, extra_tokens: number) => post<Run>(`/runs/${id}/continue`, { extra_tokens }),
  stopRun: (id: number) => post<Run>(`/runs/${id}/stop`),
  banner: () => get<{ paused_runs: Run[] }>('/banner'),

  // investigations (monitoring agent)
  investigations: (status?: string, trigger?: string) =>
    get<Investigation[]>(`/investigations${qs({ status, trigger })}`),
  investigation: (id: number | string) => get<InvestigationDetail>(`/investigations/${id}`),
  investigationEvents: (id: number | string, after: number) =>
    get<RunEvent[]>(`/investigations/${id}/events${qs({ after })}`),
  startInvestigation: (question: string, max_tokens: number | null) =>
    post<Investigation>('/investigations', { question, max_tokens }),
  stopInvestigation: (id: number | string) => post<Investigation>(`/investigations/${id}/stop`),
  retryInvestigation: (id: number | string) => post<Investigation>(`/investigations/${id}/retry`),
  investigationFeedback: (id: number | string, body: FeedbackPayload) =>
    post<InvestigationDetail>(`/investigations/${id}/feedback`, body),

  // cheatsheet
  cheatsheet: () => get<CheatsheetNote[]>('/cheatsheet'),
  saveCheatsheetNote: (id: number, b: { title: string; body: string; services: string[] }) =>
    put<CheatsheetNote>(`/cheatsheet/${id}`, b),
  deleteCheatsheetNote: (id: number) => del<{ ok: boolean }>(`/cheatsheet/${id}`),

  // alertmanager
  alertmanagerInfo: () => get<AlertmanagerInfo>('/alertmanager/info'),
  createAlertmanagerToken: () => post<{ token: string }>('/alertmanager/token'),

  // code copy
  repoStatus: () => get<RepoStatus>('/repo/status'),
  repoSync: () => post<RepoStatus>('/repo/sync'),

  // MCP tokens
  mcpTokens: () => get<McpToken[]>('/mcp-tokens'),
  createMcpToken: (name: string, can_approve_continue: boolean) =>
    post<McpTokenCreated>('/mcp-tokens', { name, can_approve_continue }),
  deleteMcpToken: (id: number) => del<{ ok: boolean }>(`/mcp-tokens/${id}`),
};

export function errorText(e: unknown): string {
  if (e instanceof Error) return e.message;
  return String(e);
}
