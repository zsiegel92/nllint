import type { Cell, Range, Trace } from "./api";
import { rangeParam } from "./navigation";

export type Direction = -1 | 1;

export type RangeStep = {
	scope: "range" | "file" | "page";
	go?: () => void;
};

export type RangeNavigation = {
	previous: RangeStep;
	next: RangeStep;
	position: number;
	total: number;
};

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

export function orderedRanges(cells: Cell[]) {
	return cells
		.flatMap((cell) =>
			[...cell.ranges, ...agentRanges(cell)].map((range) => ({ cell, range })),
		)
		.sort(
			(a, b) =>
				a.range.start - b.range.start ||
				a.range.end - b.range.end ||
				a.cell.run_id - b.cell.run_id,
		);
}

export function matchingReviewCells(trace: Trace, agentOnly: boolean) {
	const matching = new Set(trace.matching_run_ids);
	return trace.cells.filter(
		(cell) =>
			matching.has(cell.run_id) &&
			(!agentOnly || cell.agentic_labels.length > 0),
	);
}

export function findFileRange(
	traces: Trace[],
	direction: Direction,
	agentOnly: boolean,
	from?: string,
) {
	const index =
		from === undefined
			? direction === 1
				? -1
				: traces.length
			: traces.findIndex((trace) => trace.id === from);
	if (from !== undefined && index === -1) return;
	for (let i = index + direction; i >= 0 && i < traces.length; i += direction) {
		const trace = traces[i];
		if (!trace) continue;
		const ranges = orderedRanges(matchingReviewCells(trace, agentOnly));
		const target = ranges.at(direction === 1 ? 0 : -1);
		if (target) return { trace, ...target };
	}
}

export async function findRangePage(
	page: number,
	direction: Direction,
	agentOnly: boolean,
	load: (
		page: number,
	) => Promise<{ traces: Trace[]; more: boolean; path: string } | undefined>,
) {
	for (let next = page + direction; next >= 0; next += direction) {
		const result = await load(next);
		if (!result) return;
		const target = findFileRange(result.traces, direction, agentOnly);
		if (target) return { page: next, result, target };
		if (direction === 1 && !result.more) return;
	}
}

export function rangePosition(
	trace: Trace,
	cell: Cell,
	range: Range,
	agentOnly: boolean,
) {
	const cells = matchingReviewCells(trace, agentOnly);
	if (!cells.some((item) => item.run_id === cell.run_id)) cells.push(cell);
	const ranges = orderedRanges(cells);
	const index = ranges.findIndex(
		(item) =>
			item.cell.run_id === cell.run_id &&
			rangeParam(item.range) === rangeParam(range),
	);
	return { ranges, index };
}
