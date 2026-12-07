import { Dialog } from "@base-ui/react/dialog";
import { ListTree, X } from "lucide-react";
import { useRef, useState } from "react";
import { z } from "zod";
import { Api } from "./api";
import { agentTrajectorySchema } from "./api-schemas";
import { CodeBlock, languageForPath } from "./code";

const api = new Api();
const toolLabels = { search_code: "Search code", read_file: "Read file" };
const eventLabels = { call: "Arguments", return: "Result", retry: "Retry" };

type ToolEvent = z.infer<typeof agentTrajectorySchema>["events"][number];

const excerptSchema = z.object({
	trace_id: z.string(),
	path: z.string(),
	start_line: z.number(),
	end_line: z.number().nullable(),
	source: z.string(),
});

function ToolEventData({ event }: { event: ToolEvent }) {
	if (event.kind === "return") {
		const excerpts = z
			.array(excerptSchema)
			.safeParse(Array.isArray(event.data) ? event.data : [event.data]);
		if (excerpts.success) {
			if (!excerpts.data.length) return <p>No matching files.</p>;
			return excerpts.data.map((excerpt) => (
				<section key={excerpt.trace_id} className="trajectory-excerpt">
					<p>
						<code>{excerpt.path}</code>
						{excerpt.end_line !== null && (
							<small>
								{excerpt.start_line === excerpt.end_line
									? `Line ${excerpt.start_line}`
									: `Lines ${excerpt.start_line}–${excerpt.end_line}`}
							</small>
						)}
					</p>
					<CodeBlock
						source={excerpt.source}
						language={languageForPath(excerpt.path)}
					/>
				</section>
			));
		}
	}
	if (event.kind === "retry" && typeof event.data === "string")
		return <p>{event.data}</p>;
	return (
		<CodeBlock
			source={
				typeof event.data === "string"
					? event.data
					: JSON.stringify(event.data, null, 2)
			}
			language="json"
		/>
	);
}

function TrajectoryCalls({ events }: { events: ToolEvent[] }) {
	const calls = new Map<string, [ToolEvent, ...ToolEvent[]]>();
	for (const event of events) {
		const call = calls.get(event.call_id);
		if (call) call.push(event);
		else calls.set(event.call_id, [event]);
	}

	return (
		<ol className="trajectory-calls">
			{Array.from(calls, ([id, call]) => (
				<li key={id}>
					<details open>
						<summary>{toolLabels[call[0].tool]}</summary>
						<div className="trajectory-call-body">
							{call.map((event, index) => (
								// biome-ignore lint/suspicious/noArrayIndexKey: Captured events are immutable and ordered.
								<div key={index}>
									<h3>{eventLabels[event.kind]}</h3>
									<ToolEventData event={event} />
								</div>
							))}
						</div>
					</details>
				</li>
			))}
		</ol>
	);
}

export function AgentTrajectoryButton({ id }: { id?: string | null }) {
	const request = useRef(0);
	const [trajectory, setTrajectory] =
		useState<z.infer<typeof agentTrajectorySchema>>();
	const [error, setError] = useState<string>();

	if (!id) return null;

	function load(trajectoryId: string) {
		const generation = ++request.current;
		setTrajectory(undefined);
		setError(undefined);
		void api
			.json(`/agent-trajectories/${trajectoryId}`, agentTrajectorySchema)
			.then((result) => {
				if (generation === request.current) setTrajectory(result);
			})
			.catch((failure: Error) => {
				if (generation === request.current) setError(failure.message);
			});
	}

	return (
		<Dialog.Root
			onOpenChange={(open) => {
				if (open) load(id);
				else request.current++;
			}}
		>
			<Dialog.Trigger
				className="trajectory-icon"
				aria-label="View hosted review trajectory"
				title="View hosted review trajectory"
			>
				<ListTree size={15} aria-hidden="true" />
			</Dialog.Trigger>
			<Dialog.Portal>
				<Dialog.Backdrop className="trajectory-dialog-backdrop" />
				<Dialog.Popup className="trajectory-dialog">
					<header>
						<Dialog.Title>Hosted review trajectory</Dialog.Title>
						<Dialog.Close
							className="trajectory-icon"
							aria-label="Close trajectory"
						>
							<X size={18} aria-hidden="true" />
						</Dialog.Close>
					</header>
					{error ? (
						<p role="alert">{error}</p>
					) : trajectory ? (
						<>
							<p>
								{trajectory.labeler_name} · {trajectory.file_path}
							</p>
							{trajectory.langfuse_url && (
								<a
									href={trajectory.langfuse_url}
									target="_blank"
									rel="noreferrer"
								>
									Open in Langfuse
								</a>
							)}
							{trajectory.failed && <p>The hosted review failed.</p>}
							{trajectory.events.length === 0 ? (
								<p>The reviewer made no context lookups.</p>
							) : (
								<TrajectoryCalls events={trajectory.events} />
							)}
						</>
					) : (
						<p role="status">Loading trajectory…</p>
					)}
				</Dialog.Popup>
			</Dialog.Portal>
		</Dialog.Root>
	);
}
