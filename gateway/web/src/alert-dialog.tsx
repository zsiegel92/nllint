import * as AlertDialogPrimitive from "@radix-ui/react-alert-dialog";
import type { ComponentPropsWithoutRef } from "react";

export {
	Root as AlertDialog,
	Trigger as AlertDialogTrigger,
	Title as AlertDialogTitle,
	Description as AlertDialogDescription,
	Cancel as AlertDialogCancel,
	Action as AlertDialogAction,
} from "@radix-ui/react-alert-dialog";

export function AlertDialogContent(
	props: ComponentPropsWithoutRef<typeof AlertDialogPrimitive.Content>,
) {
	return (
		<AlertDialogPrimitive.Portal>
			<AlertDialogPrimitive.Overlay className="alert-dialog-overlay" />
			<AlertDialogPrimitive.Content
				{...props}
				className="alert-dialog-content"
			/>
		</AlertDialogPrimitive.Portal>
	);
}
