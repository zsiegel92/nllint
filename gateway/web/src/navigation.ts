import {createSerializer, parseAsArrayOf, parseAsInteger, parseAsString, parseAsStringLiteral} from 'nuqs';

export const sectionPaths = {traces: '/traces', projects: '/pipelines', keys: '/api-keys', labelers: '/agentic-labelers', evals: '/eval-sets'} as const;
export type Section = keyof typeof sectionPaths;

export const routes = [
  {id: 'home', path: '/'},
  {id: 'all-traces', path: '/traces'},
  {id: 'project-traces', path: '/traces/:projectId'},
  {id: 'trace', path: '/traces/:projectId/:traceId'},
  {id: 'projects', path: '/pipelines'},
  {id: 'models', path: '/pipelines/:pipelineId/models'},
  {id: 'labelers', path: '/agentic-labelers'},
  {id: 'evals', path: '/eval-sets'},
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
export const exportKinds = [...modes, 'annotated', 'all'] as const;
export const reviewModes = ['files', 'ranges'] as const;
export const issueLabels = {
  all: 'All traces',
  'file-range-positives': 'File flagged, ranges suggested',
  'adjudicated-positives': 'Pipeline confirmed a range',
  'no-ranges': 'File flagged, no ranges found',
  'all-rejected': 'File flagged, all ranges rejected',
  disagreements: 'Annotation disagrees with pipeline',
  'rejected-candidates': 'Rejected candidates',
  unreviewed: 'Decisions awaiting review',
  'low-confidence': 'Low file-check confidence',
  'agent-disagreements': 'Agent and pipeline disagree',
  'agent-review-disagreements': 'Agent and annotation disagree',
  'agent-agent-disagreements': 'Two agents disagree',
  'agent-unlabeled': 'Agent result missing',
  failed: 'Processing failed',
};

export const navigation = {
  mode: parseAsStringLiteral(reviewModes).withDefault('files'),
  stages: parseAsArrayOf(parseAsStringLiteral(modes)).withDefault([...modes]),
  issue: parseAsStringLiteral(Object.keys(issueLabels)).withDefault('all'),
  key: parseAsString.withDefault(''),
  rule: parseAsString.withDefault(''),
  rules: parseAsArrayOf(parseAsString).withDefault([]),
  sort: parseAsStringLiteral(['relevance', 'newest', 'confidence-asc', 'confidence-desc', 'path', 'disagreement', 'active']).withDefault('relevance'),
  agent: parseAsInteger,
  agentRequest: parseAsInteger,
  filterAgent: parseAsInteger,
  peerAgent: parseAsInteger,
  reviewerOrigin: parseAsString.withDefault(''),
  split: parseAsStringLiteral(['train', 'validation', 'test']),
  pathContains: parseAsString.withDefault(''),
  sourceContains: parseAsString.withDefault(''),
  minConfidence: parseAsString.withDefault(''),
  maxConfidence: parseAsString.withDefault(''),
  extraIssue: parseAsString.withDefault(''),
  match: parseAsStringLiteral(['all', 'any']).withDefault('all'),
  includeAgentic: parseAsInteger,
  page: parseAsInteger.withDefault(0),
  exportKind: parseAsStringLiteral(exportKinds).withDefault('adjudication'),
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
