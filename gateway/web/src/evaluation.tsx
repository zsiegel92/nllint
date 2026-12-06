import type { z } from "zod";
import {
	alignmentSchema,
	evalSetSchema,
	evalSetsSchema,
	extendEvalSetSchema,
	requestIdSchema,
	scoreSchema,
} from "./api-schemas";
import { Fragment, useEffect, useId, useMemo, useState } from "react";
import type { FormEvent } from "react";
import { Download, Plus } from "lucide-react";
import { probability } from "./api";
import { parseAsInteger, useQueryState } from "nuqs";
import { useAgentRequest } from "./agentic";
import type { Api, Labeler, Project } from "./api";
import { Link } from "react-router";
import {
	evaluationSplits,
	gatewayQuery,
	sectionPaths,
	tracePath,
} from "./navigation";
import { RulePicker } from "./rule-picker";
import { SelectColumn, SelectTable } from "./select-table";
import { TraceSelectionPanel } from "./trace-selection";
import type { TraceSelectionActions } from "./trace-selection";
import {
	Combobox,
	ComboboxContent,
	ComboboxInput,
	ComboboxItem,
	ComboboxList,
	ComboboxSeparator,
} from "./ui/combobox";

type EvalSet = z.infer<typeof evalSetSchema>;
type AnnotationSource = "human" | "mcp";
type Span = { start: number; end: number };
type Score = z.infer<typeof scoreSchema>;

type DatasetChoice = number | "new";

function DatasetPicker({
	datasets,
	value,
	disabled,
	loading,
	onChange,
}: {
	datasets: EvalSet[];
	value: DatasetChoice | null;
	disabled: boolean;
	loading: boolean;
	onChange: (choice: DatasetChoice | null, search?: string) => void;
}) {
	const id = useId();
	const [search, setSearch] = useState<string | null>(null);
	const options = useMemo<{ value: DatasetChoice; label: string }[]>(
		() => [
			...datasets.map((item) => ({ value: item.id, label: item.name })),
			{ value: "new", label: "Create a new dataset" },
		],
		[datasets],
	);
	const selected = options.find((option) => option.value === value) ?? null;
	return (
		<div className="dataset-picker">
			<label htmlFor={id}>Dataset</label>
			<Combobox
				items={options}
				value={selected}
				inputValue={search ?? selected?.label ?? ""}
				disabled={disabled}
				autoHighlight
				filter={(option, query) =>
					option.value === "new" ||
					option.label.toLowerCase().includes(query.trim().toLowerCase())
				}
				onInputValueChange={(text, details) => {
					if (
						details.reason === "input-change" ||
						details.reason === "input-clear"
					) {
						setSearch(text);
						if (value !== null) onChange(null);
					}
				}}
				onValueChange={(option) => {
					onChange(option?.value ?? null, search?.trim());
					setSearch(null);
				}}
			>
				<ComboboxInput
					id={id}
					placeholder={loading ? "Loading datasets…" : "Search datasets"}
					maxLength={120}
				/>
				<ComboboxContent>
					<ComboboxList aria-label="Datasets">
						{(option: (typeof options)[number]) => (
							<Fragment key={option.value}>
								{option.value === "new" && <ComboboxSeparator />}
								<ComboboxItem
									value={option}
									data-create={option.value === "new" || undefined}
								>
									{option.value === "new" && (
										<Plus size={16} aria-hidden="true" />
									)}
									<span>{option.label}</span>
								</ComboboxItem>
							</Fragment>
						)}
					</ComboboxList>
				</ComboboxContent>
			</Combobox>
		</div>
	);
}

export function BuildDataset({
	api,
	selection,
	onError,
}: {
	api: Api;
	selection: TraceSelectionActions;
	onError: (message: string) => void;
}) {
	const [datasets, setDatasets] = useState<EvalSet[]>([]);
	const [choice, setChoice] = useState<DatasetChoice | null>(null);
	const [name, setName] = useState("");
	const [status, setStatus] = useState("");
	const [open, setOpen] = useState(false);
	const [loading, setLoading] = useState(false);
	const [busy, setBusy] = useState(false);
	useEffect(() => {
		if (!open || !loading || busy) return;
		let active = true;
		api
			.json("/eval-sets", evalSetsSchema)
			.then((rows) => {
				if (active) setDatasets(rows);
			})
			.catch((error) => {
				if (active) onError(error.message);
			})
			.finally(() => {
				if (active) setLoading(false);
			});
		return () => {
			active = false;
		};
	}, [api, busy, loading, onError, open]);
	const canSave =
		!busy &&
		!loading &&
		choice !== null &&
		(choice !== "new" || Boolean(name.trim()));
	async function saveSet(event: FormEvent) {
		event.preventDefault();
		if (!canSave || choice === null) return;
		setBusy(true);
		setStatus("");
		try {
			const examples = selection.items;
			if (choice === "new") {
				const set = await api.json("/eval-sets", evalSetSchema, "POST", {
					name: name.trim(),
					examples,
				});
				setDatasets((current) => [
					set,
					...current.filter((item) => item.id !== set.id),
				]);
				setChoice(set.id);
				setName("");
				setStatus(
					`Saved ${set.examples} ${set.examples === 1 ? "run" : "runs"} to ${set.name}`,
				);
			} else {
				const set = await api.json(
					`/eval-sets/${choice}/examples`,
					extendEvalSetSchema,
					"POST",
					{ examples },
				);
				setDatasets((current) =>
					current.map((item) => (item.id === set.id ? set : item)),
				);
				setStatus(
					set.added > 0
						? `Added ${set.added} ${set.added === 1 ? "run" : "runs"} to ${set.name}`
						: `These runs are already in ${set.name}`,
				);
			}
		} catch (error) {
			onError((error as Error).message);
		} finally {
			setBusy(false);
		}
	}
	return (
		<TraceSelectionPanel
			title="Build dataset"
			selection={selection}
			detailsTitle="Save dataset"
			onOpenChange={(next) => {
				setLoading(next);
				setOpen(next);
			}}
		>
			{selection.items.length > 0 && (
				<>
					<form className="create-project dataset-save-form" onSubmit={saveSet}>
						<DatasetPicker
							datasets={datasets}
							value={choice}
							disabled={busy || loading}
							loading={loading}
							onChange={(next, search) => {
								setChoice(next);
								setStatus("");
								if (next === "new" && search) setName(search);
							}}
						/>
						{choice === "new" && (
							<label>
								Dataset name
								<input
									required
									maxLength={120}
									value={name}
									disabled={busy}
									onChange={(event) => setName(event.target.value)}
								/>
							</label>
						)}
						<button type="submit" className="primary" disabled={!canSave}>
							{choice === "new" ? "Create dataset" : "Save to dataset"}
						</button>
					</form>
					{status && (
						<p role="status">
							{status} · <Link to={sectionPaths.datasets}>View datasets</Link>
						</p>
					)}
				</>
			)}
		</TraceSelectionPanel>
	);
}

const fileLabels = {
	tp: "True positives",
	fp: "False positives",
	tn: "True negatives",
	fn: "False negatives",
	missing: "Missing",
	failed: "Failed",
	incomplete: "Incomplete",
	unlabeled: "Unlabeled",
} satisfies Record<Score["examples"][number]["outcome"], string>;

const fileOutcomes = [
	"tp",
	"fp",
	"tn",
	"fn",
	"missing",
	"failed",
	"incomplete",
] as const;
const rangeOutcomes = ["tp", "fp", "fn"] as const;
const metricLabels = [
	["precision", "Precision"],
	["recall", "Recall"],
	["f1", "F1"],
] as const;
function Metrics({ values }: { values: Score["file_metrics"] }) {
	return (
		<p>
			{metricLabels
				.map(([metric, label]) => {
					const value = values[metric];
					return `${label} ${value === null ? "—" : `${(value * 100).toFixed(1)}%`}`;
				})
				.join(" · ")}
		</p>
	);
}
function spans(items: Span[] | null) {
	return items?.length
		? items
				.map(
					(item) =>
						`L${item.start}${item.end === item.start ? "" : `–${item.end}`}`,
				)
				.join(", ")
		: "";
}

function DatasetDownload({ dataset }: { dataset: EvalSet }) {
	const [source, setSource] = useState<AnnotationSource | "">("");
	const query = source
		? `?${new URLSearchParams({ reviewer_origin: source })}`
		: "";
	return (
		<div className="dataset-export-options">
			<select
				aria-label={`Annotations to export for ${dataset.name}`}
				value={source}
				onChange={(event) =>
					setSource(event.target.value as AnnotationSource | "")
				}
			>
				<option value="">
					{dataset.has_frozen ? "Saved annotations" : "No annotations"}
				</option>
				<option value="human">Current human annotations</option>
				<option value="mcp">Current MCP annotations</option>
			</select>
			<a
				className="primary icon-label dataset-download"
				href={`/api/eval-sets/${dataset.id}/export${query}`}
				aria-label={`Download JSONL for ${dataset.name}`}
			>
				<Download size={16} aria-hidden="true" />
				Download JSONL
			</a>
		</div>
	);
}

export function Datasets({
	api,
	onError,
}: {
	api: Api;
	onError: (message: string) => void;
}) {
	const [sets, setSets] = useState<EvalSet[]>([]);
	const [setId, setSetId] = useState<number | null>(null);
	const [version, setVersion] = useState<string | null>(null);
	const [threshold, setThreshold] = useState("0.8");
	const [scoreSource, setScoreSource] = useState<AnnotationSource>("human");
	const [score, setScore] = useState<Score>();
	const [baselineScore, setBaselineScore] = useState<Score>();
	const [busy, setBusy] = useState(false);
	const dataset = sets.find((item) => item.id === setId);
	useEffect(() => {
		let active = true;
		api
			.json("/eval-sets", evalSetsSchema)
			.then((rows) => {
				if (active) setSets(rows);
			})
			.catch((error) => {
				if (active) onError(error.message);
			});
		return () => {
			active = false;
		};
	}, [api, onError]);
	async function evaluate(event: FormEvent) {
		event.preventDefault();
		if (!dataset?.baseline_rule_version || version === null || busy) return;
		setScore(undefined);
		setBaselineScore(undefined);
		setBusy(true);
		try {
			const path = `/eval-sets/${setId}/score`;
			const baseline = dataset.baseline_rule_version;
			const options = {
				threshold: Number(threshold),
				annotation_source: scoreSource,
			};
			const [candidate, original] = await Promise.all([
				api.json(path, scoreSchema, "POST", {
					...options,
					rule_version: version,
				}),
				baseline !== version
					? api.json(path, scoreSchema, "POST", {
							...options,
							rule_version: baseline,
							examples: "none",
						})
					: undefined,
			]);
			setScore(candidate);
			setBaselineScore(original);
		} catch (error) {
			onError((error as Error).message);
		} finally {
			setBusy(false);
		}
	}
	return (
		<>
			<h1>Datasets</h1>
			<p>
				Build a dataset from selected runs in{" "}
				<Link to={sectionPaths.traces}>Traces</Link>, then download it as JSONL
				or use it to score a rule revision.
			</p>
			{sets.length ? (
				<table className="settings-table dataset-table">
					<thead>
						<tr>
							<th scope="col">Dataset</th>
							<th scope="col">Examples</th>
							<th scope="col">Download</th>
						</tr>
					</thead>
					<tbody>
						{sets.map((item) => (
							<tr key={item.id}>
								<th scope="row">{item.name}</th>
								<td>{item.examples}</td>
								<td>
									<DatasetDownload dataset={item} />
								</td>
							</tr>
						))}
					</tbody>
				</table>
			) : (
				<p className="empty">No datasets yet.</p>
			)}
			{sets.length > 0 && (
				<form className="dataset-score" onSubmit={evaluate}>
					<SelectTable>
						<SelectColumn
							label="Dataset"
							clearable
							value={setId}
							noSelectionOverlayText="Choose a dataset"
							options={sets.map((item) => ({
								value: item.id,
								label: item.name,
							}))}
							disabled={busy}
							onChange={(id) => {
								setSetId(id);
								setVersion(
									sets.find((item) => item.id === id)?.baseline_rule_version ??
										null,
								);
								setScore(undefined);
							}}
						/>
						<RulePicker
							api={api}
							value={version}
							disabled={busy}
							onChange={(next) => {
								setVersion(next);
								setScore(undefined);
							}}
						/>
					</SelectTable>
					{dataset && !dataset.baseline_rule_version && (
						<p>Scoring requires a dataset from one baseline rule revision.</p>
					)}
					<div className="create-project">
						{dataset?.baseline_rule_version && !dataset.frozen && (
							<label>
								Reference annotations
								<select
									value={scoreSource}
									disabled={busy}
									onChange={(event) => {
										setScoreSource(event.target.value as AnnotationSource);
										setScore(undefined);
									}}
								>
									<option value="human">Current human annotations</option>
									<option value="mcp">Current MCP annotations</option>
								</select>
							</label>
						)}
						<label>
							Minimum range confidence
							<input
								type="number"
								min={0}
								max={1}
								step={0.01}
								required
								value={threshold}
								onChange={(event) => {
									setThreshold(event.target.value);
									setScore(undefined);
								}}
							/>
						</label>
						<button
							type="submit"
							className="primary"
							disabled={busy || !dataset?.baseline_rule_version || !version}
						>
							Score revision
						</button>
					</div>
				</form>
			)}
			{score && (
				<section>
					<h2>File outcomes</h2>
					{score.unlabeled > 0 && (
						<p>
							{score.unlabeled} examples had no matching file annotation and
							were excluded from scoring.
						</p>
					)}
					<dl className="eval-counts">
						{fileOutcomes.map((key) => (
							<div key={key}>
								<dt>{fileLabels[key]}</dt>
								<dd>{score.file_counts[key]}</dd>
								{baselineScore && (
									<small>Baseline {baselineScore.file_counts[key]}</small>
								)}
							</div>
						))}
					</dl>
					<Metrics values={score.file_metrics} />
					{baselineScore && (
						<div className="muted">
							Baseline <Metrics values={baselineScore.file_metrics} />
						</div>
					)}
					<h2>Exact range outcomes</h2>
					<p>
						{score.exact_range_examples} evaluated examples with complete
						reference ranges
					</p>
					<dl className="eval-counts">
						{rangeOutcomes.map((key) => (
							<div key={key}>
								<dt>{fileLabels[key]}</dt>
								<dd>{score.exact_range_counts[key]}</dd>
								{baselineScore && (
									<small>
										Baseline {baselineScore.exact_range_counts[key]}
									</small>
								)}
							</div>
						))}
					</dl>
					<Metrics values={score.exact_range_metrics} />
					{baselineScore && (
						<div className="muted">
							Baseline <Metrics values={baselineScore.exact_range_metrics} />
						</div>
					)}
					{score.examples.length > 0 && (
						<table>
							<thead>
								<tr>
									<th>File</th>
									<th>Outcome</th>
									<th>Expected</th>
									<th>Pipeline</th>
								</tr>
							</thead>
							<tbody>
								{score.examples.map((example) => (
									<tr
										key={`${example.reference_trace_id}:${example.reference_run_id}`}
									>
										<td>
											{example.trace_id && example.run_id ? (
												<Link
													to={gatewayQuery(
														tracePath(example.project, example.trace_id),
														{ run: example.run_id, mode: "ranges" },
													)}
												>
													{example.path}
												</Link>
											) : (
												example.path
											)}
										</td>
										<td>
											{example.range_mismatch &&
											["tp", "tn"].includes(example.outcome)
												? "Range mismatch"
												: fileLabels[example.outcome]}
										</td>
										<td>
											{example.expected === null
												? "Unlabeled"
												: example.expected
													? "Violation"
													: "No violation"}{" "}
											<small>{spans(example.expected_ranges)}</small>
										</td>
										<td>
											{example.predicted == null
												? "Unavailable"
												: example.predicted
													? "Violation"
													: "No violation"}{" "}
											<small>{spans(example.predicted_ranges)}</small>
										</td>
									</tr>
								))}
							</tbody>
						</table>
					)}
					{score.more && (
						<p>Showing the first {score.examples.length} mismatches.</p>
					)}
				</section>
			)}
		</>
	);
}

const splits = evaluationSplits;
type Split = (typeof splits)[number];
type Alignment = z.infer<typeof alignmentSchema>;
const systems = [
	["pipeline_file", "Pipeline file check"],
	["pipeline_ranges", "Pipeline findings"],
	["agent_review", "MCP / CLI review"],
	["hosted", "Hosted agent"],
] as const;
const noRefresh = () => {};

export function AlignmentPanel({
	api,
	projects,
	labelers,
	onError,
}: {
	api: Api;
	projects: Project[];
	labelers: Labeler[];
	onError: (message: string) => void;
}) {
	const [promptOptimizationId, setPromptOptimizationId] = useQueryState(
		"optimization",
		parseAsInteger,
	);
	const [project, setProject] = useState("");
	const [split, setSplit] = useState<Split>("test");
	const [labeler, setLabeler] = useState<number>();
	const [threshold, setThreshold] = useState(0.8);
	const [state, setState] = useState<Alignment>();
	const [measured, setMeasured] = useState<Alignment>();
	const [busy, setBusy] = useState(false);
	const labelerId = labeler ?? labelers[0]?.id;
	const request = useAgentRequest(
		api,
		promptOptimizationId,
		noRefresh,
		onError,
	);
	const result = request?.items[0]?.result;
	const ready = state?.ready === true;

	useEffect(() => {
		let active = true;
		setState(undefined);
		setMeasured(undefined);
		api
			.json("/evals/alignment?measure=false", alignmentSchema, "POST", {
				project: project || null,
			})
			.then((next) => {
				if (active) setState(next);
			})
			.catch((error) => {
				if (active) onError(error.message);
			});
		return () => {
			active = false;
		};
	}, [api, project, onError]);

	async function runEvaluationAction(action: "compare" | "optimize-prompt") {
		setBusy(true);
		try {
			const scope = { project: project || null, labeler_id: labelerId };
			if (action === "optimize-prompt") {
				const created = await api.json(
					"/reviewer-prompt-optimizations",
					requestIdSchema,
					"POST",
					scope,
				);
				void setPromptOptimizationId(created.id);
			} else {
				setMeasured(
					await api.json("/evals/alignment", alignmentSchema, "POST", {
						...scope,
						split,
						threshold,
					}),
				);
			}
		} catch (error) {
			onError((error as Error).message);
		} finally {
			setBusy(false);
		}
	}
	const requirement = `Requires ${state?.minimum ?? 10} distinct files with human file decisions per split.`;
	return (
		<section className="human-alignment">
			<h2>Human alignment</h2>
			<SelectTable>
				<SelectColumn
					label="Project"
					clearable
					value={project || null}
					noSelectionOverlayText="All projects"
					disabled={busy}
					options={projects.map((item) => ({
						value: item.name,
						label: item.name,
					}))}
					onChange={(next) => setProject(next ?? "")}
				/>
				<SelectColumn
					label="Evaluation split"
					value={split}
					disabled={busy}
					options={splits.map((value) => ({
						value,
						label: value.charAt(0).toUpperCase() + value.slice(1),
					}))}
					onChange={(next) => {
						setSplit(next);
						setMeasured(undefined);
					}}
				/>
				{labelerId === undefined ? (
					<SelectColumn<number>
						label="Hosted labeler"
						clearable
						value={null}
						options={[]}
						disabled
						onChange={() => {}}
						emptyText="No labelers"
					/>
				) : (
					<SelectColumn
						label="Hosted labeler"
						value={labelerId}
						disabled={busy}
						options={labelers.map((item) => ({
							value: item.id,
							label: item.name,
							detail: item.model,
						}))}
						onChange={(next) => {
							setLabeler(next);
							setMeasured(undefined);
						}}
					/>
				)}
			</SelectTable>
			<div className="filters">
				<label title="Minimum pipeline range confidence">
					Finding threshold
					<input
						type="number"
						min={0}
						max={1}
						step="any"
						disabled={busy}
						value={Number.isNaN(threshold) ? "" : threshold}
						onChange={(event) => {
							setThreshold(event.target.valueAsNumber);
							setMeasured(undefined);
						}}
					/>
				</label>
			</div>
			<p className="alignment-counts" title={requirement}>
				{splits.map((item) => (
					<span key={item}>
						{item} {state?.counts[item] ?? "—"}/{state?.minimum ?? 10}
					</span>
				))}
			</p>
			<div className="matrix-bar">
				<span title={!ready ? requirement : undefined}>
					<button
						type="submit"
						disabled={busy || !ready || !(threshold >= 0 && threshold <= 1)}
						onClick={() => void runEvaluationAction("compare")}
					>
						Compare with human labels
					</button>
				</span>
				<span
					title={
						!ready
							? requirement
							: !labelerId
								? "Set up a hosted labeler"
								: "Revise the hosted reviewer prompt and score it on the test split"
					}
				>
					<button
						type="submit"
						disabled={
							busy ||
							!ready ||
							!labelerId ||
							Boolean(promptOptimizationId && !request?.done)
						}
						onClick={() => void runEvaluationAction("optimize-prompt")}
					>
						Optimize reviewer prompt
					</button>
				</span>
			</div>
			<table>
				<thead>
					<tr>
						<th>System</th>
						<th>Agreement</th>
						<th>Coverage</th>
						<th>False positives</th>
						<th>False negatives</th>
					</tr>
				</thead>
				<tbody>
					{systems.map(([key, name]) => {
						const score = measured?.scores?.[key];
						return (
							<tr key={key}>
								<td>{name}</td>
								<td>
									{score?.accuracy == null ? "—" : probability(score.accuracy)}
								</td>
								<td>{score ? `${score.compared} / ${score.total}` : "—"}</td>
								<td>{score?.false_positives ?? "—"}</td>
								<td>{score?.false_negatives ?? "—"}</td>
							</tr>
						);
					})}
				</tbody>
			</table>
			{measured?.hosted_vs_agent_review?.accuracy != null && (
				<p>
					Hosted and MCP / CLI agreement ·{" "}
					{probability(measured.hosted_vs_agent_review.accuracy)} ·{" "}
					{measured.hosted_vs_agent_review.compared} compared
				</p>
			)}
			{promptOptimizationId && (
				<p role="status">
					Prompt optimization #{promptOptimizationId} ·{" "}
					{request?.done ? (result?.error ?? "Complete") : "Queued or running"}{" "}
					<button
						type="button"
						className="quiet"
						onClick={() => void setPromptOptimizationId(null)}
					>
						Hide request
					</button>
				</p>
			)}
			{result?.test_candidate !== undefined && (
				<details open>
					<summary>
						Held-out score · {probability(result.test_baseline ?? null)} →{" "}
						{probability(result.test_candidate)} · {result.test_count} files
					</summary>
					{result.instructions !== result.baseline_instructions ? (
						<label>
							Proposed reviewer instructions
							<textarea readOnly value={result.instructions ?? ""} rows={5} />
						</label>
					) : (
						<p>Validation kept the current instructions.</p>
					)}
				</details>
			)}
		</section>
	);
}
