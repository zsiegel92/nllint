import { useId, useState } from "react";
import type { FormEvent } from "react";
import { ChevronDown, Pencil, Plus, Trash2 } from "lucide-react";
import {
	AlertDialog,
	AlertDialogAction,
	AlertDialogCancel,
	AlertDialogContent,
	AlertDialogDescription,
	AlertDialogTitle,
	AlertDialogTrigger,
} from "./alert-dialog";
import { sourceName } from "./api";
import type { Api, Labeler, ReasoningEffort } from "./api";
import { TooltipButton } from "./tooltip-button";

const effortLabels: Record<ReasoningEffort, string> = {
	none: "None",
	minimal: "Minimal",
	low: "Low",
	medium: "Medium",
	high: "High",
	xhigh: "Extra high",
};

function InstructionsPreview({
	instructions,
	name,
}: {
	instructions: string;
	name: string;
}) {
	const id = useId();
	const preview = Array.from(instructions.trim().replace(/\s+/g, " "));
	if (preview.length <= 50) return preview.join("") || "—";
	return (
		<>
			<button className="instructions-preview" type="button" popoverTarget={id}>
				{preview.slice(0, 50).join("").trimEnd()}…
				<ChevronDown size={14} aria-hidden="true" />
				<span className="sr-only"> Read all instructions for {name}</span>
			</button>
			{/** biome-ignore lint/a11y/useSemanticElements: The labeled group or region preserves the existing layout and accessible semantics. */}
			<div
				className="instructions-popover"
				id={id}
				popover="auto"
				role="region"
				// biome-ignore lint/a11y/noNoninteractiveTabindex: Keyboard users need to focus this scrollable or interactive region.
				tabIndex={0}
				aria-label={`Extra instructions for ${name}`}
			>
				{instructions}
			</div>
		</>
	);
}

function LabelerEditRow({
	api,
	item,
	onSaved,
	onDeleted,
	onCancel,
	onError,
}: {
	api: Api;
	item?: Labeler;
	onSaved: () => void;
	onDeleted: (id: number) => void;
	onCancel: () => void;
	onError: (message: string) => void;
}) {
	const formId = useId();
	const [saving, setSaving] = useState(false);
	const [confirmDelete, setConfirmDelete] = useState(false);
	const [deleting, setDeleting] = useState(false);
	const [deleteError, setDeleteError] = useState("");
	const busy = saving || deleting;

	async function save(event: FormEvent<HTMLFormElement>) {
		event.preventDefault();
		if (busy || confirmDelete) return;
		const data = new FormData(event.currentTarget);
		const name = String(data.get("name")).trim();
		const model = String(data.get("model")).trim();
		if (!name || !model) {
			onError("Enter a name and an OpenRouter model.");
			return;
		}
		setSaving(true);
		try {
			await api.request(
				item
					? `/agentic-labelers/${item.id}`
					: "/agentic-labelers?create_only=true",
				item ? "PUT" : "POST",
				{
					name,
					model,
					reasoning_effort: data.get("reasoning_effort") || null,
					max_tool_calls: Number(data.get("max_tool_calls")),
					instructions: data.get("instructions"),
				},
			);
			onSaved();
		} catch (error) {
			onError((error as Error).message);
			setSaving(false);
		}
	}

	async function deleteLabeler(labelerId: number) {
		if (busy) return;
		setDeleting(true);
		setDeleteError("");
		try {
			await api.request(`/agentic-labelers/${labelerId}`, "DELETE");
			onDeleted(labelerId);
		} catch (error) {
			setDeleteError((error as Error).message);
			setDeleting(false);
		}
	}

	return (
		<tr className="labeler-edit-row">
			<td>
				<input
					form={formId}
					name="name"
					aria-label="Name"
					defaultValue={item?.name}
					// biome-ignore lint/a11y/noAutofocus: Focus moves to this control after the user opens the editor.
					autoFocus
					disabled={busy}
					required
					maxLength={120}
				/>
			</td>
			<td>
				<input
					form={formId}
					name="model"
					aria-label="OpenRouter model"
					defaultValue={item?.model}
					disabled={busy}
					placeholder="provider/model"
					required
					maxLength={200}
				/>
			</td>
			<td>
				<select
					form={formId}
					name="reasoning_effort"
					aria-label="Reasoning effort"
					defaultValue={item?.reasoning_effort ?? ""}
					disabled={busy}
				>
					<option value="">Model default</option>
					{Object.entries(effortLabels).map(([value, label]) => (
						<option key={value} value={value}>
							{label}
						</option>
					))}
				</select>
			</td>
			<td>
				<input
					type="number"
					form={formId}
					name="max_tool_calls"
					aria-label="Context lookups per run"
					defaultValue={item?.max_tool_calls ?? 4}
					disabled={busy}
					required
					min={0}
					max={12}
				/>
			</td>
			<td>
				<textarea
					form={formId}
					name="instructions"
					aria-label="Extra instructions"
					defaultValue={item?.instructions}
					disabled={busy}
					rows={1}
					maxLength={8000}
				/>
			</td>
			<td>{item ? sourceName(item.configured_via) : "—"}</td>
			<td>
				<form
					id={formId}
					className="labeler-edit-actions"
					onSubmit={save}
					aria-label={item ? `Edit ${item.name}` : "Create labeler"}
				>
					{item && !item.built_in && (
						<AlertDialog
							open={confirmDelete}
							onOpenChange={(open) => {
								if (busy) return;
								setDeleteError("");
								setConfirmDelete(open);
							}}
						>
							<AlertDialogTrigger asChild>
								<TooltipButton
									className="icon-action quiet labeler-delete"
									aria-label={`Delete ${item.name}`}
									tooltip="Delete labeler"
									disabled={busy}
								>
									<Trash2 size={16} aria-hidden="true" />
								</TooltipButton>
							</AlertDialogTrigger>
							<AlertDialogContent
								onCloseAutoFocus={(event) => {
									if (deleting) event.preventDefault();
								}}
							>
								<AlertDialogTitle>Delete {item.name}?</AlertDialogTitle>
								<AlertDialogDescription>
									This permanently deletes the labeler and all annotations it
									created. Pending annotation jobs will stop.
								</AlertDialogDescription>
								{deleteError && (
									<p className="error" role="alert">
										{deleteError}
									</p>
								)}
								<div className="alert-dialog-actions">
									<AlertDialogCancel disabled={deleting}>
										Cancel
									</AlertDialogCancel>
									<AlertDialogAction
										className="destructive"
										disabled={deleting}
										onClick={(event) => {
											event.preventDefault();
											void deleteLabeler(item.id);
										}}
									>
										{deleting ? "Deleting…" : "Delete labeler"}
									</AlertDialogAction>
								</div>
							</AlertDialogContent>
						</AlertDialog>
					)}
					<button type="submit" className="primary" disabled={busy}>
						{saving ? "Saving…" : "Save"}
					</button>
					<button
						type="button"
						className="quiet"
						disabled={busy}
						onClick={onCancel}
					>
						Cancel
					</button>
				</form>
			</td>
		</tr>
	);
}

export function LabelerSettings({
	api,
	items,
	refresh,
	onDeleted,
	onError,
}: {
	api: Api;
	items: Labeler[];
	refresh: () => void;
	onDeleted: (id: number) => void;
	onError: (message: string) => void;
}) {
	const tableId = useId();
	const [editing, setEditing] = useState<number | "create" | null>(null);

	function closeEditor(focus = editing) {
		setEditing(null);
		onError("");
		window.requestAnimationFrame(() =>
			document.getElementById(`${tableId}-${focus}`)?.focus(),
		);
	}

	function saved() {
		closeEditor();
		refresh();
	}

	function deleted(id: number) {
		onDeleted(id);
		closeEditor("create");
		refresh();
	}

	return (
		<>
			<h1>Agent labelers</h1>
			<p>
				A labeler checks a file against one rule and can look up related stored
				source from the same project and API key. Run it from Traces to get a
				second opinion. Save an annotation to change what the CLI and IDE
				report.
			</p>
			{/** biome-ignore lint/a11y/useSemanticElements: The labeled group or region preserves the existing layout and accessible semantics. */}
			<div
				className="labeler-table-scroll"
				role="region"
				aria-label="Agent labeler configurations"
				// biome-ignore lint/a11y/noNoninteractiveTabindex: Keyboard users need to focus this scrollable or interactive region.
				tabIndex={0}
			>
				<table className="settings-table labeler-table">
					<colgroup>
						<col style={{ width: "15%" }} />
						<col style={{ width: "18%" }} />
						<col style={{ width: "12%" }} />
						<col style={{ width: "8%" }} />
						<col style={{ width: "19%" }} />
						<col style={{ width: "10%" }} />
						<col style={{ width: "18%" }} />
					</colgroup>
					<thead>
						<tr>
							<th scope="col">Name</th>
							<th scope="col">Model</th>
							<th scope="col">Reasoning effort</th>
							<th scope="col">Lookups</th>
							<th scope="col">Extra instructions</th>
							<th scope="col">Configured via</th>
							<th scope="col">
								<span className="sr-only">Actions</span>
							</th>
						</tr>
					</thead>
					<tbody>
						{items.map((item) =>
							editing === item.id ? (
								<LabelerEditRow
									key={item.id}
									api={api}
									item={item}
									onSaved={saved}
									onDeleted={deleted}
									onCancel={() => closeEditor()}
									onError={onError}
								/>
							) : (
								<tr key={item.id}>
									<td>{item.name}</td>
									<td>{item.model}</td>
									<td>
										{item.reasoning_effort
											? effortLabels[item.reasoning_effort]
											: "Model default"}
									</td>
									<td>{item.max_tool_calls}</td>
									<td>
										<InstructionsPreview
											instructions={item.instructions}
											name={item.name}
										/>
									</td>
									<td>{sourceName(item.configured_via)}</td>
									<td>
										{!item.built_in && (
											<TooltipButton
												id={`${tableId}-${item.id}`}
												className="icon-action quiet"
												aria-label={`Edit ${item.name}`}
												tooltip={
													editing === null
														? "Edit labeler"
														: "Save or cancel your current edit first"
												}
												disabled={editing !== null}
												onClick={() => setEditing(item.id)}
											>
												<Pencil size={16} aria-hidden="true" />
											</TooltipButton>
										)}
									</td>
								</tr>
							),
						)}
					</tbody>
					<tfoot>
						{editing === "create" ? (
							<LabelerEditRow
								api={api}
								onSaved={saved}
								onDeleted={deleted}
								onCancel={() => closeEditor()}
								onError={onError}
							/>
						) : (
							<tr>
								<td colSpan={7}>
									<button
										id={`${tableId}-create`}
										className="icon-label quiet labeler-create"
										type="button"
										disabled={editing !== null}
										onClick={() => setEditing("create")}
									>
										<Plus size={17} aria-hidden="true" />
										Create labeler
									</button>
								</td>
							</tr>
						)}
					</tfoot>
				</table>
			</div>
		</>
	);
}
