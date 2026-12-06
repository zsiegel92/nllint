import { X } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import type { KeyboardEvent, ReactNode } from "react";

type Value = string | number;
type NonEmpty<T> = [T, ...T[]];

export type SelectOption<T extends Value> = {
	value: T;
	label: string;
	detail?: string;
};

type Selection<T extends Value> =
	| {
			multiple?: false;
			clearable?: false;
			value: T;
			onChange: (value: T) => void;
	  }
	| {
			multiple?: false;
			clearable: true;
			value: T | null;
			onChange: (value: T | null) => void;
	  }
	| {
			multiple: true;
			clearable?: false;
			value: NonEmpty<T>;
			onChange: (value: NonEmpty<T>) => void;
	  }
	| {
			multiple: true;
			clearable: true;
			value: T[];
			onChange: (value: T[]) => void;
	  };

type SelectColumnProps<T extends Value> = Selection<NoInfer<T>> & {
	label: string;
	options: readonly SelectOption<T>[];
	noSelectionOverlayText?: string;
	emptyText?: string;
	toolbar?: ReactNode;
	disabled?: boolean;
};

export function SelectTable({ children }: { children: ReactNode }) {
	return <div className="select-table">{children}</div>;
}

export function SelectColumn<T extends Value>(props: SelectColumnProps<T>) {
	const {
		label,
		options,
		noSelectionOverlayText,
		emptyText = "No options",
		toolbar,
		disabled,
	} = props;
	const heading = useId();
	const overlayId = useId();
	const list = useRef<HTMLDivElement>(null);
	const [focused, setFocused] = useState<T>();
	const selected = props.multiple
		? props.value
		: props.value === null
			? []
			: [props.value];
	const overlay = selected.length === 0 && noSelectionOverlayText;
	const canDeselect =
		!disabled && (props.clearable || (props.multiple && selected.length > 1));
	const tabStop =
		options.find((option) => option.value === focused) ??
		options.find((option) => selected.includes(option.value)) ??
		options[0];

	const selectedIndex = props.multiple
		? -1
		: options.findIndex((option) => option.value === props.value);
	useEffect(() => {
		const container = list.current;
		const option = container?.querySelectorAll("button")[selectedIndex];
		if (!option || !container) return;
		const bounds = container.getBoundingClientRect();
		const item = option.getBoundingClientRect();
		if (item.top < bounds.top) container.scrollTop += item.top - bounds.top;
		if (item.bottom > bounds.bottom)
			container.scrollTop += item.bottom - bounds.bottom;
	}, [selectedIndex]);

	function choose(value: T) {
		if (!props.multiple) {
			if (props.clearable) props.onChange(props.value === value ? null : value);
			else if (props.value !== value) props.onChange(value);
			return;
		}
		const next = props.value.includes(value)
			? props.value.filter((item) => item !== value)
			: [...props.value, value];
		if (props.clearable) props.onChange(next);
		else {
			const [first, ...rest] = next;
			if (first !== undefined) props.onChange([first, ...rest]);
		}
	}

	function clear() {
		if (!props.clearable) return;
		list.current?.focus();
		if (props.multiple) props.onChange([]);
		else props.onChange(null);
	}

	function move(event: KeyboardEvent<HTMLButtonElement>, index: number) {
		const last = options.length - 1;
		const next =
			event.key === "ArrowDown"
				? Math.min(index + 1, last)
				: event.key === "ArrowUp"
					? Math.max(index - 1, 0)
					: event.key === "Home"
						? 0
						: event.key === "End"
							? last
							: null;
		if (next === null) return;
		event.preventDefault();
		list.current?.querySelectorAll("button")[next]?.focus();
	}

	return (
		<section className="select-column" aria-labelledby={heading}>
			<div className="select-column-heading">
				<h3 id={heading}>{label}</h3>
				{props.clearable && selected.length > 0 && (
					<button
						type="button"
						className="quiet"
						disabled={disabled}
						aria-label={`Clear ${label}`}
						onClick={clear}
					>
						Clear
					</button>
				)}
			</div>
			{toolbar && <div className="select-column-toolbar">{toolbar}</div>}
			<div
				className="select-column-body"
				data-empty-selection={overlay ? true : undefined}
			>
				{/** biome-ignore lint/a11y/useSemanticElements: The labeled group or region preserves the existing layout and accessible semantics. */}
				<div
					className="select-column-options"
					ref={list}
					tabIndex={-1}
					role="group"
					aria-labelledby={heading}
					aria-describedby={overlay ? overlayId : undefined}
				>
					{options.length === 0 && (
						<p className="select-column-empty" role="status">
							{emptyText}
						</p>
					)}
					{options.map((option, index) => {
						const pressed = selected.includes(option.value);
						return (
							<button
								key={option.value}
								type="button"
								className="select-option"
								disabled={disabled}
								aria-pressed={pressed}
								tabIndex={option === tabStop ? 0 : -1}
								onFocus={() => setFocused(option.value)}
								onKeyDown={(event) => move(event, index)}
								onClick={() => choose(option.value)}
							>
								<span>
									{option.label}
									{option.detail && <small>{option.detail}</small>}
								</span>
								{pressed && canDeselect && <X size={14} aria-hidden="true" />}
							</button>
						);
					})}
				</div>
				{overlay && (
					<span className="select-column-overlay" id={overlayId}>
						{overlay}
					</span>
				)}
			</div>
		</section>
	);
}
