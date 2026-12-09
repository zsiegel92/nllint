import {
	queryOptions,
	useMutation,
	useQuery,
	useQueryClient,
} from "@tanstack/react-query";
import {
	annotationHistoryKey,
	annotationQueueKey,
	reviewRunsKey,
	traceDetailsKey,
	tracePagesKey,
} from "./annotation-queries";
import type { z } from "zod";
import { candidatePageSchema } from "./api-schemas";
import {
	parseAsInteger,
	parseAsString,
	parseAsStringLiteral,
	useQueryStates,
} from "nuqs";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { probability } from "./api";
import { useAgentRequest } from "./agentic";
import type { Api, Key, Labeler, Project, Run } from "./api";
import { languageForPath, RuleDefinition } from "./code";
import { AnnotationSaving, SourceReview } from "./source-review";
import { Disclosure } from "./disclosure";
import { useReviewRun } from "./use-review-run";
import { gatewayQuery, navigation, rangeParam, tracePath } from "./navigation";
import { RulePicker } from "./rule-picker";
import { SelectColumn, SelectTable } from "./select-table";

const disagreementOptions = [
	{ value: "both", label: "Both agents disagree with pipeline" },
	{ value: "agent-only", label: "Explicit agent disagrees with pipeline" },
	{ value: "hosted-only", label: "Hosted agent disagrees with pipeline" },
] as const;
const sortOptions = [
	{ value: "leverage", label: "Review leverage" },
	{ value: "confidence-desc", label: "Highest pipeline confidence" },
	{ value: "confidence-asc", label: "Lowest pipeline confidence" },
	{ value: "newest", label: "Newest" },
] as const;

const reviewFilters = {
	project: parseAsString,
	key: parseAsInteger,
	rules: navigation.rules,
	filterAgent: navigation.filterAgent,
	agentRequest: navigation.agentRequest,
	disagreement: parseAsStringLiteral(
		disagreementOptions.map((option) => option.value),
	),
	sort: parseAsStringLiteral(
		sortOptions.map((option) => option.value),
	).withDefault("leverage"),
};

type CandidatePage = z.infer<typeof candidatePageSchema>;
type Candidate = CandidatePage["candidates"][number];
const pageSize = 20;

function candidateKey(candidate: Candidate) {
	return `${candidate.pair_id}:${candidate.start_line}:${candidate.end_line}`;
}

export function AcceleratedAnnotation({
	api,
	projects,
	keys,
	labelers,
	onError,
}: {
	api: Api;
	projects: Project[];
	keys: Key[];
	labelers: Labeler[];
	onError: (message: string) => void;
}) {
	const [
		{ project, key, rules, filterAgent, agentRequest, disagreement, sort },
		setFilters,
	] = useQueryStates(reviewFilters, { history: "push" });
	const [requestRevision, setRequestRevision] = useState(0);
	const refreshAfterRequest = useCallback(
		() => setRequestRevision((value) => value + 1),
		[],
	);
	const request = useAgentRequest(
		api,
		agentRequest,
		refreshAfterRequest,
		onError,
		false,
	);
	const scope = new URLSearchParams();
	if (project) scope.set("project", project);
	if (key !== null) scope.set("key_id", String(key));
	const search = JSON.stringify({
		reviewer: "human",
		project,
		key_id: key,
		rule_version: rules,
		agent_labeler_id: filterAgent,
		request_id: agentRequest,
		disagreement,
		sort,
	});

	return (
		<>
			<div className="page-heading">
				<h1>Accelerated annotation</h1>
			</div>
			{agentRequest !== null && (
				<div className="matrix-bar">
					<span role="status">
						Request #{agentRequest}
						{request
							? ` · ${request.counts.completed} completed · ${request.counts.pending} pending${request.counts.failed ? ` · ${request.counts.failed} failed` : ""}`
							: " · Loading status…"}
					</span>
					<button
						className="quiet"
						type="button"
						onClick={() => void setFilters({ agentRequest: null })}
					>
						Show all requests
					</button>
				</div>
			)}
			<Disclosure
				label="Review filters"
				defaultOpen={Boolean(
					project ||
						key ||
						rules.length ||
						filterAgent ||
						disagreement ||
						sort !== "leverage",
				)}
			>
				<SelectTable>
					<SelectColumn
						label="Disagreement"
						clearable
						value={disagreement}
						options={[...disagreementOptions]}
						noSelectionOverlayText="All disagreements"
						onChange={(disagreement) => void setFilters({ disagreement })}
					/>
					<SelectColumn
						label="Sort"
						value={sort}
						options={[...sortOptions]}
						onChange={(sort) => void setFilters({ sort })}
					/>
					<SelectColumn
						label="Project"
						clearable
						value={project}
						noSelectionOverlayText="All projects"
						options={projects.map((item) => ({
							value: item.name,
							label: item.name,
						}))}
						onChange={(project) => void setFilters({ project, rules: null })}
					/>
					<SelectColumn
						label="API key"
						clearable
						value={key}
						noSelectionOverlayText="All keys"
						options={keys.map((item) => ({ value: item.id, label: item.name }))}
						onChange={(key) => void setFilters({ key, rules: null })}
					/>
					<RulePicker
						api={api}
						scope={scope.toString()}
						multiple
						value={rules}
						onChange={(rules) => void setFilters({ rules })}
					/>
					<SelectColumn
						label="Hosted labeler"
						clearable
						value={filterAgent}
						noSelectionOverlayText="Any labeler"
						options={labelers.map((item) => ({
							value: item.id,
							label: item.name,
						}))}
						onChange={(filterAgent) => void setFilters({ filterAgent })}
					/>
				</SelectTable>
			</Disclosure>
			<AnnotationQueue
				key={search}
				api={api}
				search={search}
				onError={onError}
				requestPending={agentRequest !== null && !request?.done}
				requestRevision={requestRevision}
			/>
		</>
	);
}

function AnnotationQueue({
	api,
	search,
	onError,
	requestPending,
	requestRevision,
}: {
	api: Api;
	search: string;
	onError: (message: string) => void;
	requestPending: boolean;
	requestRevision: number;
}) {
	const queryClient = useQueryClient();
	const [offset, setOffset] = useState(0);
	const [skipped, setSkipped] = useState<Set<string>>(() => new Set());
	const [reviewed, setReviewed] = useState<Set<string>>(() => new Set());
	const actions = useRef<HTMLDivElement>(null);
	function candidatePage(offset: number) {
		return queryOptions({
			queryKey: [...annotationQueueKey, search, requestRevision, offset],
			queryFn: ({ signal }) =>
				api.json(
					"/accelerated-annotation/search",
					candidatePageSchema,
					"POST",
					{
						...JSON.parse(search),
						limit: pageSize,
						offset,
					},
					signal,
				),
		});
	}

	const queue = useQuery(candidatePage(offset));
	const batch = queue.data;
	const mutation = useMutation({
		mutationFn: ({
			candidate,
			decision,
		}: {
			candidate: Candidate;
			decision: boolean;
		}) =>
			api.range(
				candidate.pair_id,
				candidate.start_line,
				candidate.end_line,
				decision,
				candidate.agent_decision,
			),
		onSuccess: async (_, { candidate }) => {
			await queryClient.cancelQueries({ queryKey: annotationQueueKey });
			await queryClient.invalidateQueries({
				queryKey: annotationQueueKey,
				refetchType: "none",
			});
			try {
				await Promise.all([
					queryClient.fetchQuery(candidatePage(0)),
					queryClient.invalidateQueries({ queryKey: tracePagesKey }),
					queryClient.invalidateQueries({ queryKey: traceDetailsKey }),
					queryClient.invalidateQueries({ queryKey: reviewRunsKey }),
					queryClient.invalidateQueries({
						queryKey: [...annotationHistoryKey, candidate.pair_id],
					}),
				]);
			} catch (error) {
				onError(
					`Annotation saved, but the review queue could not refresh. ${(error as Error).message}`,
				);
			}
			setReviewed((previous) => new Set(previous).add(candidateKey(candidate)));
			setOffset(0);
		},
		onError: (error) => onError(error.message),
	});
	const busy = mutation.isPending;
	const pending = busy ? mutation.variables : undefined;
	const candidate =
		pending?.candidate ??
		batch?.candidates.find(
			(item) =>
				!skipped.has(candidateKey(item)) && !reviewed.has(candidateKey(item)),
		);
	const { run, error: sourceError } = useReviewRun(api, candidate?.run_id);

	useEffect(() => {
		if (queue.error) onError(queue.error.message);
	}, [onError, queue.error]);

	useEffect(() => {
		if (!candidate && batch?.more) setOffset((value) => value + pageSize);
	}, [batch, candidate]);

	function refresh() {
		setOffset(0);
		void queryClient.invalidateQueries({
			queryKey: [...annotationQueueKey, search],
		});
	}

	function save(decision: boolean) {
		if (!candidate || !run || busy) return;
		actions.current?.focus({ preventScroll: true });
		mutation.mutate({ candidate, decision });
	}

	return (
		<section className="annotation-queue" aria-label="Review queue">
			<div className="matrix-bar">
				<span role="status">
					{reviewed.size} reviewed · {skipped.size} skipped
				</span>
				<button
					className="quiet"
					type="button"
					disabled={busy}
					onClick={() => {
						setSkipped(new Set());
						refresh();
					}}
				>
					Refresh queue
				</button>
			</div>
			{candidate ? (
				<AnnotationCard
					key={candidateKey(candidate)}
					candidate={candidate}
					run={run}
					error={sourceError}
					busy={busy}
					onSave={save}
				/>
			) : queue.isError ? (
				<p className="empty">Could not load review candidates.</p>
			) : !batch || batch.more ? (
				<p className="empty" role="status">
					Loading review queue…
				</p>
			) : (
				<p className="empty" role="status">
					{requestPending
						? "Waiting for the hosted reviewer…"
						: "No eligible disagreements remaining."}
				</p>
			)}
			{/** biome-ignore lint/a11y/useSemanticElements: The labeled group or region preserves the existing layout and accessible semantics. */}
			<div
				className="annotation-actions"
				ref={actions}
				tabIndex={-1}
				role="group"
				aria-label="Save an annotation or skip"
				onKeyDown={(event) => {
					if (
						event.altKey ||
						event.ctrlKey ||
						event.metaKey ||
						event.shiftKey ||
						event.repeat ||
						!run ||
						busy
					)
						return;
					if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
						event.preventDefault();
						void save(event.key === "ArrowRight");
					}
				}}
			>
				<button
					type="button"
					disabled={busy || !run}
					aria-keyshortcuts="ArrowLeft"
					aria-pressed={pending ? !pending.decision : undefined}
					data-pending={pending?.decision === false}
					onClick={() => void save(false)}
				>
					Mark as no violation
				</button>
				<button
					type="button"
					className="primary"
					disabled={busy || !run}
					aria-keyshortcuts="ArrowRight"
					aria-pressed={pending ? pending.decision : undefined}
					data-pending={pending?.decision === true}
					onClick={() => void save(true)}
				>
					Mark as violation
				</button>
				<button
					type="button"
					className="quiet"
					disabled={busy || !candidate}
					onClick={() => {
						if (!candidate) return;
						actions.current?.focus({ preventScroll: true });
						setSkipped((values) =>
							new Set(values).add(candidateKey(candidate)),
						);
					}}
				>
					Skip candidate
				</button>
				<span className="annotation-queue-saving">
					{pending && <AnnotationSaving />}
				</span>
			</div>
		</section>
	);
}

function AnnotationCard({
	candidate,
	run,
	error,
	busy,
	onSave,
}: {
	candidate: Candidate;
	run?: Run;
	error?: string;
	busy: boolean;
	onSave: (decision: boolean) => void;
}) {
	const [language, setLanguage] = useState(() =>
		languageForPath(candidate.file_path),
	);
	const span = { start: candidate.start_line, end: candidate.end_line };
	const checked = run?.ranges.find(
		(range) => range.start === span.start && range.end === span.end,
	);
	const agent =
		!checked && candidate.hosted_decision && candidate.hosted_labeler_id
			? { id: candidate.hosted_labeler_id }
			: undefined;
	const reviewLink = gatewayQuery(
		tracePath(candidate.project, candidate.trace_id),
		{
			run: candidate.run_id,
			mode: "ranges",
			range: rangeParam({ ...span, agent }),
		},
	);

	return (
		<article className="annotation-card">
			<div className="panel-heading">
				<small>{candidate.project}</small>
				<Link to={reviewLink}>Open in Traces</Link>
			</div>
			{error ? (
				<p role="alert">{error}</p>
			) : !run ? (
				<p role="status">Loading source and rule…</p>
			) : (
				<div className="annotation-workspace">
					<SourceReview
						title={candidate.file_path}
						sourceText={run.source}
						cells={[run]}
						region={span}
						language={language}
						onLanguage={setLanguage}
						busy={busy}
						scrollAtRegionOnOpen
						makeAreaOutsideRegionCollapsible
						onDecisionSwipe={onSave}
						regionDecisions={[
							{
								name: "Pipeline",
								decision: candidate.pipeline_decision,
								confidence: checked?.confidence,
								text:
									!candidate.pipeline_decision &&
									checked?.model_decision == null
										? "No flagged range"
										: undefined,
							},
							{
								name: "Explicit agent",
								decision: candidate.agent_decision,
								reason:
									candidate.agent_decision === null
										? undefined
										: checked?.labeler_identity?.reason,
							},
							{
								name: candidate.hosted_labeler_name ?? "Hosted agent",
								trajectoryId: candidate.hosted_trajectory_id,
								decision: candidate.hosted_decision,
								text:
									candidate.hosted_decision === false
										? "No flagged range"
										: undefined,
							},
						]}
					/>
					<section className="annotation-rule" aria-label="Rule definition">
						<div className="source-tools">
							<h3>{candidate.rule_id}</h3>
							<small title="Pipeline file-check confidence">
								{candidate.file_confidence !== null &&
									`${probability(candidate.file_confidence)} file-check confidence`}
							</small>
						</div>
						<RuleDefinition rule={run.rule} />
					</section>
				</div>
			)}
		</article>
	);
}
