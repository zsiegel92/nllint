import { useId, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Info, Pencil } from "lucide-react";
import { z } from "zod";
import type { Api, Labeler } from "./api";
import { SelectColumn, SelectTable } from "./select-table";

const triggerSchema = z.object({
	labeler_id: z.number().int().positive(),
	kind: z.enum(["file", "instance"]),
	threshold: z.number().min(0).max(1),
	all_except: z.boolean(),
	rules: z.array(z.string()),
});
const planSchema = z.object({
	revision: z.string(),
	triggers: z.array(triggerSchema),
});
// The plan is replaced atomically. Local keys keep each editor attached to its
// trigger when a sibling is removed, without adding UI identifiers to the API.
let nextEditorKey = 0;
const editableTrigger = triggerSchema.transform((trigger) => ({
	...trigger,
	key: ++nextEditorKey,
}));
const editorSchema = planSchema.extend({ triggers: z.array(editableTrigger) });
type Trigger = z.infer<typeof editableTrigger>;
type Plan = z.infer<typeof editorSchema>;
type Kind = Trigger["kind"];

type TriggerFieldProps = {
	api: Api;
	trigger: Trigger;
	onChange?: (trigger: Trigger) => void;
};

const ruleScopes = [
	{ allExcept: false, label: "Only selected rules" },
	{ allExcept: true, label: "All rules except selected" },
] as const;

function RuleScope({ api, trigger, onChange }: TriggerFieldProps) {
	const groupName = useId();
	const [search, setSearch] = useState("");
	const paths = useQuery({
		queryKey: ["trigger-rules", search],
		queryFn: ({ signal }) =>
			api.json(
				`/agent-triggers/rules?${new URLSearchParams({ search })}`,
				z.array(z.string()),
				"GET",
				undefined,
				signal,
			),
		enabled: !!onChange,
	});
	const mode = ruleScopes[trigger.all_except ? 1 : 0].label;
	return (
		<div className="trigger-scope" data-exclude={trigger.all_except}>
			{onChange ? (
				<>
					<fieldset className="radio-choices">
						<legend>Rule scope</legend>
						{ruleScopes.map(({ allExcept, label }) => (
							<label key={label}>
								<input
									type="radio"
									name={groupName}
									checked={trigger.all_except === allExcept}
									onChange={() =>
										onChange({ ...trigger, all_except: allExcept })
									}
								/>
								{label}
							</label>
						))}
					</fieldset>
					<SelectTable>
						<SelectColumn
							label={
								trigger.all_except
									? "Excluded rule paths"
									: "Included rule paths"
							}
							multiple
							clearable
							value={trigger.rules}
							onChange={(rules) => onChange({ ...trigger, rules })}
							options={[...new Set([...trigger.rules, ...(paths.data ?? [])])]
								.sort()
								.map((path) => ({ value: path, label: path }))}
							emptyText={
								paths.isPending
									? "Loading rules…"
									: paths.isError
										? "Could not load rules"
										: "No matching rules"
							}
							toolbar={
								<input
									type="search"
									aria-label="Search rule paths"
									placeholder="Search rule paths"
									maxLength={200}
									value={search}
									onChange={(e) => setSearch(e.target.value)}
								/>
							}
						/>
					</SelectTable>
				</>
			) : (
				<>
					<strong>
						{trigger.rules.length
							? mode
							: trigger.all_except
								? "All rules"
								: "No rules selected"}
					</strong>
					{trigger.rules.length > 0 && (
						<ul>
							{trigger.rules.map((path) => (
								<li key={path}>{path}</li>
							))}
						</ul>
					)}
				</>
			)}
		</div>
	);
}

function ConfidenceThreshold({
	kind,
	value,
	onChange,
}: {
	kind: Kind;
	value: number;
	onChange?: (threshold: number) => void;
}) {
	const helpId = useId();
	const inputId = useId();
	const helpLabel = `About the ${kind} confidence threshold`;
	return (
		<div className="confidence-threshold">
			{onChange ? (
				<>
					<label htmlFor={inputId}>Confidence below</label>
					<input
						id={inputId}
						type="number"
						min="0"
						max="1"
						step="any"
						required
						defaultValue={value}
						onChange={(e) => {
							if (e.target.validity.valid) onChange(e.target.valueAsNumber);
						}}
					/>
				</>
			) : (
				<span>Confidence below</span>
			)}
			<button
				type="button"
				className={onChange ? "threshold-info" : "threshold-value"}
				popoverTarget={helpId}
				aria-label={`${helpLabel}, ${value}`}
			>
				{!onChange && value}
				<Info size={18} aria-hidden="true" />
			</button>
			<div
				id={helpId}
				popover="auto"
				className="instructions-popover threshold-help"
			>
				<strong>
					{kind === "file"
						? "File confidence threshold"
						: "Instance confidence threshold"}
				</strong>
				<p>
					{kind === "file"
						? "This agent qualifies when the file model’s confidence in its yes or no verdict falls below this value for a matching rule."
						: "This agent qualifies when the adjudicator’s confidence in a candidate verdict falls below this value for a matching rule."}
				</p>
				<p>
					Set a value from 0 to 1. Lower values make the trigger more selective.
					An equal score skips the trigger, and 0 never matches.
				</p>
			</div>
		</div>
	);
}

function TriggerRow({
	api,
	trigger,
	labelers,
	onChange,
	onRemove,
}: TriggerFieldProps & {
	labelers: Labeler[];
	onRemove?: () => void;
}) {
	const agent = labelers.find((l) => l.id === trigger.labeler_id);
	return (
		<li>
			<header>
				{onChange ? (
					<label>
						Hosted agent
						<select
							value={trigger.labeler_id}
							onChange={(e) =>
								onChange({ ...trigger, labeler_id: Number(e.target.value) })
							}
						>
							{labelers.map((l) => (
								<option key={l.id} value={l.id}>
									{l.name} · {l.model}
								</option>
							))}
						</select>
					</label>
				) : (
					<div>
						<h2>{agent?.name ?? `Agent ${trigger.labeler_id}`}</h2>
						<small>{agent?.model}</small>
					</div>
				)}
				{onRemove && (
					<button
						type="button"
						onClick={onRemove}
						aria-label={`Remove ${trigger.kind} trigger for ${agent?.name ?? trigger.labeler_id} below ${trigger.threshold}`}
					>
						Remove
					</button>
				)}
			</header>
			<ConfidenceThreshold
				kind={trigger.kind}
				value={trigger.threshold}
				onChange={
					onChange && ((threshold) => onChange({ ...trigger, threshold }))
				}
			/>
			<RuleScope api={api} trigger={trigger} onChange={onChange} />
		</li>
	);
}

const planKey = ["agent-trigger-plan"];
export function AgentTriggers({
	api,
	labelers,
	refresh,
}: {
	api: Api;
	labelers: Labeler[];
	refresh: () => void;
}) {
	const cache = useQueryClient();
	const form = useRef<HTMLFormElement>(null);
	const saved = useQuery({
		queryKey: planKey,
		queryFn: ({ signal }) =>
			api.json("/agent-triggers", editorSchema, "GET", undefined, signal),
	});
	const [draft, setDraft] = useState<Plan>();
	const [kind, setKind] = useState<Kind>("file");
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState("");
	const plan = draft ?? saved.data;
	const visible = plan?.triggers.filter((t) => t.kind === kind) ?? [];
	function addTrigger() {
		const agent = labelers[0];
		if (!draft || !agent) return;
		const trigger = editableTrigger.parse({
			kind,
			labeler_id: agent.id,
			threshold: 0,
			all_except: false,
			rules: [],
		});
		setDraft({ ...draft, triggers: [...draft.triggers, trigger] });
	}
	async function save() {
		if (!draft || busy) return;
		setBusy(true);
		try {
			const next = await api.json(
				"/agent-triggers",
				editorSchema,
				"PUT",
				planSchema.parse(draft),
			);
			cache.setQueryData(planKey, next);
			setDraft(undefined);
			setError("");
			refresh();
		} catch (e) {
			setError((e as Error).message);
			void saved.refetch();
		} finally {
			setBusy(false);
		}
	}
	return (
		<section className="trigger-page">
			<h1>Agent triggers</h1>
			<p>
				The lowest matching threshold selects the agent. Saving sorts triggers
				from lowest to highest threshold.
			</p>
			<div className="trigger-toolbar">
				<div className="trigger-tabs">
					{(["file", "instance"] as const).map((k) => (
						<button
							type="button"
							key={k}
							aria-pressed={k === kind}
							disabled={busy}
							onClick={() => {
								if (!draft || form.current?.reportValidity()) setKind(k);
							}}
						>
							{k === "file" ? "File confidence" : "Instance confidence"}
						</button>
					))}
				</div>
				{!draft && plan && (
					<button
						type="button"
						onClick={() => {
							setError("");
							setDraft(plan);
						}}
					>
						<Pencil size={15} /> Edit triggers
					</button>
				)}
			</div>
			{!plan && (
				<p role="status">{saved.error?.message ?? "Loading agent triggers…"}</p>
			)}
			{plan && (
				<form
					ref={form}
					onSubmit={(e) => {
						e.preventDefault();
						void save();
					}}
				>
					<fieldset disabled={busy}>
						{visible.length ? (
							<div className="trigger-spectrum">
								<aside aria-label="Confidence threshold spectrum">
									<span>Lower threshold</span>
									<i />
									<span>Higher threshold</span>
								</aside>
								<ol>
									{visible.map((trigger) => (
										<TriggerRow
											key={trigger.key}
											api={api}
											trigger={trigger}
											labelers={labelers}
											onChange={
												draft &&
												((value) =>
													setDraft({
														...draft,
														triggers: draft.triggers.map((t) =>
															t.key === trigger.key ? value : t,
														),
													}))
											}
											onRemove={
												draft &&
												(() =>
													setDraft({
														...draft,
														triggers: draft.triggers.filter(
															(t) => t.key !== trigger.key,
														),
													}))
											}
										/>
									))}
								</ol>
							</div>
						) : (
							<p>No {kind} triggers configured.</p>
						)}
						{draft && (
							<button
								type="button"
								onClick={addTrigger}
								disabled={!labelers.length}
							>
								Add {kind} trigger
							</button>
						)}
						{error && (
							<p className="error" role="alert">
								{error}
							</p>
						)}
						{draft && (
							<div className="trigger-toolbar">
								<button className="primary" type="submit">
									{busy ? "Saving…" : "Save triggers"}
								</button>
								<button
									type="button"
									onClick={() => {
										setDraft(undefined);
										setError("");
									}}
								>
									Cancel
								</button>
							</div>
						)}
					</fieldset>
				</form>
			)}
		</section>
	);
}
