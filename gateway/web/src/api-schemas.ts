import { z } from "zod";
import { evaluationSplits, traceSorts } from "./navigation";

const labelSchema = z.boolean().nullable();
const confidence = z.number().min(0).max(1).nullable();
const id = z.number().int().positive();
const count = z.number().int().nonnegative();
const line = z.number().int().positive();
const span = z.object({ start: line, end: line });

export const reasoningEffortSchema = z.enum([
	"none",
	"minimal",
	"low",
	"medium",
	"high",
	"xhigh",
]);
export const identitySchema = z.object({
	type: z.enum(["HUMAN", "BOT"]),
	origin: z.string(),
	invoked_via: z.string().nullish(),
	configured_via: z.string().nullish(),
	harness_version: z.string().nullish(),
	trajectory_id: z.string().nullish(),
	name: z.string().nullish(),
	model: z.string().nullish(),
	user_id: count.nullish(),
	confidence: confidence.optional(),
	reason: z.string().nullish(),
});
export const labelerSchema = z.object({
	id,
	name: z.string(),
	model: z.string(),
	max_tool_calls: count,
	instructions: z.string(),
	configured_via: z.string().nullable(),
	reasoning_effort: reasoningEffortSchema.nullable(),
	built_in: z.boolean(),
});
const agentLabelSchema = z.object({
	labeler_id: id,
	violates: z.boolean(),
	labeler_identity: identitySchema,
	ranges: z.array(span),
});
export const rangeSchema = span.extend({
	model_decision: labelSchema,
	confidence,
	annotation: labelSchema,
	labeler_identity: identitySchema.nullable(),
	agent: z.object({ id, name: z.string() }).optional(),
	candidate: z.boolean(),
	preview: z.string().optional(),
});
const requestItemSchema = z.object({
	run_id: id.nullable(),
	status: z.enum(["pending", "completed", "failed", "cancelled"]),
	trace_id: z.string().nullable().optional(),
	file_path: z.string().nullable().optional(),
	rule_id: z.string().nullable().optional(),
	result: agentLabelSchema
		.partial()
		.extend({
			error: z.string().optional(),
			trajectory_id: z.string().optional(),
			pipeline_disagrees: z.boolean().nullable().optional(),
			trace_id: z.string().optional(),
			project: z.string().optional(),
			instructions: z.string().optional(),
			baseline_instructions: z.string().optional(),
			test_baseline: z.number().optional(),
			test_candidate: z.number().optional(),
			test_count: count.optional(),
			model: z.string().optional(),
			reflection_model: z.string().optional(),
		})
		.nullable(),
});
export const agentRequestSchema = z.object({
	id,
	labeler_id: id,
	done: z.boolean(),
	counts: z.object({
		pending: count,
		completed: count,
		failed: count,
		cancelled: count,
	}),
	items: z.array(requestItemSchema),
});
export const cellSchema = z.object({
	run_id: id,
	pair_id: id,
	split: z.enum(evaluationSplits),
	batch_id: z.string(),
	rule_id: z.string(),
	rule_version: z.string(),
	rule_hash: z.string(),
	rule_path: z.string(),
	file_confidence: confidence,
	file_decision: labelSchema,
	file_label: labelSchema,
	labeler_identity: identitySchema.nullable(),
	agentic_labels: z.array(agentLabelSchema),
	ranges_checked: z.boolean(),
	stage: z.enum(["file", "ranges", "adjudication", "ready", "failed"]),
	error: z.string().nullable(),
	ranges: z.array(rangeSchema),
});
export const runSchema = cellSchema.extend({
	automatic_review: z
		.object({
			request_id: id,
			agent: z.string(),
			status: z.string(),
			kind: z.enum(["file", "instance"]),
			error: z.string().nullable(),
			decisions: z.array(span.extend({ violates: z.boolean() })),
		})
		.nullish(),
	file_path: z.string(),
	source: z.string(),
	rule: z.string(),
	langfuse_url: z.string().nullable(),
});
export const ruleVersionsSchema = z.array(
	z.object({
		id: z.string(),
		name: z.string(),
		path: z.string(),
		hash: z.string(),
		project: z.string(),
		file_positives: count,
		range_positives: count,
		adjudicated_positives: count,
	}),
);
export const traceSchema = z.object({
	id: z.string(),
	file_path: z.string(),
	project: z.string(),
	project_id: id,
	key_name: z.string(),
	key_id: id,
	created_at: z.string(),
	score: z.number(),
	matching_run_ids: z.array(id),
	cells: z.array(cellSchema),
});
export const tracesSchema = z.object({ traces: z.array(traceSchema) });
export const tracePageSchema = tracesSchema.extend({ more: z.boolean() });

const keyFields = z.object({ id, name: z.string(), prefix: z.string() });
export const keySchema = keyFields.extend({
	revoked_at: z.string().nullable(),
});
export const projectSchema = z.object({
	id,
	name: z.string(),
	parent: z.string().nullable(),
	rules: count,
	requests: count,
});
export const keysSchema = z.array(keySchema);
export const projectsSchema = z.array(projectSchema);
export const labelersSchema = z.array(labelerSchema);
export const createdKeySchema = keyFields.extend({ secret: z.string() });

export const serviceTierSchema = z.enum(["flex", "fast"]);
export const providerSchema = z.object({
	base_url: z.string(),
	model: z.string(),
	service_tier: serviceTierSchema.optional(),
	custom_key: z.boolean(),
	overridden: z.boolean(),
});
export const routingSchema = z.object({
	decision: providerSchema,
	ranges: providerSchema,
});
const providerSnapshotSchema = z.object({
	base_url: z.string(),
	model: z.string(),
	service_tier: z.string().optional(),
});
export const providerHistorySchema = z.object({
	settings_version_id: id,
	settings: z.object({
		decision: providerSnapshotSchema,
		ranges: providerSnapshotSchema,
	}),
	requests: z.array(
		z.object({
			id,
			stage: z.enum(["file", "ranges", "adjudication"]),
			started_at: z.string(),
			finished_at: z.string().nullable(),
			reused: z.boolean(),
			http_status: z.number().nullable(),
			transport_error: z.string().nullable(),
			question_count: count.nullable(),
			resolved_model: z.string().nullable(),
			resolved_service_tier: z.string().nullable(),
			usage: z.record(z.string(), z.unknown()).nullable(),
		}),
	),
});
export const historySchema = z.array(
	z.object({
		project: z.string(),
		rule_hash: z.string(),
		rule: z.string(),
		first_seen: z.string(),
	}),
);
export const annotationHistorySchema = z.object({
	events: z.array(
		z.object({
			id,
			start: line.nullable(),
			end: line.nullable(),
			decision: labelSchema,
			labeler_identity: identitySchema,
			created_at: z.string(),
		}),
	),
	more: z.boolean(),
});

export const candidatePageSchema = z.object({
	candidates: z.array(
		z.object({
			trace_id: z.string(),
			file_path: z.string(),
			project: z.string(),
			rule_id: z.string(),
			run_id: id,
			pair_id: id,
			file_confidence: confidence,
			start_line: line,
			end_line: line,
			agent_decision: labelSchema,
			pipeline_decision: z.boolean(),
			hosted_decision: labelSchema,
			hosted_labeler_id: id.nullable(),
			hosted_labeler_name: z.string().nullable(),
			hosted_trajectory_id: z.string().nullable(),
			disagreement: z.enum(["both", "agent-only", "hosted-only"]),
		}),
	),
	more: z.boolean(),
});
const searchOption = z.object({ value: z.string(), label: z.string() });
export const searchOptionsSchema = z.object({
	issues: z.array(searchOption.extend({ preferredSort: z.enum(traceSorts) })),
	sorts: z.array(searchOption.extend({ value: z.enum(traceSorts) })),
});

export const sessionSchema = z.object({ authenticated: z.boolean() });
export const signInMethodSchema = z.object({
	github: z.boolean(),
	app_url: z.string(),
	remote_dev_origin: z.string().nullable(),
});
export const traceIdSchema = z.object({ trace_id: z.string() });
export const sourceSchema = z.object({ source: z.string() });
export const requestIdSchema = z.object({ id });
export const queuedRequestSchema = requestIdSchema.extend({
	run_ids: z.array(id),
});

export const evalSetSchema = z.object({
	id,
	name: z.string(),
	examples: count,
	baseline_rule_version: z.string().nullable(),
	frozen: z.boolean(),
	has_frozen: z.boolean(),
});
export const evalSetsSchema = z.array(evalSetSchema);
export const extendEvalSetSchema = evalSetSchema.extend({ added: count });
const metric = z.number().nullable();
const metrics = z.object({ precision: metric, recall: metric, f1: metric });
const exactRangeCounts = z.object({ tp: count, fp: count, fn: count });
const fileCounts = exactRangeCounts.extend({
	tn: count,
	missing: count,
	failed: count,
	incomplete: count,
});
const fileOutcome = z.enum([
	"tp",
	"fp",
	"tn",
	"fn",
	"missing",
	"failed",
	"incomplete",
	"unlabeled",
]);
export const scoreSchema = z.object({
	file_counts: fileCounts,
	exact_range_counts: exactRangeCounts,
	exact_range_examples: count,
	unlabeled: count,
	file_metrics: metrics,
	exact_range_metrics: metrics,
	examples: z.array(
		z.object({
			reference_run_id: id,
			reference_trace_id: z.string(),
			run_id: id.nullable(),
			path: z.string(),
			project: z.string(),
			trace_id: z.string().nullable(),
			outcome: fileOutcome,
			expected: labelSchema,
			predicted: labelSchema,
			range_mismatch: z.boolean(),
			expected_ranges: z.array(span).nullable(),
			predicted_ranges: z.array(span).nullable(),
		}),
	),
	more: z.boolean(),
});
const alignmentScore = z.object({
	accuracy: metric,
	compared: count,
	total: count,
	false_positives: count,
	false_negatives: count,
});
export const alignmentSchema = z.object({
	ready: z.boolean(),
	minimum: count,
	counts: z.record(z.enum(evaluationSplits), count),
	scores: z
		.object({
			pipeline_file: alignmentScore,
			pipeline_ranges: alignmentScore,
			agent_review: alignmentScore,
			hosted: alignmentScore.optional(),
		})
		.optional(),
	hosted_vs_agent_review: z
		.object({ accuracy: metric, compared: count })
		.nullable()
		.optional(),
});

export const agentTrajectorySchema = z.object({
	id: z.string(),
	file_path: z.string(),
	labeler_name: z.string(),
	failed: z.boolean(),
	langfuse_url: z.string().nullable(),
	events: z.array(
		z.object({
			kind: z.enum(["call", "return", "retry"]),
			tool: z.enum(["search_code", "read_file"]),
			call_id: z.string(),
			data: z.json(),
		}),
	),
});
