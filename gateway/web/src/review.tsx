import { useQuery } from "@tanstack/react-query";
import { annotationHistoryKey } from "./annotation-queries";
import type { AnnotationChange } from "./annotation-queries";
import {
	annotationHistorySchema,
	historySchema,
	providerHistorySchema,
	sourceSchema,
} from "./api-schemas";
import { AgentResults } from "./agentic";
import { useMemo, useState } from "react";
import * as ToggleGroup from "@radix-ui/react-toggle-group";
import { Eye, FilePenLine, Pencil } from "lucide-react";
import { Link } from "react-router";
import { CodeBlock, languageForPath, RuleDefinition } from "./code";
import type { Language } from "./code";
import { Disclosure } from "./disclosure";
import { findRangesPath, rangeParam } from "./navigation";
import { matchingReviewCells } from "./range-navigation";
import type { RangeNavigation } from "./range-navigation";
import { ReviewStages } from "./stage-selector";
import { TraceSelectionToggle } from "./trace-selection";
import { TooltipButton } from "./tooltip-button";
import {
	AnnotationVerdict,
	LabelButtons,
	RangeLink,
	rangeStatus,
	SourceReview,
} from "./source-review";
import { useReviewRun } from "./use-review-run";
import type { SaveRange } from "./source-review";
import { type Api, attribution, label, probability } from "./api";
import type {
	Cell,
	Label,
	Labeler,
	Mode,
	ProviderHistory,
	Range,
	ReviewMode,
	Trace,
	TraceSelection,
} from "./api";

function Verdict({
	decision,
	confidence,
}: {
	decision: Label;
	confidence?: number | null;
}) {
	return (
		<span
			className={`badge ${decision === null ? "neutral" : decision ? "violation" : "clear"}`}
		>
			{label(decision)}
			{confidence == null ? "" : ` · ${probability(confidence)}`}
		</span>
	);
}

function Stage({ cell }: { cell: Cell }) {
	return (
		<span
			className={`badge ${cell.stage === "failed" ? "violation" : "neutral"}`}
		>
			{
				{
					file: "Checking file",
					ranges: "Finding ranges",
					adjudication: "Checking ranges",
					failed: "Failed",
					ready: "No decision",
				}[cell.stage]
			}
		</span>
	);
}

function FileVerdict({ cell }: { cell: Cell }) {
	return cell.file_decision === null ? (
		<Stage cell={cell} />
	) : (
		<Verdict decision={cell.file_decision} confidence={cell.file_confidence} />
	);
}

type OpenReview = (
	trace: Trace,
	cell: Cell,
	view: ReviewMode,
	range?: Range,
) => void;
type SetFileLabel = (cell: Cell, decision: Label, rejectAll?: boolean) => void;

function FileFollowup({
	cell,
	save,
	busy,
}: {
	cell: Cell;
	save: SetFileLabel;
	busy: boolean;
}) {
	return (
		<div className="review-rule-followup">
			{cell.file_decision === true &&
				cell.file_label === false &&
				cell.ranges.some((range) => range.candidate) && (
					<button
						type="button"
						className="quiet"
						disabled={busy}
						onClick={() => save(cell, false, true)}
					>
						Mark all {cell.ranges.filter((range) => range.candidate).length}{" "}
						snippets as no violation
					</button>
				)}
			{cell.file_decision === false && cell.file_label === true && (
				<a
					href={findRangesPath(cell.run_id)}
					target="_blank"
					rel="noopener noreferrer"
				>
					Find and annotate ranges ↗
				</a>
			)}
		</div>
	);
}

function RangeResults({
	trace,
	cell,
	stages,
	open,
	language,
}: {
	trace: Trace;
	cell: Cell;
	stages: Mode[];
	open: OpenReview;
	language: Language;
}) {
	const showCandidates = stages.includes("ranges");
	const showChecked = stages.includes("adjudication");
	const ranges = cell.ranges.filter(
		(range) => showCandidates || (showChecked && range.model_decision !== null),
	);
	const inProgress =
		(showCandidates && cell.stage === "ranges") ||
		(showChecked && cell.stage === "adjudication");
	const noCandidates =
		showCandidates &&
		cell.ranges_checked &&
		!cell.ranges.some((range) => range.candidate);
	if (!ranges.length && !inProgress && !noCandidates) return null;
	return (
		<section className="stage-card">
			<div className="stage-card-heading">
				<strong>Ranges</strong>
				<TooltipButton
					className="icon-action"
					tooltip="Review ranges"
					aria-label={`Review ranges for ${cell.rule_id}`}
					onClick={() => open(trace, cell, "ranges")}
				>
					<Eye size={15} aria-hidden="true" />
				</TooltipButton>
			</div>
			{inProgress && (
				<small>
					<Stage cell={cell} />
				</small>
			)}
			{noCandidates && <small>Pipeline found no candidate ranges</small>}
			{ranges.map((range) => (
				<div className="stage-range" key={rangeParam(range)}>
					<RangeLink
						range={range}
						cell={cell}
						onClick={() => open(trace, cell, "ranges", range)}
					/>
					<small>{rangeStatus(range, showChecked)}</small>
					<AnnotationVerdict
						identity={range.labeler_identity}
						decision={range.annotation}
					/>
					{showChecked && range.model_decision !== null && range.preview && (
						<CodeBlock source={range.preview} language={language} />
					)}
				</div>
			))}
		</section>
	);
}

export function Matrix({
	traces,
	stages,
	agentOnly,
	open,
	openFile,
	onRule,
	languages,
	traceLink,
	selectedRules,
	agent,
	selected,
	onSelect,
	compareLink,
}: {
	traces: Trace[];
	stages: Mode[];
	agentOnly: boolean;
	open: OpenReview;
	openFile: (trace: Trace) => void;
	languages: Partial<Record<string, Language>>;
	traceLink: (trace: Trace) => string;
	selected: Set<string>;
	onSelect: (item: TraceSelection) => void;
	compareLink: (trace: Trace) => string;
	agent: {
		run: (ids: number[]) => void;
		labeler?: Labeler;
		busy: boolean;
		pendingRuns: Set<number>;
		labeledRuns: Set<number>;
	};
	onRule: (version: string) => void;
	selectedRules: string[];
}) {
	const visibleTraces = traces
		.map((trace) => ({
			...trace,
			cells: matchingReviewCells(trace, agentOnly),
		}))
		.filter((trace) => trace.cells.length > 0);
	if (!visibleTraces.length)
		return (
			<div className="empty">
				{agentOnly
					? "No agent results on this page."
					: "No traces match these filters."}
			</div>
		);
	const visibleStages = agentOnly ? [] : stages;
	const columns = [
		...new Map(
			visibleTraces.flatMap((trace) =>
				trace.cells.map(
					(cell) =>
						[cell.rule_version, { ...cell, project: trace.project }] as const,
				),
			),
		).values(),
	].sort(
		(left, right) =>
			left.rule_id.localeCompare(right.rule_id) ||
			left.rule_path.localeCompare(right.rule_path),
	);
	return (
		// biome-ignore lint/a11y/useSemanticElements: The labeled group or region preserves the existing layout and accessible semantics.
		<div
			className="trace-table"
			role="region"
			aria-label="Lint results"
			// biome-ignore lint/a11y/noNoninteractiveTabindex: Keyboard users need to focus this scrollable or interactive region.
			tabIndex={0}
		>
			<table>
				<thead>
					<tr>
						<th scope="col">File</th>
						{columns.map((column) => (
							<th scope="col" key={column.rule_version}>
								<button
									type="button"
									className="column-rule"
									aria-pressed={selectedRules.includes(column.rule_version)}
									onClick={() => onRule(column.rule_version)}
									title={column.rule_path}
								>
									{column.rule_id}
								</button>
								<small>
									{column.rule_path} · {column.rule_hash.slice(0, 8)}
								</small>
								<small>{column.project}</small>
							</th>
						))}
					</tr>
				</thead>
				<tbody>
					{visibleTraces.map((trace) => {
						const unlabeledRuns = [
							...new Set(trace.cells.map((cell) => cell.run_id)),
						].filter((id) => !agent.labeledRuns.has(id));
						return (
							<tr key={trace.id}>
								<th scope="row">
									<Link className="file-name" to={traceLink(trace)}>
										{trace.file_path}
									</Link>
									<div className="file-actions">
										<button
											type="button"
											className="text-button"
											aria-label={`View file ${trace.file_path}`}
											onClick={() => openFile(trace)}
										>
											View file
										</button>
										{!agentOnly &&
											agent.labeler &&
											unlabeledRuns.length > 0 && (
												<button
													type="button"
													disabled={agent.busy}
													onClick={() => agent.run(unlabeledRuns)}
												>
													Queue remaining rules
												</button>
											)}
										<Link className="text-button" to={compareLink(trace)}>
											Compare revisions
										</Link>
									</div>
									<small>
										{trace.project} · {trace.key_name}
									</small>
									<small>{new Date(trace.created_at).toLocaleString()}</small>
								</th>
								{columns.map((column) => {
									const cell = trace.cells.find(
										(item) => item.rule_version === column.rule_version,
									);
									if (!cell)
										return (
											<td key={column.rule_version} className="void-cell">
												—
											</td>
										);
									const language =
										languages[trace.id] ?? languageForPath(trace.file_path);
									const labeling = agent.pendingRuns.has(cell.run_id);
									const agentAction = agent.labeler
										? `${labeling ? "Labeling with" : "Queue labeling with"} ${agent.labeler.name} · ${agent.labeler.model}`
										: "Set up an agent labeler";
									return (
										<td
											key={column.rule_version}
											className={agentOnly ? undefined : "trace-run-cell"}
										>
											{visibleStages.includes("files") && (
												<section className="stage-card">
													<div className="stage-card-heading">
														<strong>File-level check</strong>
														<TooltipButton
															className="icon-action"
															tooltip="Review file decision"
															aria-label={`Review file decision for ${cell.rule_id}`}
															onClick={() => open(trace, cell, "files")}
														>
															<Pencil size={14} aria-hidden="true" />
														</TooltipButton>
													</div>
													<div className="pipeline-verdict">
														<FileVerdict cell={cell} />
													</div>
												</section>
											)}
											{visibleStages.includes("files") && (
												<AnnotationVerdict
													identity={cell.labeler_identity}
													decision={cell.file_label}
												/>
											)}
											{!agentOnly && (
												<RangeResults
													trace={trace}
													cell={cell}
													stages={visibleStages}
													language={language}
													open={open}
												/>
											)}
											<AgentResults
												cell={cell}
												open={(range) => open(trace, cell, "ranges", range)}
											/>
											{!agentOnly && (
												<div className="trace-cell-actions">
													<TraceSelectionToggle
														label={`${cell.rule_id} for ${trace.file_path}`}
														selected={selected.has(
															`${trace.id}:${cell.run_id}`,
														)}
														onChange={() =>
															onSelect({
																trace_id: trace.id,
																run_id: cell.run_id,
															})
														}
													/>
													{!agent.labeledRuns.has(cell.run_id) && (
														<TooltipButton
															className="trace-cell-action trace-cell-labeler"
															aria-label={`${agentAction} for ${cell.rule_id} in ${trace.file_path}`}
															aria-busy={labeling}
															tooltip={
																agent.busy && !labeling
																	? "Wait for the current labeling request to finish"
																	: agentAction
															}
															disabled={agent.busy}
															onClick={() => agent.run([cell.run_id])}
														>
															{labeling ? (
																<span className="spinner" aria-hidden="true" />
															) : (
																<FilePenLine size={17} aria-hidden="true" />
															)}
														</TooltipButton>
													)}
												</div>
											)}
										</td>
									);
								})}
							</tr>
						);
					})}
				</tbody>
			</table>
		</div>
	);
}

function ProviderRequestList({ history }: { history: ProviderHistory }) {
	return (
		<section>
			<p>Settings version {history.settings_version_id}</p>
			{(["decision", "ranges"] as const).map((kind) => (
				<div key={kind}>
					<strong>{kind === "decision" ? "Decisions" : "Ranges"}</strong>
					{" · "}
					{history.settings[kind].model}
					{history.settings[kind].service_tier &&
						` · ${history.settings[kind].service_tier}`}
					<small> {history.settings[kind].base_url}</small>
				</div>
			))}
			{history.requests.length === 0 && (
				<p className="muted">No provider requests recorded for this run.</p>
			)}
			{history.requests.map((item) => (
				<Disclosure
					key={item.id}
					label={
						<>
							{
								{
									file: "File decision",
									ranges: "Range suggestions",
									adjudication: "Range checks",
								}[item.stage]
							}
							{" · "}
							{item.reused
								? "Reused request"
								: (item.http_status ??
									item.transport_error ??
									"Outcome pending")}
							{" · "}
							{new Date(item.started_at).toLocaleString()}
						</>
					}
				>
					{item.resolved_model && (
						<div>
							Served by {item.resolved_model}
							{item.resolved_service_tier && ` · ${item.resolved_service_tier}`}
						</div>
					)}
					{item.question_count !== null && (
						<div>Questions sent {item.question_count}</div>
					)}
					{item.usage && (
						<CodeBlock
							source={JSON.stringify(item.usage, null, 2)}
							language="json"
						/>
					)}
				</Disclosure>
			))}
		</section>
	);
}

const ruleDetailLabels = {
	definition: "Rule",
	history: "Rule history",
	provider: "Provider requests",
	annotations: "Annotation history",
} as const;
type RuleDetail = keyof typeof ruleDetailLabels;

function RuleDetails({
	api,
	trace,
	cell,
	tab,
	refresh,
	loadedRun,
}: {
	api: Api;
	trace: Trace;
	cell: Cell;
	tab: RuleDetail;
	refresh: () => void;
	loadedRun?: ReturnType<typeof useReviewRun>;
}) {
	const wantsRun = tab === "definition" || tab === "provider";
	const fetchedRun = useReviewRun(
		api,
		wantsRun && !loadedRun ? cell.run_id : undefined,
	);
	const { run, error: runError } = loadedRun ?? fetchedRun;
	const [eventPage, setEventPage] = useState(0);
	const history = useQuery({
		queryKey: ["rule-history", trace.project_id, cell.rule_path],
		queryFn: ({ signal }) =>
			api.json(
				`/history?${new URLSearchParams({ project_id: String(trace.project_id), rule: cell.rule_path })}`,
				historySchema,
				"GET",
				undefined,
				signal,
			),
		enabled: tab === "history",
	});
	const annotationHistory = useQuery({
		queryKey: [...annotationHistoryKey, cell.pair_id, eventPage],
		queryFn: ({ signal }) =>
			api.json(
				`/pairs/${cell.pair_id}/history?offset=${eventPage * 30}`,
				annotationHistorySchema,
				"GET",
				undefined,
				signal,
			),
		enabled: tab === "annotations",
	});
	const providerHistory = useQuery({
		queryKey: ["provider-history", cell.run_id],
		queryFn: ({ signal }) =>
			api.json(
				`/runs/${cell.run_id}/provider-requests`,
				providerHistorySchema,
				"GET",
				undefined,
				signal,
			),
		enabled: tab === "provider",
	});
	const events = annotationHistory.data;
	const provider = providerHistory.data;
	const detailsError =
		tab === "history"
			? history.error
			: tab === "annotations"
				? annotationHistory.error
				: tab === "provider"
					? providerHistory.error
					: undefined;
	const [retryError, setRetryError] = useState("");
	const error = retryError || detailsError?.message;

	const otherVersions = history.data?.filter(
		(item) => item.rule_hash !== cell.rule_hash,
	);
	return (
		<div className="rule-card-content">
			{tab === "provider" && run?.automatic_review && (
				<section>
					<h3>Automatic {run.automatic_review.kind} review</h3>
					<p>
						{run.automatic_review.agent} · {run.automatic_review.status}{" "}
						{run.automatic_review.error}
					</p>
					{run.automatic_review.decisions.length > 0 && (
						<ul>
							{run.automatic_review.decisions.map((d) => (
								<li key={`${d.start}-${d.end}`}>
									L{d.start}–{d.end} · {label(d.violates)}
								</li>
							))}
						</ul>
					)}
				</section>
			)}
			{tab === "provider" && run?.langfuse_url && (
				<a href={run.langfuse_url} target="_blank" rel="noreferrer">
					Langfuse ↗
				</a>
			)}
			{(error || (wantsRun && !loadedRun && runError)) && (
				<p role="alert" className="error">
					{error || runError}
				</p>
			)}
			{cell.stage === "failed" && (
				<div className="error">
					Processing failed{cell.error ? ` · ${cell.error}` : ""}.{" "}
					<button
						type="button"
						onClick={() =>
							api
								.request(`/runs/${cell.run_id}/retry`, "POST")
								.then(refresh)
								.catch((error) => setRetryError(error.message))
						}
					>
						Retry
					</button>
				</div>
			)}
			{tab === "definition" &&
				(run ? (
					<RuleDefinition rule={run.rule} />
				) : (
					!runError && <p role="status">Loading rule…</p>
				))}
			{tab === "history" &&
				(otherVersions ? (
					otherVersions.length > 0 ? (
						otherVersions.map((item) => (
							<Disclosure
								key={`${item.project}-${item.rule_hash}`}
								label={`${item.project} · ${new Date(item.first_seen).toLocaleDateString()} · ${item.rule_hash.slice(0, 8)}`}
							>
								<CodeBlock source={item.rule} language="markdown" />
							</Disclosure>
						))
					) : (
						<p className="muted">Only the current version is recorded.</p>
					)
				) : (
					<p role="status">Loading rule history…</p>
				))}
			{tab === "annotations" &&
				(events ? (
					<section>
						{events.events.length ? (
							<ul>
								{events.events.map((event) => (
									<li key={event.id}>
										{event.start === null
											? "File"
											: `L${event.start}–${event.end}`}{" "}
										·{" "}
										{event.decision === null
											? "Cleared"
											: label(event.decision)}{" "}
										· {attribution(event.labeler_identity, true)}
										<small>
											{" "}
											{new Date(event.created_at).toLocaleString()}
										</small>
									</li>
								))}
							</ul>
						) : (
							<p>No annotation changes recorded yet.</p>
						)}
						{eventPage > 0 && (
							<button type="button" onClick={() => setEventPage(eventPage - 1)}>
								Newer edits
							</button>
						)}
						{events.more && (
							<button type="button" onClick={() => setEventPage(eventPage + 1)}>
								Older edits
							</button>
						)}
					</section>
				) : (
					<p role="status">Loading annotation history…</p>
				))}
			{tab === "provider" &&
				(provider ? (
					<ProviderRequestList history={provider} />
				) : (
					<p role="status">Loading requests…</p>
				))}
		</div>
	);
}

function RuleCard({
	api,
	trace,
	cell,
	focused,
	canAnnotate,
	saveFile,
	busy,
	pendingAnnotation,
	refresh,
	loadedRun,
}: {
	api: Api;
	trace: Trace;
	cell: Cell;
	focused: boolean;
	canAnnotate: boolean;
	saveFile: SetFileLabel;
	busy: boolean;
	pendingAnnotation?: AnnotationChange;
	refresh: () => void;
	loadedRun?: ReturnType<typeof useReviewRun>;
}) {
	const pending =
		pendingAnnotation?.kind === "file" &&
		pendingAnnotation.pairId === cell.pair_id
			? pendingAnnotation.decision
			: undefined;
	const [tab, setTab] = useState<RuleDetail | "">(focused ? "definition" : "");
	return (
		<section className="review-rule">
			<div className="review-rule-header">
				<div className="review-rule-summary">
					<span className="review-rule-name">
						<strong>{cell.rule_id}</strong>
						<small>{cell.rule_path}</small>
					</span>
					<span className="pipeline-verdict">
						<small>File-level check</small>
						<FileVerdict cell={cell} />
					</span>
				</div>
				<ToggleGroup.Root
					className="rule-detail-pills"
					type="single"
					value={tab}
					aria-label={`Details for ${cell.rule_id}`}
					onValueChange={(value) => setTab(value as RuleDetail | "")}
				>
					{Object.entries(ruleDetailLabels).map(([value, title]) => (
						<ToggleGroup.Item key={value} value={value}>
							{title}
						</ToggleGroup.Item>
					))}
				</ToggleGroup.Root>
			</div>
			{canAnnotate && (
				<LabelButtons
					active={cell.file_label}
					pending={pending}
					disabled={busy}
					save={(decision) => saveFile(cell, decision)}
				/>
			)}
			<AnnotationVerdict
				identity={cell.labeler_identity}
				decision={cell.file_label}
				pending={pending}
				reserveSpace={canAnnotate}
			/>
			{canAnnotate && <FileFollowup cell={cell} save={saveFile} busy={busy} />}
			<AgentResults cell={cell} />
			{tab && (
				<RuleDetails
					key={tab}
					api={api}
					trace={trace}
					cell={cell}
					tab={tab}
					refresh={refresh}
					loadedRun={loadedRun}
				/>
			)}
		</section>
	);
}

export function ReviewPanel({
	api,
	trace,
	cell,
	mode,
	close,
	refresh,
	saveFile,
	saveRange,
	busy,
	pendingAnnotation,
	language,
	onLanguage,
	onMode,
	selectedRange,
	onRange,
	navigateRanges,
	navigationPending,
	onAllRules,
}: {
	api: Api;
	trace: Trace;
	cell?: Cell;
	mode: ReviewMode;
	close: () => void;
	refresh: () => void;
	saveFile: SetFileLabel;
	saveRange: SaveRange;
	busy: boolean;
	pendingAnnotation?: AnnotationChange;
	language: Language;
	onLanguage: (language: Language) => void;
	onMode: (mode: ReviewMode) => void;
	selectedRange: string | null;
	onRange: (range: Range) => void;
	navigateRanges: (cell: Cell, range: Range) => RangeNavigation;
	navigationPending: boolean;
	onAllRules: () => void;
}) {
	const traceSource = useQuery({
		queryKey: ["trace-source", trace.id],
		queryFn: ({ signal }) =>
			api.json(
				`/traces/${encodeURIComponent(trace.id)}/source`,
				sourceSchema,
				"GET",
				undefined,
				signal,
			),
		enabled: !cell,
		staleTime: Infinity,
	});
	const loadedRun = useReviewRun(api, cell?.run_id);
	const source = cell ? loadedRun.run?.source : traceSource.data?.source;
	const error = cell ? loadedRun.error : traceSource.error?.message;
	const cells = useMemo(
		() => (cell ? [cell] : trace.cells),
		[cell, trace.cells],
	);

	return (
		<aside className="review-panel" aria-label="Review">
			<div className="panel-heading review-title">
				<div>
					<small>{trace.project}</small>
					<h2>{trace.file_path}</h2>
					{cell && <small>{cell.rule_id}</small>}
				</div>
				<button
					type="button"
					className="review-close"
					aria-label="Close review"
					onClick={close}
				>
					×
				</button>
			</div>
			<div className="panel-heading">
				<ReviewStages mode={mode} onChange={onMode} />
				{cell && (
					<button type="button" className="text-button" onClick={onAllRules}>
						All rules
					</button>
				)}
			</div>
			{error && (
				<p role="alert" className="error">
					{error}
				</p>
			)}
			{source === undefined && !error && <p role="status">Loading source…</p>}
			{source !== undefined && (
				<SourceReview
					key={mode}
					title={trace.file_path}
					sourceText={source}
					scrollAtRegionOnOpen
					cells={mode === "ranges" ? cells : []}
					language={language}
					onLanguage={onLanguage}
					focus={
						mode === "ranges" && cell ? (selectedRange ?? undefined) : undefined
					}
					onFocus={cell && mode === "ranges" ? onRange : undefined}
					navigateRanges={mode === "ranges" ? navigateRanges : undefined}
					navigationPending={navigationPending}
					save={saveRange}
					canEdit={mode === "ranges"}
					busy={busy}
					pendingAnnotation={pendingAnnotation}
				/>
			)}
			{mode === "ranges" &&
				cells.every(
					(item) =>
						!item.ranges.length &&
						!item.agentic_labels.some((agent) => agent.ranges.length),
				) && (
					<p className="muted">
						{cells.some(
							(item) => item.stage !== "ready" && item.stage !== "failed",
						)
							? "Ranges are still processing."
							: "No ranges recorded."}
					</p>
				)}
			{cells.map((item) => (
				<RuleCard
					key={item.run_id}
					api={api}
					trace={trace}
					cell={item}
					focused={Boolean(cell)}
					canAnnotate={mode === "files"}
					saveFile={saveFile}
					busy={busy}
					pendingAnnotation={pendingAnnotation}
					refresh={refresh}
					loadedRun={cell ? loadedRun : undefined}
				/>
			))}
		</aside>
	);
}
