import { ListTree, X } from "lucide-react";
import { useId, useRef, useState } from "react";
import { z } from "zod";
import { Api } from "./api";
import { agentTrajectorySchema } from "./api-schemas";

const api = new Api();
const eventLabels = { call: "Call", return: "Result", retry: "Retry" };

const excerptSchema = z.object({
	trace_id: z.string(),
	path: z.string(),
	start_line: z.number(),
	end_line: z.number().nullable(),
	source: z.string(),
});

function ToolEventData({
	event,
}: {
	event: z.infer<typeof agentTrajectorySchema>["events"][number];
}) {
	if (event.kind === "return") {
		const excerpts = z
			.array(excerptSchema)
			.safeParse(Array.isArray(event.data) ? event.data : [event.data]);
		if (excerpts.success) {
			if (!excerpts.data.length) return <p>No matching files.</p>;
			return excerpts.data.map((excerpt) => (
				<section key={excerpt.trace_id}>
					<p>
						{excerpt.path} · lines {excerpt.start_line}–
						{excerpt.end_line ?? excerpt.start_line}
					</p>
					<pre>{excerpt.source}</pre>
				</section>
			));
		}
	}
	return <pre>{JSON.stringify(event.data, null, 2)}</pre>;
}

export function AgentTrajectoryButton({ id }: { id?: string | null }) {
	const dialog = useRef<HTMLDialogElement>(null);
	const request = useRef(0);
	const title = useId();
	const [trajectory, setTrajectory] =
		useState<z.infer<typeof agentTrajectorySchema>>();
	const [error, setError] = useState<string>();

	if (!id) return null;

	function open(trajectoryId: string) {
		const generation = ++request.current;
		dialog.current?.showModal();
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
		<>
			<button
				type="button"
				className="trajectory-icon"
				aria-label="View hosted review trajectory"
				title="View hosted review trajectory"
				onClick={() => open(id)}
			>
				<ListTree size={15} aria-hidden="true" />
			</button>
			<dialog
				ref={dialog}
				className="trajectory-dialog"
				aria-labelledby={title}
			>
				<header>
					<h2 id={title}>Hosted review trajectory</h2>
					<button
						type="button"
						className="trajectory-icon"
						aria-label="Close trajectory"
						onClick={() => dialog.current?.close()}
					>
						<X size={18} aria-hidden="true" />
					</button>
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
							<ol>
								{trajectory.events.map((event) => (
									<li key={`${event.call_id}:${event.kind}`}>
										<details>
											<summary>
												{eventLabels[event.kind]} · {event.tool}
											</summary>
											<ToolEventData event={event} />
										</details>
									</li>
								))}
							</ol>
						)}
					</>
				) : (
					<p role="status">Loading trajectory…</p>
				)}
			</dialog>
		</>
	);
}
