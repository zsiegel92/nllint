import { useEffect, useState } from "react";
import { runSchema } from "./api-schemas";
import type { Api, Run } from "./api";

export function useReviewRun(api: Api, runId: number | undefined) {
	const [loaded, setLoaded] = useState<Run>();
	const [failure, setFailure] = useState<{ runId: number; message: string }>();

	useEffect(() => {
		if (runId === undefined) return;
		let active = true;
		api
			.json(`/runs/${runId}`, runSchema)
			.then((run) => {
				if (!active) return;
				setLoaded(run);
				setFailure(undefined);
			})
			.catch((error) => {
				if (active) setFailure({ runId, message: error.message });
			});
		return () => {
			active = false;
		};
	}, [api, runId]);

	return {
		run: loaded?.run_id === runId ? loaded : undefined,
		error: failure?.runId === runId ? failure?.message : undefined,
	};
}
