// Adapted from the shadcn/ui Base UI combobox registry for the gateway theme.
import { Combobox as ComboboxPrimitive } from "@base-ui/react/combobox";
import { Check, ChevronDown } from "lucide-react";

export const Combobox = ComboboxPrimitive.Root;

export function ComboboxInput(props: ComboboxPrimitive.Input.Props) {
	return (
		<ComboboxPrimitive.InputGroup data-slot="combobox-input-group">
			<ComboboxPrimitive.Input data-slot="combobox-input" {...props} />
			<ComboboxPrimitive.Trigger
				data-slot="combobox-trigger"
				aria-label="Show options"
			>
				<ChevronDown size={16} aria-hidden="true" />
			</ComboboxPrimitive.Trigger>
		</ComboboxPrimitive.InputGroup>
	);
}

export function ComboboxContent(props: ComboboxPrimitive.Popup.Props) {
	return (
		<ComboboxPrimitive.Portal>
			<ComboboxPrimitive.Positioner
				data-slot="combobox-positioner"
				side="bottom"
				align="start"
				sideOffset={6}
			>
				<ComboboxPrimitive.Popup data-slot="combobox-content" {...props} />
			</ComboboxPrimitive.Positioner>
		</ComboboxPrimitive.Portal>
	);
}

export function ComboboxList(props: ComboboxPrimitive.List.Props) {
	return <ComboboxPrimitive.List data-slot="combobox-list" {...props} />;
}

export function ComboboxItem({
	children,
	...props
}: ComboboxPrimitive.Item.Props) {
	return (
		<ComboboxPrimitive.Item data-slot="combobox-item" {...props}>
			{children}
			<ComboboxPrimitive.ItemIndicator data-slot="combobox-item-indicator">
				<Check size={15} aria-hidden="true" />
			</ComboboxPrimitive.ItemIndicator>
		</ComboboxPrimitive.Item>
	);
}

export function ComboboxSeparator(props: ComboboxPrimitive.Separator.Props) {
	return (
		<ComboboxPrimitive.Separator data-slot="combobox-separator" {...props} />
	);
}
