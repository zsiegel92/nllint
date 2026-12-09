import { mutationOptions, queryOptions } from "@tanstack/react-query";
import type { Api, Label, Trace } from "./api";
import { tracePageSchema, tracesSchema } from "./api-schemas";

export type AnnotationChange = {
	pairId: number;
	decision: Label;
} & (
	| { kind: "file"; runId: number; rejectAll: boolean }
	| { kind: "range"; start: number; end: number }
);

export const tracePagesKey = ["trace-pages"] as const;
export const traceDetailsKey = ["trace-details"] as const;
export const reviewRunsKey = ["review-runs"] as const;
export const annotationQueueKey = ["annotation-queue"] as const;
export const annotationHistoryKey = ["annotation-history"] as const;

export function tracePageQuery(api: Api, request: string) {
	return queryOptions({
		queryKey: [...tracePagesKey, request],
		queryFn: ({ signal }) =>
			api.json(
				"/traces/search",
				tracePageSchema,
				"POST",
				JSON.parse(request),
				signal,
			),
	});
}

export function traceDetailQuery(api: Api, traceId: string | undefined) {
	return queryOptions({
		queryKey: [...traceDetailsKey, traceId],
		queryFn: async ({ signal }) => {
			const result = await api.json(
				`/traces?${new URLSearchParams({ trace_id: traceId ?? "" })}`,
				tracesSchema,
				"GET",
				undefined,
				signal,
			);
			return result.traces[0] ?? null;
		},
	});
}

export function traceAnnotationMutation(
	api: Api,
	onError: (message: string) => void,
) {
	return mutationOptions({
		mutationFn: async ({
			change,
		}: {
			trace: Trace;
			change: AnnotationChange;
		}) => {
			if (change.kind === "file")
				await api.file(
					change.pairId,
					change.runId,
					change.decision,
					change.rejectAll,
				);
			else
				await api.range(
					change.pairId,
					change.start,
					change.end,
					change.decision,
				);
		},
		onSuccess: async (_, { trace, change }, _onMutate, { client }) => {
			const detail = traceDetailQuery(api, trace.id);
			await Promise.all([
				client.cancelQueries({ queryKey: tracePagesKey }),
				client.cancelQueries({ queryKey: detail.queryKey }),
			]);
			const refreshes = await Promise.allSettled([
				client.fetchQuery(detail),
				client.invalidateQueries(
					{ queryKey: tracePagesKey },
					{ throwOnError: true },
				),
				client.invalidateQueries({ queryKey: reviewRunsKey }),
				client.invalidateQueries({ queryKey: annotationQueueKey }),
				client.invalidateQueries({
					queryKey: [...annotationHistoryKey, change.pairId],
				}),
			]);
			const failure = refreshes.find((result) => result.status === "rejected");
			if (failure) {
				onError(
					`Annotation saved, but the review could not refresh. ${(failure.reason as Error).message}`,
				);
			}
		},
		onError: (error) => onError(error.message),
	});
}
