import { AgentTrajectoryButton } from "./agent-trajectory";
import { agentRequestSchema } from "./api-schemas";
import { useEffect, useState } from "react";
import { FilePenLine } from "lucide-react";
import { Link } from "react-router";
import { label, probability, rangeText, sourceName } from "./api";
import type { AgentRequest, AgentRequestItem, Api, Cell, Range } from "./api";

export function agentRanges(cell: Cell): Range[] {
	return cell.agentic_labels.flatMap((agent) =>
		agent.ranges.map((bounds) => {
			const reviewed = cell.ranges.find(
				(range) => range.start === bounds.start && range.end === bounds.end,
			);
			return {
				...bounds,
				candidate: false,
				model_decision: null,
				confidence: null,
				annotation: reviewed?.annotation ?? null,
				labeler_identity: reviewed?.labeler_identity ?? null,
				agent: {
					id: agent.labeler_id,
					name: agent.labeler_identity.name ?? "Agent labeler",
				},
			};
		}),
	);
}

export function AgentResults({
	cell,
	open,
}: {
	cell: Cell;
	open?: (range: Range) => void;
}) {
	const ranges = agentRanges(cell);
	return cell.agentic_labels.map((agent) => (
		<section className="stage-card agent-result" key={agent.labeler_id}>
			<strong
				className="icon-label"
				title="Hosted reviewer. Explicit annotations take precedence."
			>
				<FilePenLine size={15} aria-hidden="true" />
				{agent.labeler_identity.name ?? "Agent labeler"}
				<AgentTrajectoryButton id={agent.labeler_identity.trajectory_id} />
			</strong>
			<small>
				{label(agent.violates)} · {agent.labeler_identity.model}
				{agent.labeler_identity.confidence != null && (
					<span title="Agent-estimated confidence">
						{" "}
						· {probability(agent.labeler_identity.confidence)}
					</span>
				)}
			</small>
			{agent.labeler_identity.invoked_via && (
				<small>Run via {sourceName(agent.labeler_identity.invoked_via)}</small>
			)}
			<div>
				{ranges
					.filter((range) => range.agent?.id === agent.labeler_id)
					.map((range) =>
						open ? (
							<button
								key={`${range.start}-${range.end}`}
								className="range-link"
								type="button"
								onClick={() => open(range)}
							>
								{rangeText(range)}
							</button>
						) : (
							<small key={`${range.start}-${range.end}`}>
								{rangeText(range)}
							</small>
						),
					)}
			</div>
		</section>
	));
}

export function AgentRequestResults({
	request,
	reviewLink,
}: {
	request?: AgentRequest;
	reviewLink: (item: AgentRequestItem) => string | undefined;
}) {
	const results =
		request?.items.flatMap((item) =>
			item.result && (item.result.violates != null || item.result.trajectory_id)
				? [{ item, result: item.result }]
				: [],
		) ?? [];
	if (!results.length)
		return (
			<div className="empty" role="status">
				{request?.done
					? "No agent results for this request."
					: "Agent results will appear here as runs finish."}
			</div>
		);
	return (
		// biome-ignore lint/a11y/useSemanticElements: The labeled group or region preserves the existing layout and accessible semantics.
		<div
			className="trace-table agent-request-table"
			role="region"
			aria-label="Agent request results"
			// biome-ignore lint/a11y/noNoninteractiveTabindex: Keyboard users need to focus this scrollable or interactive region.
			tabIndex={0}
		>
			<table>
				<caption>Agent request #{request?.id}</caption>
				<thead>
					<tr>
						<th scope="col">File</th>
						<th scope="col">Rule</th>
						<th scope="col">Agent result</th>
						<th scope="col">Pipeline comparison</th>
					</tr>
				</thead>
				<tbody>
					{results.map(({ item, result }) => {
						const path = reviewLink(item);
						const file = item.file_path ?? `Run ${item.run_id}`;
						const confidence = result.labeler_identity?.confidence;
						return (
							<tr key={item.run_id}>
								<th scope="row">
									{path ? (
										<Link className="file-name" to={path}>
											{file}
										</Link>
									) : (
										file
									)}
									{result.project && <small>{result.project}</small>}
								</th>
								<td>{item.rule_id ?? "—"}</td>
								<td>
									<strong>
										{result.error ?? label(result.violates ?? null)}
									</strong>
									<AgentTrajectoryButton
										id={
											result.trajectory_id ??
											result.labeler_identity?.trajectory_id
										}
									/>
									{confidence != null && <> · {probability(confidence)}</>}
									{result.labeler_identity?.name && (
										<small>{result.labeler_identity.name}</small>
									)}
									{result.ranges?.map((range) => (
										<small key={`${range.start}-${range.end}`}>
											{rangeText(range)}
										</small>
									))}
								</td>
								<td>
									{result.pipeline_disagrees == null
										? "—"
										: result.pipeline_disagrees
											? "Disagrees"
											: "Agrees"}
								</td>
							</tr>
						);
					})}
				</tbody>
			</table>
		</div>
	);
}

export function useAgentRequest(
	api: Api,
	id: number | null,
	refresh: () => void,
	onError: (message: string) => void,
	includeItems = true,
) {
	const [status, setStatus] = useState<AgentRequest>();
	useEffect(() => {
		if (id === null) return;
		let active = true;
		let timer: number;
		function poll() {
			api
				.json(
					`/agent-requests/${id}?include_items=${includeItems}`,
					agentRequestSchema,
				)
				.then((next) => {
					if (!active) return;
					setStatus(next);
					if (next.done) refresh();
					else timer = window.setTimeout(poll, 1800);
				})
				.catch((error) => {
					if (!active) return;
					onError(error.message);
				});
		}
		poll();
		return () => {
			active = false;
			window.clearTimeout(timer);
		};
	}, [api, id, includeItems, refresh, onError]);
	return status?.id === id ? status : undefined;
}
