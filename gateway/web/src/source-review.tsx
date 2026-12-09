import type { AnnotationChange } from "./annotation-queries";
import { AgentTrajectoryButton } from "./agent-trajectory";
import {
	useCallback,
	useEffect,
	useLayoutEffect,
	useMemo,
	useRef,
	useState,
} from "react";
import type { CSSProperties, PointerEvent as ReactPointerEvent } from "react";
import { ArrowLeft, ArrowRight, Eye, X } from "lucide-react";
import { HighlightedSource, highlightLines } from "./code";
import type { Language } from "./code";
import { attribution, label, probability, rangeText } from "./api";
import type { Identity, Cell, Label, Range } from "./api";
import { rangeParam } from "./navigation";
import { orderedRanges } from "./range-navigation";
import type { Direction, RangeNavigation, RangeStep } from "./range-navigation";

export type Bounds = Pick<Range, "start" | "end">;
export type SaveRange = (
	cell: Cell,
	range: Bounds,
	decision: Label,
) => Promise<boolean>;

export function LabelButtons({
	active,
	save,
	disabled,
	pending,
	showClear = true,
}: {
	active: Label;
	save: (decision: Label) => void;
	disabled?: boolean;
	pending?: Label;
	showClear?: boolean;
}) {
	const selected = pending === undefined ? active : pending;
	return (
		<div className="label-buttons">
			<button
				type="button"
				aria-pressed={selected === false}
				data-pending={pending === false}
				disabled={disabled}
				onClick={() => save(false)}
			>
				No violation
			</button>
			<button
				type="button"
				aria-pressed={selected === true}
				data-pending={pending === true}
				disabled={disabled}
				onClick={() => save(true)}
			>
				Violates
			</button>
			{showClear && (
				<button
					type="button"
					className="quiet"
					data-unavailable={active === null && pending !== null}
					data-pending={pending === null}
					disabled={disabled || active === null}
					onClick={() => save(null)}
				>
					Clear annotation
				</button>
			)}
		</div>
	);
}

export function rangeStatus(range: Range, showCheck = true) {
	if (range.agent) return `Violation found by ${range.agent.name}`;
	if (!range.candidate) return "Added in review";
	if (!showCheck) return "Pipeline candidate";
	if (range.model_decision === null) return "Pipeline candidate · unchecked";
	return range.model_decision
		? "Pipeline found a violation"
		: "Pipeline found no violation";
}

export function RangeLink({
	range,
	cell,
	onClick,
}: {
	range: Range;
	cell: Cell;
	onClick: () => void;
}) {
	return (
		<button
			type="button"
			className="range-link"
			onClick={onClick}
			aria-label={`View ${cell.rule_id} ${rangeText(range)} in file`}
		>
			<Eye size={14} aria-hidden="true" /> {rangeText(range)}
		</button>
	);
}

type Marker = {
	cell: Cell;
	range: Range;
	key: string;
	color: string;
	lane: number;
};
type Hover = { key: string; offset: number; above: boolean };

function layout(cells: Cell[], lineCount: number) {
	const cellIndexes = new Map(cells.map((cell, index) => [cell.run_id, index]));
	const markers = orderedRanges(cells)
		.filter(({ range }) => range.start <= lineCount)
		.map(({ cell, range }) => ({
			cell,
			range,
			color: range.agent
				? "var(--agent)"
				: `hsl(${((cellIndexes.get(cell.run_id) ?? 0) * 137.508 + 217) % 360} 61% 42%)`,
			key: `${cell.run_id}:${rangeParam(range)}`,
			lane: 0,
		}));
	const ends: number[] = [];
	for (const marker of markers) {
		const free = ends.findIndex((end) => end < marker.range.start);
		marker.lane = free < 0 ? ends.length : free;
		ends[marker.lane] = marker.range.end;
	}
	return { markers, lanes: ends.length };
}

function colorStyle(color: string): CSSProperties & { "--rule-color": string } {
	return { "--rule-color": color };
}

export function AnnotationSaving() {
	return (
		<span className="annotation-saving" role="status">
			<span className="spinner" aria-hidden="true" />
			<span className="sr-only">Saving annotation</span>
		</span>
	);
}

function pendingRangeDecision(
	change: AnnotationChange | undefined,
	cell: Cell,
	range: Bounds,
) {
	if (
		change?.kind === "range" &&
		change.pairId === cell.pair_id &&
		change.start === range.start &&
		change.end === range.end
	)
		return change.decision;
}

export function AnnotationVerdict({
	identity,
	decision,
	reserveSpace = false,
	pending,
}: {
	identity: Identity | null;
	decision: Label;
	reserveSpace?: boolean;
	pending?: Label;
}) {
	const saving = pending !== undefined;
	if (decision === null && !reserveSpace && !saving) return null;
	return (
		<span
			className="annotation-verdict"
			data-unavailable={decision === null && !saving}
			data-pending={saving}
			title="Human annotations take precedence over bot annotations; explicit reviews override pipeline findings."
		>
			<span>
				{saving
					? "Human annotation"
					: identity
						? `${attribution(identity)} annotation`
						: attribution(identity)}
			</span>
			<strong>
				{saving
					? pending === null
						? "Clearing"
						: label(pending)
					: label(decision ?? false)}
				{!saving &&
					identity?.confidence != null &&
					` · ${Math.round(identity.confidence * 100)}%`}
			</strong>
			{saving && <AnnotationSaving />}
		</span>
	);
}

function RangeControls({
	marker,
	save,
	busy,
	pending,
}: {
	marker: Marker;
	save?: SaveRange;
	busy: boolean;
	pending?: Label;
}) {
	return (
		<>
			<strong>
				{marker.cell.rule_id} · {rangeText(marker.range)}
			</strong>
			<small>{rangeStatus(marker.range)}</small>
			{save && (
				<LabelButtons
					active={marker.range.annotation}
					pending={pending}
					disabled={busy}
					save={(decision) => save(marker.cell, marker.range, decision)}
				/>
			)}
			<AnnotationVerdict
				identity={marker.range.labeler_identity}
				decision={marker.range.annotation}
				reserveSpace={save !== undefined}
				pending={pending}
			/>
		</>
	);
}

const markerLabels = {
	agent: "Agent violation",
	violation: "Pipeline violation",
	clear: "Pipeline no violation",
	candidate: "Unchecked candidate",
	human: "Reviewer-added",
};

function markerState(range: Range): keyof typeof markerLabels {
	if (range.agent) return "agent";
	if (range.model_decision === true) return "violation";
	if (range.model_decision === false) return "clear";
	return range.candidate ? "candidate" : "human";
}

export type ReviewDecision = {
	name: string;
	decision: Label;
	confidence?: number | null;
	text?: string;
	reason?: string | null;
	trajectoryId?: string | null;
	pending?: boolean;
	clear?: { onClick: () => void; disabled: boolean };
};

function rangeDecisions({ cell, range }: Marker): ReviewDecision[] {
	const checked = cell.ranges.find(
		(item) => item.start === range.start && item.end === range.end,
	);
	const mcp =
		checked?.labeler_identity?.origin === "mcp" &&
		checked.labeler_identity.type === "BOT"
			? checked
			: undefined;
	const pipelineMissed = cell.stage === "ready" && !checked?.candidate;
	return [
		{
			name: "Pipeline",
			decision: checked?.model_decision ?? (pipelineMissed ? false : null),
			confidence: checked?.confidence,
			text: pipelineMissed
				? "No flagged range"
				: checked?.model_decision == null
					? "Unchecked"
					: undefined,
		},
		...(mcp
			? [
					{
						name: "MCP",
						decision: mcp.annotation,
						confidence: mcp.labeler_identity?.confidence,
						reason: mcp.labeler_identity?.reason,
					},
				]
			: []),
		...cell.agentic_labels.map((agent) => {
			const decision = agent.ranges.some(
				(item) => item.start === range.start && item.end === range.end,
			);
			return {
				name: agent.labeler_identity.name ?? "Hosted agent",
				trajectoryId: agent.labeler_identity.trajectory_id,
				decision,
				text: decision ? undefined : "No flagged range",
			};
		}),
	];
}

export function ReviewDecisions({
	decisions,
}: {
	decisions: ReviewDecision[];
}) {
	return (
		<dl className="review-decisions">
			{decisions.map(
				(
					{
						name,
						decision,
						confidence,
						text,
						reason,
						trajectoryId,
						pending,
						clear,
					},
					index,
				) => (
					// biome-ignore lint/suspicious/noArrayIndexKey: These stateless rendered items are identified by their position.
					<div key={index} data-pending={pending}>
						<dt>
							<span>{name}</span>
							<AgentTrajectoryButton id={trajectoryId} />
							{clear && (
								<button
									type="button"
									className="annotation-clear"
									aria-label="Clear annotation"
									title="Clear annotation"
									disabled={clear.disabled}
									onClick={clear.onClick}
								>
									<X size={13} aria-hidden="true" />
								</button>
							)}
						</dt>
						<dd>
							<span
								className={`badge ${decision === null ? "neutral" : decision ? "violation" : "clear"}`}
							>
								{text ?? (decision === null ? "No result" : label(decision))}
								{confidence != null && ` · ${probability(confidence)}`}
							</span>
							{pending && <AnnotationSaving />}
							{reason && <p>{reason}</p>}
						</dd>
					</div>
				),
			)}
		</dl>
	);
}

function RangeStepButton({
	step,
	direction,
	busy,
}: {
	step: RangeStep;
	direction: Direction;
	busy: boolean;
}) {
	const previous = direction === -1;
	const Arrow = previous ? ArrowLeft : ArrowRight;
	const label = `${previous ? "Previous" : "Next"} ${step.scope}`;
	const count = { range: 1, file: 2, page: 3 }[step.scope];
	return (
		<button
			type="button"
			aria-label={label}
			title={label}
			disabled={busy || !step.go}
			onClick={step.go}
		>
			{Array.from({ length: count }, (_, index) => (
				// biome-ignore lint/suspicious/noArrayIndexKey: The icons are identical and stateless.
				<Arrow key={index} size={17} aria-hidden="true" />
			))}
		</button>
	);
}

export function SourceReview({
	title,
	sourceText,
	cells,
	focus,
	region,
	onFocus,
	navigateRanges,
	navigationPending = false,
	language,
	onLanguage,
	save,
	busy = false,
	pendingAnnotation,
	canEdit = false,
	scrollAtRegionOnOpen = false,
	makeAreaOutsideRegionCollapsible = false,
	regionDecisions,
	onDecisionSwipe,
}: {
	title: string;
	sourceText: string;
	cells: Cell[];
	focus?: string;
	region?: Bounds;
	onFocus?: (range: Range) => void;
	navigateRanges?: (cell: Cell, range: Range) => RangeNavigation;
	navigationPending?: boolean;
	language: Language;
	onLanguage: (language: Language) => void;
	save?: SaveRange;
	busy?: boolean;
	pendingAnnotation?: AnnotationChange;
	canEdit?: boolean;
	scrollAtRegionOnOpen?: boolean;
	makeAreaOutsideRegionCollapsible?: boolean;
	regionDecisions?: ReviewDecision[];
	onDecisionSwipe?: (decision: boolean) => void;
}) {
	const source = useRef<HTMLDivElement>(null);
	const drag = useRef<number | null>(null);
	const swipe = useRef<{ x: number; y: number } | null>(null);
	const dismiss = useRef<number | undefined>(undefined);
	const [fullContext, setFullContext] = useState(false);
	const lines = useMemo(
		() => highlightLines(sourceText, language),
		[sourceText, language],
	);
	const edit = canEdit ? save : undefined;
	const [hover, setHover] = useState<Hover>();
	const [adding, setAdding] = useState(false);
	const [rangeRule, setRangeRule] = useState<number>();
	const [selection, setSelection] = useState<Bounds>();
	const { markers, lanes } = useMemo(
		() => layout(cells, lines.length),
		[cells, lines.length],
	);
	const focused = region
		? markers.find(
				({ range }) => range.start === region.start && range.end === region.end,
			)
		: focus
			? markers.find((marker) => rangeParam(marker.range) === focus)
			: (markers.find(
					({ range }) => range.model_decision === true || range.agent,
				) ?? markers[0]);
	const navigation = focused && navigateRanges?.(focused.cell, focused.range);
	const pendingFocus = focused
		? pendingRangeDecision(pendingAnnotation, focused.cell, focused.range)
		: undefined;
	const hovered =
		!adding && hover
			? markers.find((marker) => marker.key === hover.key)
			: undefined;
	const activeRegion = region ?? focused?.range;
	const selectedRule =
		cells.find((cell) => cell.run_id === rangeRule) ??
		(cells.length === 1 ? cells[0] : undefined);
	const pendingSelection =
		selectedRule && selection
			? pendingRangeDecision(pendingAnnotation, selectedRule, selection)
			: undefined;
	const hasContext =
		makeAreaOutsideRegionCollapsible &&
		activeRegion !== undefined &&
		(activeRegion.start > 5 || activeRegion.end + 4 < lines.length);
	const collapsed = hasContext && !fullContext && !adding;
	const firstLine =
		collapsed && activeRegion ? Math.max(1, activeRegion.start - 4) : 1;
	const lastLine =
		collapsed && activeRegion
			? Math.min(lines.length, activeRegion.end + 4)
			: lines.length;
	const focusStart = activeRegion?.start;
	const focusEnd = activeRegion?.end;
	const decisions =
		regionDecisions ?? (focused ? rangeDecisions(focused) : undefined);
	if (decisions && focused && edit && !regionDecisions) {
		const identity = focused.range.labeler_identity;
		const pending = pendingFocus !== undefined;
		const decision = pending
			? pendingFocus
			: identity?.type === "BOT"
				? null
				: focused.range.annotation;
		decisions.push({
			name: "Human",
			decision,
			text:
				pendingFocus === null
					? "Clearing"
					: decision === null
						? "Unreviewed"
						: undefined,
			pending,
			clear: {
				onClick: () => edit(focused.cell, focused.range, null),
				disabled: busy || decision === null,
			},
		});
	}
	const visibleMarkers = markers.filter(
		({ range }) => range.end >= firstLine && range.start <= lastLine,
	);
	const visibleStates = new Set(
		visibleMarkers.map(({ range }) => markerState(range)),
	);

	const scrollToRegion = useCallback(() => {
		const viewport = source.current;
		if (!viewport || focusStart === undefined) return;
		const first = viewport.querySelector(`[data-line="${focusStart}"]`);
		if (!first) return;
		const last =
			viewport.querySelector(
				`[data-line="${Math.min(focusEnd ?? focusStart, lines.length)}"]`,
			) ?? first;
		const top = first.getBoundingClientRect().top;
		const height = last.getBoundingClientRect().bottom - top;
		const padding = Math.max(0, (viewport.clientHeight - height) / 2);
		viewport.scrollTop += top - viewport.getBoundingClientRect().top - padding;
	}, [focusStart, focusEnd, lines.length]);

	// biome-ignore lint/correctness/useExhaustiveDependencies: These dependencies intentionally trigger refreshes when the revision changes.
	useLayoutEffect(() => {
		if (scrollAtRegionOnOpen) scrollToRegion();
	}, [scrollToRegion, scrollAtRegionOnOpen, collapsed]);

	useEffect(() => () => window.clearTimeout(dismiss.current), []);

	function show(marker: Marker, target: HTMLElement, pointerY?: number) {
		window.clearTimeout(dismiss.current);
		const bounds = target.getBoundingClientRect();
		const viewport = source.current?.getBoundingClientRect();
		const y = pointerY ?? Math.max(bounds.top, viewport?.top ?? bounds.top);
		const above = viewport
			? y + 140 > viewport.bottom && y - viewport.top > viewport.bottom - y
			: false;
		setHover({ key: marker.key, offset: y - bounds.top, above });
	}

	function hide() {
		window.clearTimeout(dismiss.current);
		dismiss.current = window.setTimeout(() => setHover(undefined), 150);
	}

	function move(event: ReactPointerEvent) {
		if (drag.current === null) return;
		const hit = document
			.elementFromPoint(event.clientX, event.clientY)
			?.closest<HTMLElement>("[data-line]");
		const line = Number(hit?.dataset.line);
		if (line > 0)
			setSelection({
				start: Math.min(line, drag.current),
				end: Math.max(line, drag.current),
			});
	}

	return (
		<section className="source-panel">
			<div className="source-tools">
				<h3>{title}</h3>
				{edit && cells.length > 0 && lines.length > 0 && (
					<button
						type="button"
						onClick={() => {
							setAdding(!adding);
							setSelection(undefined);
							setHover(undefined);
						}}
					>
						{adding ? "Cancel" : "+ Add range"}
					</button>
				)}
			</div>
			{visibleStates.size > 0 && (
				<div className="range-legend">
					{[...visibleStates].map((state) => (
						<span key={state}>
							<i data-state={state} /> {markerLabels[state]}
						</span>
					))}
				</div>
			)}
			{activeRegion && !adding && (
				<div
					className="focused-annotation"
					style={colorStyle(focused?.color ?? "var(--brand)")}
					onPointerDown={(event) => {
						if (event.pointerType === "touch" && event.isPrimary)
							swipe.current = { x: event.clientX, y: event.clientY };
					}}
					onPointerCancel={() => {
						swipe.current = null;
					}}
					onPointerUp={(event) => {
						const start = swipe.current;
						swipe.current = null;
						if (
							!start ||
							busy ||
							event.pointerType !== "touch" ||
							!event.isPrimary
						)
							return;
						const dx = event.clientX - start.x;
						if (
							Math.abs(dx) > 45 &&
							Math.abs(dx) > Math.abs(event.clientY - start.y) * 1.5
						) {
							if (onDecisionSwipe) onDecisionSwipe(dx > 0);
							else if (!navigationPending)
								(dx > 0 ? navigation?.previous : navigation?.next)?.go?.();
						}
					}}
				>
					<div className="range-heading">
						<strong>
							{focused?.cell.rule_id}
							{focused ? " · " : ""}
							{rangeText(activeRegion)}
						</strong>
						{!collapsed && (
							<button
								type="button"
								className="text-button"
								onClick={scrollToRegion}
							>
								Jump to {rangeText(activeRegion)}
							</button>
						)}
					</div>
					{decisions && <ReviewDecisions decisions={decisions} />}
					{((focused && edit) || navigation) && (
						<div className="range-review-actions">
							{focused && edit && (
								<LabelButtons
									active={focused.range.annotation}
									showClear={focused.range.labeler_identity?.type === "BOT"}
									pending={pendingFocus}
									disabled={busy}
									save={(decision) =>
										edit(focused.cell, focused.range, decision)
									}
								/>
							)}
							{navigation && (
								<div
									className="range-focus-navigation"
									aria-busy={navigationPending}
								>
									<RangeStepButton
										step={navigation.previous}
										direction={-1}
										busy={navigationPending || busy}
									/>
									<small>
										{navigation.position} of {navigation.total}
									</small>
									<RangeStepButton
										step={navigation.next}
										direction={1}
										busy={navigationPending || busy}
									/>
								</div>
							)}
						</div>
					)}
				</div>
			)}
			{hasContext && !adding && (
				<div className="source-context">
					<span>
						{collapsed
							? `Showing lines ${firstLine}–${lastLine} of ${lines.length}`
							: `Showing all ${lines.length} lines`}
					</span>
					<button
						type="button"
						onClick={() => setFullContext((value) => !value)}
					>
						{collapsed ? "Show full file" : "Focus on range"}
					</button>
				</div>
			)}
			{adding && edit && (
				<div className="range-instructions">
					{cells.length > 1 && (
						<label>
							Rule
							<select
								value={rangeRule ?? ""}
								onChange={(event) =>
									setRangeRule(Number(event.target.value) || undefined)
								}
							>
								<option value="">Choose a rule</option>
								{cells.map((cell) => (
									<option key={cell.run_id} value={cell.run_id}>
										{cell.rule_id}
									</option>
								))}
							</select>
						</label>
					)}
					{selection ? (
						<>
							<strong>{rangeText(selection)}</strong>
							<LabelButtons
								active={null}
								pending={pendingSelection}
								disabled={busy || !selectedRule}
								save={async (decision) => {
									if (
										!selectedRule ||
										!(await edit(selectedRule, selection, decision))
									)
										return;
									setAdding(false);
									setSelection(undefined);
								}}
							/>
							<AnnotationVerdict
								identity={null}
								decision={null}
								pending={pendingSelection}
							/>
						</>
					) : (
						<p>
							Drag in the line-number gutter or enter the start and end lines.
						</p>
					)}
					<div className="line-fields">
						<label>
							Start{" "}
							<input
								type="number"
								min="1"
								max={lines.length}
								value={selection?.start ?? ""}
								onChange={(event) => {
									const start = Math.max(
										1,
										Math.min(lines.length, Number(event.target.value)),
									);
									setSelection({
										start,
										end: Math.max(start, selection?.end ?? start),
									});
								}}
							/>
						</label>
						<label>
							End{" "}
							<input
								type="number"
								min={selection?.start ?? 1}
								max={lines.length}
								value={selection?.end ?? ""}
								onChange={(event) => {
									const start = selection?.start ?? 1;
									setSelection({
										start,
										end: Math.max(
											start,
											Math.min(lines.length, Number(event.target.value)),
										),
									});
								}}
							/>
						</label>
					</div>
				</div>
			)}
			<HighlightedSource
				language={language}
				onLanguage={onLanguage}
				lines={lines}
				firstLine={firstLine}
				lastLine={lastLine}
				viewport={{
					className: `source ${adding ? "adding" : ""}`,
					ref: source,
					tabIndex: 0,
					role: "region",
					"aria-label": "Source code",
					onPointerMove: move,
					onPointerUp: () => {
						drag.current = null;
					},
					onPointerCancel: () => {
						drag.current = null;
					},
				}}
				renderLine={(line, code) => {
					const inActiveRegion =
						activeRegion &&
						line >= activeRegion.start &&
						line <= activeRegion.end;
					const inHoveredRegion =
						hovered && line >= hovered.range.start && line <= hovered.range.end;
					const highlight = inActiveRegion
						? activeRegion
						: inHoveredRegion
							? hovered.range
							: undefined;
					const marked =
						selection && selection.start <= line && line <= selection.end;
					return (
						<div
							key={line}
							data-line={line}
							className={`source-line ${marked ? "marked" : ""} ${highlight ? "range-highlight" : ""} ${highlight?.start === line ? "range-start" : ""} ${highlight?.end === line ? "range-end" : ""}`}
							style={
								highlight
									? colorStyle(
											(inActiveRegion ? focused?.color : hovered?.color) ??
												"var(--brand)",
										)
									: undefined
							}
						>
							{adding ? (
								<button
									type="button"
									className="gutter"
									aria-label={`Select line ${line}`}
									onPointerDown={(event) => {
										if (event.button !== 0) return;
										event.preventDefault();
										event.currentTarget.setPointerCapture(event.pointerId);
										drag.current = line;
										setSelection({ start: line, end: line });
									}}
									onClick={(event) => {
										if (event.detail === 0)
											setSelection({ start: line, end: line });
									}}
								>
									{line}
								</button>
							) : (
								<span className="gutter" aria-hidden="true">
									{line}
								</span>
							)}
							{code}
						</div>
					);
				}}
			>
				{lanes > 0 && (
					<div
						className="range-rails"
						style={{
							gridTemplateColumns: `repeat(${lanes}, var(--range-lane-width))`,
						}}
					>
						{visibleMarkers.map((marker) => (
							<div
								className="range-track"
								key={marker.key}
								data-highlighted={
									marker.key === focused?.key || marker.key === hovered?.key
								}
								style={{
									...colorStyle(marker.color),
									gridColumn: marker.lane + 1,
									gridRow: `${Math.max(marker.range.start, firstLine) - firstLine + 1} / ${Math.min(marker.range.end, lastLine) - firstLine + 2}`,
								}}
							>
								<button
									type="button"
									className="range-marker"
									data-state={markerState(marker.range)}
									tabIndex={adding ? -1 : 0}
									aria-label={`${marker.cell.rule_id}, ${rangeText(marker.range)}, ${rangeStatus(marker.range)}${marker.range.annotation === null ? "" : `, ${attribution(marker.range.labeler_identity)}: ${label(marker.range.annotation)}`}`}
									onPointerEnter={(event) => {
										if (!adding && marker.key !== focused?.key)
											show(marker, event.currentTarget, event.clientY);
									}}
									onPointerLeave={hide}
									onFocus={(event) => {
										if (adding || marker.key === focused?.key) return;
										if (hover?.key === marker.key)
											window.clearTimeout(dismiss.current);
										else show(marker, event.currentTarget);
									}}
									onBlur={hide}
									onClick={(event) => {
										if (adding) return;
										if (onFocus) {
											setHover(undefined);
											onFocus(marker.range);
										} else if (marker.key !== focused?.key)
											show(
												marker,
												event.currentTarget,
												event.detail ? event.clientY : undefined,
											);
									}}
								/>
								{hover && hovered?.key === marker.key && (
									// biome-ignore lint/a11y/noStaticElementInteractions: Pointer handlers manage the visibility of the contained controls.
									<div
										className={`range-hover-actions ${hover.above ? "above" : ""}`}
										style={{ top: hover.offset }}
										onPointerEnter={() => window.clearTimeout(dismiss.current)}
										onPointerLeave={hide}
										onFocus={() => window.clearTimeout(dismiss.current)}
										onBlur={(event) => {
											if (!event.currentTarget.contains(event.relatedTarget))
												hide();
										}}
									>
										<RangeControls
											marker={marker}
											save={edit}
											busy={busy}
											pending={pendingRangeDecision(
												pendingAnnotation,
												marker.cell,
												marker.range,
											)}
										/>
									</div>
								)}
							</div>
						))}
					</div>
				)}
			</HighlightedSource>
		</section>
	);
}
