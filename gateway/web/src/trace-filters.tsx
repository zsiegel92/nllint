import type { z } from "zod";
import { searchOptionsSchema } from "./api-schemas";
import type { useQueryStates } from "nuqs";
import { useEffect, useState } from "react";
import { useNavigate } from "react-router";
import { annotationSources } from "./api";
import type { Api, Key, Labeler, Project } from "./api";
import { Disclosure } from "./disclosure";
import {
	closedReview,
	evaluationSplits,
	gatewayQuery,
	type navigation,
	tracePath,
} from "./navigation";
import { RulePicker } from "./rule-picker";
import { SelectColumn, SelectTable } from "./select-table";

type TraceQuery = ReturnType<typeof useQueryStates<typeof navigation>>;
type SearchOptions = z.infer<typeof searchOptionsSchema>;

const splitOptions = evaluationSplits.map((value) => ({
	value,
	label: value.charAt(0).toUpperCase() + value.slice(1),
}));
const reviewerOptions = Object.entries(annotationSources).map(
	([value, label]) => ({ value, label }),
);
const matchOptions = [
	{ value: "all", label: "Match all" },
	{ value: "any", label: "Match any" },
] as const;

export function traceSearchQuery(scope: URLSearchParams, query: TraceQuery[0]) {
	const key = scope.get("key_id");
	return {
		key_id: key ? Number(key) : undefined,
		project: scope.get("project"),
		trace_id: scope.get("trace_id"),
		rule_version: scope.getAll("rule_version"),
		issues: query.issues,
		match: query.match,
		sort: query.sort,
		path: query.pathContains.trim() || null,
		source_text: query.sourceContains.trim() || null,
		min_confidence:
			query.minConfidence === "" ? null : Number(query.minConfidence),
		max_confidence:
			query.maxConfidence === "" ? null : Number(query.maxConfidence),
		agent_labeler_id: query.filterAgent,
		peer_labeler_id: query.peerAgent,
		reviewer_origin: query.reviewerOrigin || null,
		split: query.split,
	};
}

export function TraceFilters({
	api,
	query,
	setQuery,
	project,
	projects,
	keys,
	labelers,
	ruleScope,
	onError,
}: {
	api: Api;
	query: TraceQuery[0];
	setQuery: TraceQuery[1];
	project: string;
	projects: Project[];
	keys: Key[];
	labelers: Labeler[];
	ruleScope: string;
	onError: (message: string) => void;
}) {
	const navigate = useNavigate();
	const [options, setOptions] = useState<SearchOptions | null>();
	const { sort, key, issues, rules } = query;
	const hasAdvancedFilters = Boolean(
		query.pathContains ||
			query.sourceContains ||
			query.filterAgent ||
			query.peerAgent ||
			query.reviewerOrigin ||
			query.minConfidence ||
			query.maxConfidence,
	);
	const [expanded, setExpanded] = useState(hasAdvancedFilters);
	useEffect(() => {
		if (hasAdvancedFilters) setExpanded(true);
	}, [hasAdvancedFilters]);
	useEffect(() => {
		let active = true;
		api
			.json("/trace-search-options", searchOptionsSchema)
			.then((result) => {
				if (active) setOptions(result);
			})
			.catch((error) => {
				if (active) {
					setOptions(null);
					onError(error.message);
				}
			});
		return () => {
			active = false;
		};
	}, [api, onError]);

	const comparePeers =
		issues.includes("agent-agent-disagreements") ||
		sort === "disagreement" ||
		sort === "active";
	const compareAgent =
		comparePeers ||
		[
			"agent-disagreements",
			"agent-review-disagreements",
			"agent-unlabeled",
		].some((filter) => issues.includes(filter));
	const compareReviewer =
		sort === "disagreement" ||
		issues.includes("disagreements") ||
		issues.includes("agent-review-disagreements");
	const agents = labelers.map((item) => ({
		value: item.id,
		label: item.name,
		detail: item.model,
	}));
	const catalogStatus =
		options === undefined
			? "Loading options…"
			: options === null
				? "Could not load options"
				: undefined;
	const showComparisons =
		compareAgent ||
		compareReviewer ||
		query.filterAgent ||
		query.peerAgent ||
		query.reviewerOrigin;
	const primary = (
		<SelectTable>
			<SelectColumn
				label="Find"
				multiple
				clearable
				value={issues}
				options={options?.issues ?? []}
				emptyText={catalogStatus}
				noSelectionOverlayText="All traces"
				toolbar={
					issues.length > 1 && (
						// biome-ignore lint/a11y/useSemanticElements: The labeled group or region preserves the existing layout and accessible semantics.
						<div
							className="find-match"
							role="group"
							aria-label="Combine Find filters on the same rule run"
						>
							{matchOptions.map(({ value, label }) => (
								<button
									type="button"
									key={value}
									aria-pressed={query.match === value}
									onClick={() => void setQuery({ match: value, page: null })}
								>
									{label}
								</button>
							))}
						</div>
					)
				}
				onChange={(next) =>
					void setQuery({
						issues: next,
						page: null,
						sort:
							sort === "relevance" && !issues.length
								? (options?.issues.find((item) => item.value === next[0])
										?.preferredSort ?? sort)
								: sort,
					})
				}
			/>
			<SelectColumn
				label="Sort"
				value={sort}
				options={options?.sorts ?? []}
				emptyText={catalogStatus}
				onChange={(next) => void setQuery({ sort: next, page: null })}
			/>
			<SelectColumn
				label="Project"
				clearable
				value={project || null}
				noSelectionOverlayText="All projects"
				options={projects.map((item) => ({
					value: item.name,
					label: item.name,
				}))}
				onChange={(next) =>
					void navigate(
						gatewayQuery(tracePath(next ?? undefined), {
							...query,
							...closedReview,
							rules: null,
							page: null,
						}),
					)
				}
			/>
			<SelectColumn
				label="API key"
				clearable
				value={key || null}
				noSelectionOverlayText="All keys"
				options={keys.map((item) => ({
					value: String(item.id),
					label: item.name,
				}))}
				onChange={(next) => void setQuery({ key: next, page: null })}
			/>
			<RulePicker
				api={api}
				scope={ruleScope}
				multiple
				value={rules}
				onChange={(rules) => void setQuery({ rules, page: null })}
			/>
			<SelectColumn
				label="Evaluation split"
				clearable
				value={query.split}
				options={splitOptions}
				noSelectionOverlayText="All splits"
				onChange={(split) => void setQuery({ split, page: null })}
			/>
		</SelectTable>
	);

	return (
		<section className="trace-search" aria-label="Search Traces">
			<Disclosure
				label="Search Traces"
				open={expanded}
				onOpenChange={setExpanded}
				preview={primary}
			>
				{Boolean(showComparisons) && (
					<SelectTable>
						{(compareAgent || query.filterAgent) && (
							<SelectColumn
								label="Agent labeler"
								clearable
								value={query.filterAgent}
								options={agents}
								noSelectionOverlayText="Any agent"
								onChange={(filterAgent) =>
									void setQuery({
										filterAgent,
										peerAgent:
											filterAgent === query.peerAgent ? null : query.peerAgent,
										page: null,
									})
								}
							/>
						)}
						{(comparePeers || query.peerAgent) && (
							<SelectColumn
								label="Compare against labeler"
								clearable
								value={query.peerAgent}
								options={agents.filter(
									(item) => item.value !== query.filterAgent,
								)}
								noSelectionOverlayText="Any different agent"
								onChange={(peerAgent) =>
									void setQuery({ peerAgent, page: null })
								}
							/>
						)}
						{(compareReviewer || query.reviewerOrigin) && (
							<SelectColumn
								label="Annotation source"
								clearable
								value={query.reviewerOrigin || null}
								options={reviewerOptions}
								noSelectionOverlayText="Any source"
								onChange={(reviewerOrigin) =>
									void setQuery({ reviewerOrigin, page: null })
								}
							/>
						)}
					</SelectTable>
				)}
				<h3 className="trace-advanced-title">Advanced filters</h3>
				<div className="filters">
					<label>
						File path contains
						<input
							maxLength={500}
							value={query.pathContains}
							onChange={(event) =>
								void setQuery(
									{ pathContains: event.target.value, page: null },
									{ history: "replace" },
								)
							}
						/>
					</label>
					<label>
						Source text contains
						<input
							maxLength={500}
							value={query.sourceContains}
							onChange={(event) =>
								void setQuery(
									{ sourceContains: event.target.value, page: null },
									{ history: "replace" },
								)
							}
						/>
					</label>
					<label>
						Min. file-check confidence
						<input
							type="number"
							min={0}
							max={1}
							step={0.01}
							value={query.minConfidence}
							onChange={(event) =>
								void setQuery(
									{ minConfidence: event.target.value, page: null },
									{ history: "replace" },
								)
							}
						/>
					</label>
					<label>
						Max. file-check confidence
						<input
							type="number"
							min={0}
							max={1}
							step={0.01}
							value={query.maxConfidence}
							onChange={(event) =>
								void setQuery(
									{ maxConfidence: event.target.value, page: null },
									{ history: "replace" },
								)
							}
						/>
					</label>
				</div>
			</Disclosure>
		</section>
	);
}
