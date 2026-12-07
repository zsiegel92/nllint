import type { Mode, ReviewMode } from "./api";
import { modes, reviewModes } from "./navigation";

const labels: Record<Mode, string> = {
	files: "File checks",
	ranges: "Candidate ranges",
	adjudication: "Checked ranges",
};

export function TableStages({
	selected,
	inactive,
	onChange,
}: {
	selected: Mode[];
	inactive: boolean;
	onChange: (stages: Mode[]) => void;
}) {
	return (
		// biome-ignore lint/a11y/useSemanticElements: The labeled group or region preserves the existing layout and accessible semantics.
		<div
			className="segmented trace-pipeline-view"
			role="group"
			aria-label="Show pipeline results"
			data-inactive={inactive}
		>
			{modes.map((stage) => (
				<button
					key={stage}
					type="button"
					aria-pressed={!inactive && selected.includes(stage)}
					onClick={() =>
						onChange(
							modes.filter((item) =>
								item === stage
									? inactive || !selected.includes(item)
									: selected.includes(item),
							),
						)
					}
				>
					{labels[stage]}
				</button>
			))}
		</div>
	);
}

export function ReviewStages({
	mode,
	onChange,
}: {
	mode: ReviewMode;
	onChange: (mode: ReviewMode) => void;
}) {
	return (
		// biome-ignore lint/a11y/useSemanticElements: The labeled group or region preserves the existing layout and accessible semantics.
		<div className="segmented" role="group" aria-label="Review mode">
			{reviewModes.map((stage) => (
				<button
					key={stage}
					type="button"
					aria-pressed={mode === stage}
					onClick={() => onChange(stage)}
				>
					{stage === "files" ? "File decisions" : "Ranges"}
				</button>
			))}
		</div>
	);
}
