import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Pencil } from "lucide-react";
import { z } from "zod";
import type { Api, Labeler } from "./api";
import { SelectColumn } from "./select-table";

const triggerSchema = z.object({
	enabled: z.boolean(),
	threshold: z.number().min(0).max(1),
	all_except: z.boolean(),
	rules: z.array(z.string()),
});
const planSchema = z.object({
	revision: z.string(),
	agents: z.array(
		z.object({
			labeler_id: z.number(),
			file: triggerSchema,
			instance: triggerSchema,
		}),
	),
});
type Trigger = z.infer<typeof triggerSchema>;
type Plan = z.infer<typeof planSchema>;
type Kind = "file" | "instance";

function orderError(agents: Plan["agents"]) {
	for (const kind of ["file", "instance"] as const) {
		const prior: Trigger[] = [];
		for (const agent of agents) {
			const trigger = agent[kind];
			if (!trigger.enabled) continue;
			for (const previous of prior) {
				const [a, b] = previous.all_except
					? [trigger, previous]
					: [previous, trigger];
				const overlap =
					(a.all_except && b.all_except) ||
					a.rules.some((path) => b.rules.includes(path) !== b.all_except);
				if (overlap && previous.threshold >= trigger.threshold)
					return `Higher-ranked agents need a lower ${kind} threshold wherever enabled rule scopes overlap.`;
			}
			prior.push(trigger);
		}
	}
	return "";
}

function RuleScope({
	api,
	trigger,
	onChange,
}: {
	api: Api;
	trigger: Trigger;
	onChange?: (trigger: Trigger) => void;
}) {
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
	const mode = trigger.all_except
		? "All rules except selected"
		: "Only selected rules";
	return (
		<div className="trigger-scope" data-exclude={trigger.all_except}>
			{onChange ? (
				<>
					<label>
						Rule scope{" "}
						<select
							value={String(trigger.all_except)}
							onChange={(e) =>
								onChange({ ...trigger, all_except: e.target.value === "true" })
							}
						>
							<option value="false">Only selected rules</option>
							<option value="true">All rules except selected</option>
						</select>
					</label>
					<SelectColumn
						label={
							trigger.all_except ? "Excluded rule paths" : "Included rule paths"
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

function TriggerFields({
	api,
	trigger,
	onChange,
}: {
	api: Api;
	trigger: Trigger;
	onChange?: (trigger: Trigger) => void;
}) {
	return (
		<>
			{onChange ? (
				<div className="trigger-fields">
					<label>
						<input
							type="checkbox"
							checked={trigger.enabled}
							onChange={(e) =>
								onChange({ ...trigger, enabled: e.target.checked })
							}
						/>{" "}
						Enabled
					</label>
					<label>
						Confidence below{" "}
						<input
							type="number"
							min="0"
							max="1"
							step="any"
							required
							defaultValue={trigger.threshold}
							onChange={(e) => {
								if (e.target.validity.valid)
									onChange({ ...trigger, threshold: e.target.valueAsNumber });
							}}
						/>
					</label>
				</div>
			) : (
				<p>
					{trigger.enabled ? "Enabled" : "Off"} · Confidence below{" "}
					{trigger.threshold}
				</p>
			)}
			<RuleScope api={api} trigger={trigger} onChange={onChange} />
		</>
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
	const saved = useQuery({
		queryKey: planKey,
		queryFn: ({ signal }) =>
			api.json("/agent-triggers", planSchema, "GET", undefined, signal),
	});
	const [draft, setDraft] = useState<Plan>();
	const [kind, setKind] = useState<Kind>("file");
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState("");
	const plan = draft ?? saved.data;
	const invalid = draft && orderError(draft.agents);
	function move(index: number, offset: number) {
		if (!draft) return;
		const agents = [...draft.agents];
		[agents[index], agents[index + offset]] = [
			agents[index + offset],
			agents[index],
		];
		setDraft({ ...draft, agents });
	}
	async function save() {
		if (!draft || busy || invalid) return;
		setBusy(true);
		try {
			const next = await api.json("/agent-triggers", planSchema, "PUT", draft);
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
				Each file and rule gets at most one automatic review. The highest-ranked
				matching agent runs. A file trigger reviews the whole file. An instance
				trigger reviews only candidates below its threshold.
			</p>
			<div className="trigger-toolbar">
				<div className="trigger-tabs">
					{(["file", "instance"] as const).map((k) => (
						<button
							type="button"
							key={k}
							aria-pressed={k === kind}
							onClick={() => setKind(k)}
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
					onSubmit={(e) => {
						e.preventDefault();
						void save();
					}}
				>
					<fieldset disabled={busy}>
						<div className="trigger-spectrum">
							<aside aria-label="Intelligence ranking">
								<span>More intelligent</span>
								<i />
								<span>Less intelligent</span>
							</aside>
							<ol>
								{plan.agents.map((agent, index) => {
									const labeler = labelers.find(
										(l) => l.id === agent.labeler_id,
									);
									return (
										<li key={agent.labeler_id}>
											<header>
												<div>
													<h2>
														{labeler?.name ?? `Agent ${agent.labeler_id}`}
													</h2>
													<small>{labeler?.model}</small>
												</div>
												{draft && (
													<div>
														<button
															type="button"
															aria-label={`Move ${labeler?.name} up`}
															disabled={!index}
															onClick={() => move(index, -1)}
														>
															<ArrowUp size={16} />
														</button>
														<button
															type="button"
															aria-label={`Move ${labeler?.name} down`}
															disabled={index === plan.agents.length - 1}
															onClick={() => move(index, 1)}
														>
															<ArrowDown size={16} />
														</button>
													</div>
												)}
											</header>
											<TriggerFields
												key={kind}
												api={api}
												trigger={agent[kind]}
												onChange={
													draft
														? (value) =>
																setDraft({
																	...draft,
																	agents: draft.agents.map((a) =>
																		a === agent ? { ...a, [kind]: value } : a,
																	),
																})
														: undefined
												}
											/>
										</li>
									);
								})}
							</ol>
						</div>
						{(invalid || error) && (
							<p className="error" role="alert">
								{invalid || error}
							</p>
						)}
						{draft && (
							<div className="trigger-toolbar">
								<button className="primary" type="submit" disabled={!!invalid}>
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
