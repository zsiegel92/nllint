export type Identity = {type: 'HUMAN' | 'BOT'; origin: string; invoked_via?: string; configured_via?: string; harness_version?: string; name?: string; model?: string; user_id?: number; confidence?: number | null};
export type ReasoningEffort = 'none' | 'minimal' | 'low' | 'medium' | 'high' | 'xhigh';
export type Labeler = {id: number; name: string; model: string; max_tool_calls: number; instructions: string;
  configured_via: string | null; reasoning_effort: ReasoningEffort | null; built_in: boolean};
export type AgentLabel = {labeler_id: number; violates: boolean; labeler_identity: Identity; ranges: {start: number; end: number}[]};
export const annotationSources = {
  human: 'Any human', webapp: 'Browser', ide: 'IDE', mcp: 'MCP', cli: 'CLI', api: 'REST API', legacy: 'Legacy',
} as const;

export function sourceName(origin: string | null) {
  if (origin === null) return annotationSources.legacy;
  if (origin === 'builtin') return 'Built-in';
  return annotationSources[origin as keyof typeof annotationSources] ?? origin;
}

export function attribution(identity: Identity | null, showChannel = false) {
  if (!identity) return 'Legacy annotation';
  if (identity.type === 'HUMAN') return showChannel ? `Human · ${sourceName(identity.origin)}` : 'Human';
  const author = ['mcp', 'cli', 'api'].includes(identity.origin) ? `${sourceName(identity.origin)} bot` : 'Bot';
  const name = identity.name || identity.model;
  return name ? `${author} · ${name}` : author;
}
export type Label = boolean | null;
export type Mode = 'files' | 'adjudication' | 'ranges';
export type TraceSelection = {trace_id: string; run_id: number};
export type ReviewMode = 'files' | 'ranges';
export type Range = {
  start: number;
  end: number;
  model_decision: Label;
  confidence: number | null;
  annotation: Label;
  labeler_identity: Identity | null;
  agent?: {id: number; name: string};
  candidate: boolean;
  preview?: string;
};
export type AgentRequestItem = {
  run_id: number | null; status: string; trace_id?: string | null; file_path?: string | null; rule_id?: string | null;
  result: (Partial<AgentLabel> & {error?: string; pipeline_disagrees?: boolean; trace_id?: string; project?: string;
    instructions?: string; baseline_instructions?: string; test_baseline?: number; test_candidate?: number;
    test_count?: number; model?: string; reflection_model?: string}) | null;
};
export type AgentRequest = {
  id: number; labeler_id: number; done: boolean; counts: Record<'pending' | 'completed' | 'failed' | 'cancelled', number>;
  items: AgentRequestItem[];
};

export type Cell = {
  run_id: number;
  pair_id: number;
  split: 'train' | 'validation' | 'test';
  batch_id: string;
  rule_id: string;
  rule_version: string;
  rule_hash: string;
  rule_path: string;
  file_confidence: number | null;
  file_decision: Label;
  file_label: Label;
  labeler_identity: Identity | null;
  agentic_labels: AgentLabel[];
  ranges_checked: boolean;
  stage: 'file' | 'ranges' | 'adjudication' | 'ready' | 'failed';
  error: string | null;
  ranges: Range[];
};
export type Run = Cell & {file_path: string; source: string; rule: string; langfuse_url: string | null};
export type RuleVersion = {
  id: string;
  name: string;
  path: string;
  hash: string;
  project: string;
  file_positives: number;
  range_positives: number;
  adjudicated_positives: number;
};
export type Trace = {
  id: string;
  file_path: string;
  project: string;
  project_id: number;
  key_name: string;
  key_id: number;
  created_at: string;
  score: number;
  matching_run_ids: number[];
  cells: Cell[];
};
export type Key = {id: number; name: string; prefix: string; revoked_at: string | null};
export type Project = {id: number; name: string; parent: string | null; rules: number; requests: number};
export type RangeServiceTier = 'flex' | 'fast';
export type Provider = {base_url: string; model: string; service_tier?: RangeServiceTier; custom_key: boolean; overridden: boolean};
export type Routing = {decision: Provider; ranges: Provider};
export type ProviderEdit = {base_url?: string; model?: string; service_tier?: RangeServiceTier; api_key?: string; reset?: boolean};
export type ProviderHistory = {
  settings_version_id: number;
  settings: Record<'decision' | 'ranges', {base_url: string; model: string; service_tier?: string}>;
  requests: {
    id: number;
    stage: 'file' | 'ranges' | 'adjudication';
    started_at: string;
    finished_at: string | null;
    reused: boolean;
    http_status: number | null;
    transport_error: string | null;
    question_count: number | null;
    resolved_model: string | null;
    resolved_service_tier: string | null;
    usage: Record<string, unknown> | null;
  }[];
};
export type History = {project: string; rule_hash: string; rule: string; first_seen: string};

export class Api {
  async request(path: string, method = 'GET', payload?: unknown): Promise<Response> {
    const response = await fetch('/api' + path, {
      method,
      headers: {
        'X-NLLint-UI': '1',
        ...(payload === undefined ? {} : {'Content-Type': 'application/json'}),
      },
      body: payload === undefined ? undefined : JSON.stringify(payload),
      cache: 'no-store',
    });
    if (!response.ok) {
      const failure = await response.json().catch(() => null);
      throw new Error(typeof failure?.detail === 'string' ? failure.detail : `Gateway error (${response.status})`);
    }
    return response;
  }

  async json<T>(path: string, method?: string, payload?: unknown): Promise<T> {
    return (await this.request(path, method, payload)).json();
  }

  file(pair: number, run: number, decision: Label, rejectAll = false, expectedMcpDecision?: boolean) {
    return this.json(`/pairs/${pair}/file`, 'PUT', {decision, labeler_type: 'HUMAN', reject_all: rejectAll, run_id: run, expected_mcp_decision: expectedMcpDecision});
  }

  range(pair: number, start: number, end: number, decision: Label, expectedMcpDecision?: boolean) {
    return this.json(`/pairs/${pair}/range`, 'PUT', {start, end, decision, labeler_type: 'HUMAN', expected_mcp_decision: expectedMcpDecision});
  }
}

export const label = (decision: Label) => decision === null ? 'Unreviewed' : decision ? 'Violates' : 'No violation';
export const rangeText = (range: {start: number; end: number}) =>
  range.start === range.end ? `L${range.start}` : `L${range.start}–${range.end}`;
export const probability = (confidence: number | null) => confidence === null ? '' : `${Math.round(confidence * 100)}%`;

export type AnnotationEvent = {id: number; start: number | null; end: number | null; decision: Label; labeler_identity: Identity; created_at: string};
