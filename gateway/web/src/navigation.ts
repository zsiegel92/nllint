import {createSerializer, parseAsArrayOf, parseAsInteger, parseAsString, parseAsStringLiteral} from 'nuqs';

export const sectionPaths = {traces: '/traces', projects: '/pipelines', keys: '/api-keys', labelers: '/agentic-labelers', datasets: '/datasets', accelerated: '/accelerated-annotation'} as const;
export type Section = keyof typeof sectionPaths;

export const routes = [
  {id: 'home', path: '/'},
  {id: 'all-traces', path: '/traces'},
  {id: 'project-traces', path: '/traces/:projectId'},
  {id: 'trace', path: '/traces/:projectId/:traceId'},
  {id: 'projects', path: '/pipelines'},
  {id: 'models', path: '/pipelines/:pipelineId/models'},
  {id: 'labelers', path: '/agentic-labelers'},
  {id: 'datasets', path: sectionPaths.datasets},
  {id: 'accelerated', path: sectionPaths.accelerated},
  {id: 'legacy-datasets', path: '/eval-sets'},
  {id: 'keys', path: '/api-keys'},
  {id: 'find', path: '/find-ranges/:runId'},
] as const;

export function tracePath(project?: string, traceId?: string) {
  if (!project) return sectionPaths.traces;
  const projectPath = `${sectionPaths.traces}/${encodeURIComponent(project)}`;
  return traceId ? `${projectPath}/${encodeURIComponent(traceId)}` : projectPath;
}

export const modelsPath = (projectId: number | string) => `/pipelines/${projectId}/models`;
export const findRangesPath = (runId: number | string) => `/find-ranges/${runId}`;
export const modes = ['files', 'ranges', 'adjudication'] as const;
export const reviewModes = ['files', 'ranges'] as const;
export const traceSorts = ['relevance', 'newest', 'confidence-asc', 'confidence-desc', 'path', 'disagreement', 'active'] as const;
export const evaluationSplits = ['train', 'validation', 'test'] as const;

export const navigation = {
  mode: parseAsStringLiteral(reviewModes).withDefault('files'),
  stages: parseAsArrayOf(parseAsStringLiteral(modes)).withDefault([...modes]),
  issues: parseAsArrayOf(parseAsString).withDefault([]),
  issue: parseAsString.withDefault('all'),
  key: parseAsString.withDefault(''),
  rule: parseAsString.withDefault(''),
  rules: parseAsArrayOf(parseAsString).withDefault([]),
  sort: parseAsStringLiteral(traceSorts).withDefault('relevance'),
  agent: parseAsInteger,
  agentRequest: parseAsInteger,
  filterAgent: parseAsInteger,
  peerAgent: parseAsInteger,
  reviewerOrigin: parseAsString.withDefault(''),
  split: parseAsStringLiteral(evaluationSplits),
  pathContains: parseAsString.withDefault(''),
  sourceContains: parseAsString.withDefault(''),
  minConfidence: parseAsString.withDefault(''),
  maxConfidence: parseAsString.withDefault(''),
  extraIssue: parseAsString.withDefault(''),
  match: parseAsStringLiteral(['all', 'any']).withDefault('all'),
  page: parseAsInteger.withDefault(0),
  run: parseAsInteger,
  reviewTrace: parseAsString,
  range: parseAsString,
  syntax: parseAsString,
};

export const gatewayQuery = createSerializer(navigation);

export const closedReview = {
  run: null, reviewTrace: null, range: null, syntax: null,
} as const;

export const rangeParam = (range: {start: number; end: number; agent?: {id: number}}) => `${range.start}-${range.end}${range.agent ? `-agent-${range.agent.id}` : ''}`;
