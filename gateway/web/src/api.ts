import { z } from "zod";
import type {
	agentRequestSchema,
	annotationHistorySchema,
	cellSchema,
	historySchema,
	identitySchema,
	keySchema,
	labelerSchema,
	projectSchema,
	providerHistorySchema,
	providerSchema,
	rangeSchema,
	reasoningEffortSchema,
	routingSchema,
	ruleVersionsSchema,
	runSchema,
	serviceTierSchema,
	traceSchema,
} from "./api-schemas";

export type Identity = z.infer<typeof identitySchema>;
export type ReasoningEffort = z.infer<typeof reasoningEffortSchema>;
export type Labeler = z.infer<typeof labelerSchema>;
export type AgentLabel = z.infer<typeof runSchema.shape.agentic_labels.element>;
export type Range = z.infer<typeof rangeSchema>;
export type AgentRequestItem = z.infer<
	typeof agentRequestSchema.shape.items.element
>;
export type AgentRequest = z.infer<typeof agentRequestSchema>;
export type Cell = z.infer<typeof cellSchema>;
export type Run = z.infer<typeof runSchema>;
export type RuleVersion = z.infer<typeof ruleVersionsSchema.element>;
export type Trace = z.infer<typeof traceSchema>;
export type Key = z.infer<typeof keySchema>;
export type Project = z.infer<typeof projectSchema>;
export type RangeServiceTier = z.infer<typeof serviceTierSchema>;
export type Provider = z.infer<typeof providerSchema>;
export type Routing = z.infer<typeof routingSchema>;
export type ProviderHistory = z.infer<typeof providerHistorySchema>;
export type History = z.infer<typeof historySchema.element>;
export type AnnotationEvent = z.infer<
	typeof annotationHistorySchema.shape.events.element
>;

export const annotationSources = {
	human: "Any human",
	webapp: "Browser",
	ide: "IDE",
	mcp: "MCP",
	cli: "CLI",
	api: "REST API",
	unattributed: "Unattributed",
} as const;

export function sourceName(origin: string | null) {
	if (origin === null) return annotationSources.unattributed;
	if (origin === "builtin") return "Built-in";
	return annotationSources[origin as keyof typeof annotationSources] ?? origin;
}

export function attribution(identity: Identity | null, showChannel = false) {
	if (!identity) return "Unattributed annotation";
	if (identity.type === "HUMAN")
		return showChannel ? `Human · ${sourceName(identity.origin)}` : "Human";
	const author = ["mcp", "cli", "api"].includes(identity.origin)
		? `${sourceName(identity.origin)} bot`
		: "Bot";
	const name = identity.name || identity.model;
	return name ? `${author} · ${name}` : author;
}
export type Label = boolean | null;
export type Mode = "files" | "adjudication" | "ranges";
export type TraceSelection = { trace_id: string; run_id: number };
export type ReviewMode = "files" | "ranges";
export type ProviderEdit = {
	base_url?: string;
	model?: string;
	service_tier?: RangeServiceTier;
	api_key?: string;
	reset?: boolean;
};

const errorResponseSchema = z.object({ detail: z.string() });

export class Api {
	async request(
		path: string,
		method = "GET",
		payload?: unknown,
		signal?: AbortSignal,
	): Promise<Response> {
		const response = await fetch(`/api${path}`, {
			method,
			headers: {
				"X-NLLint-UI": "1",
				...(payload === undefined
					? {}
					: { "Content-Type": "application/json" }),
			},
			body: payload === undefined ? undefined : JSON.stringify(payload),
			cache: "no-store",
			signal,
		});
		if (!response.ok) {
			const body: unknown = await response.json().catch(() => null);
			const failure = errorResponseSchema.safeParse(body);
			throw new Error(
				failure.success
					? failure.data.detail
					: `Gateway error (${response.status})`,
			);
		}
		return response;
	}

	async json<T>(
		path: string,
		schema: z.ZodType<T>,
		method?: string,
		payload?: unknown,
		signal?: AbortSignal,
	): Promise<T> {
		const response = await this.request(path, method, payload, signal);
		const endpoint = path.split("?")[0];
		const body: unknown = await response.json().catch(() => {
			throw new Error(`Gateway returned invalid JSON for ${endpoint}`);
		});
		const parsed = schema.safeParse(body);
		if (!parsed.success) {
			const field = parsed.error.issues[0]?.path.join(".");
			throw new Error(
				`Gateway returned an invalid response for ${endpoint}${field ? ` (${field})` : ""}`,
			);
		}
		return parsed.data;
	}

	file(
		pair: number,
		run: number,
		decision: Label,
		rejectAll = false,
		expectedAgentDecision?: boolean,
	) {
		return this.request(`/pairs/${pair}/file`, "PUT", {
			decision,
			labeler_type: "HUMAN",
			reject_all: rejectAll,
			run_id: run,
			expected_agent_decision: expectedAgentDecision,
		});
	}

	range(
		pair: number,
		start: number,
		end: number,
		decision: Label,
		expectedAgentDecision?: Label,
	) {
		return this.request(`/pairs/${pair}/range`, "PUT", {
			start,
			end,
			decision,
			labeler_type: "HUMAN",
			expected_agent_decision: expectedAgentDecision ?? undefined,
			require_unannotated: expectedAgentDecision === null || undefined,
		});
	}
}

export const label = (decision: Label) =>
	decision === null ? "Unreviewed" : decision ? "Violates" : "No violation";
export const rangeText = (range: { start: number; end: number }) =>
	range.start === range.end
		? `L${range.start}`
		: `L${range.start}–${range.end}`;
export const probability = (confidence: number | null) =>
	confidence === null ? "" : `${Math.round(confidence * 100)}%`;
