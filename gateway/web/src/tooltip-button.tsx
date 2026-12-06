import * as Tooltip from "@radix-ui/react-tooltip";
import type { ComponentPropsWithoutRef, ReactNode } from "react";

export const TooltipProvider = Tooltip.Provider;

export function TooltipButton({
	tooltip,
	disabled,
	onClick,
	...button
}: ComponentPropsWithoutRef<"button"> & {
	tooltip: ReactNode;
}) {
	return (
		<Tooltip.Root>
			<Tooltip.Trigger asChild>
				<button
					type="button"
					{...button}
					aria-disabled={disabled || undefined}
					onClick={disabled ? undefined : onClick}
				/>
			</Tooltip.Trigger>
			<Tooltip.Portal>
				<Tooltip.Content
					className="icon-tooltip"
					sideOffset={7}
					collisionPadding={10}
				>
					{tooltip}
					<Tooltip.Arrow className="icon-tooltip-arrow" />
				</Tooltip.Content>
			</Tooltip.Portal>
		</Tooltip.Root>
	);
}
