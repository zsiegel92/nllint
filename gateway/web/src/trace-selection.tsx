import { ListPlus } from "lucide-react";
import type { ReactNode } from "react";
import type { TraceSelection } from "./api";
import { Disclosure } from "./disclosure";
import { TooltipButton } from "./tooltip-button";

export const traceSelectionLimit = 250;

export type TraceSelectionActions = {
	items: TraceSelection[];
	matchingOnPage: number;
	addPageMatches: () => void;
	clear: () => void;
};

function TraceSelectionIcon() {
	return <ListPlus size={17} aria-hidden="true" />;
}

export function TraceSelectionPanel({
	title,
	selection,
	detailsTitle,
	children,
	onOpenChange,
}: {
	title: string;
	selection: TraceSelectionActions;
	detailsTitle: string;
	children: ReactNode;
	onOpenChange?: (open: boolean) => void;
}) {
	const count = selection.items.length;
	return (
		<Disclosure
			onOpenChange={onOpenChange}
			label={
				<span className="icon-label">
					<TraceSelectionIcon />
					<span>
						{title}
						{count > 0 && (
							<span className="action-title-count"> ({count} selected)</span>
						)}
					</span>
				</span>
			}
		>
			<div className="selection-controls">
				<p>
					Select runs in the table or add this page’s matches. Selections carry
					across pages until you reload.
				</p>
				{/** biome-ignore lint/a11y/useSemanticElements: The labeled group or region preserves the existing layout and accessible semantics. */}
				<div
					className="selection-button-group"
					role="group"
					aria-label="Manage selected runs"
				>
					<button
						type="button"
						disabled={!selection.matchingOnPage || count >= traceSelectionLimit}
						onClick={selection.addPageMatches}
					>
						Add page matches
					</button>
					<button type="button" disabled={!count} onClick={selection.clear}>
						Clear selection
					</button>
				</div>
			</div>
			{count === traceSelectionLimit && (
				<p role="status">
					{traceSelectionLimit} runs selected. Deselect some to add more.
				</p>
			)}
			{children && (
				<section className="selection-section" aria-label={detailsTitle}>
					<h3>{detailsTitle}</h3>
					{children}
				</section>
			)}
		</Disclosure>
	);
}

export function TraceSelectionToggle({
	selected,
	label,
	onChange,
}: {
	selected: boolean;
	label: string;
	onChange: () => void;
}) {
	return (
		<TooltipButton
			className="trace-cell-action trace-selection-toggle"
			aria-pressed={selected}
			aria-label={`Select ${label} for a dataset`}
			tooltip={
				selected ? "Remove from dataset selection" : "Select for a dataset"
			}
			onClick={onChange}
		>
			<TraceSelectionIcon />
		</TooltipButton>
	);
}
