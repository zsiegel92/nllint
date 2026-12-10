import { useQuery } from "@tanstack/react-query";
import { runSchema } from "./api-schemas";
import { reviewRunsKey } from "./annotation-queries";
import type { Api } from "./api";

export function useReviewRun(api: Api, runId: number | undefined) {
	const { data, error } = useQuery({
		queryKey: [...reviewRunsKey, runId],
		queryFn: ({ signal }) =>
			api.json(`/runs/${runId}`, runSchema, "GET", undefined, signal),
		enabled: runId !== undefined,
		staleTime: 30_000,
		refetchInterval: (query) =>
			query.state.data?.automatic_review?.status === "pending" ? 2500 : false,
	});

	return { run: data, error: error?.message };
}
