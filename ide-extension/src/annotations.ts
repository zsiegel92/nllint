import * as vscode from "vscode";

export function registerAnnotations(
	context: vscode.ExtensionContext,
	targetFor: (
		uri: vscode.Uri,
		diagnostic: vscode.Diagnostic,
	) => string | undefined,
	save: (uri: vscode.Uri, target: string, decision: boolean) => Promise<void>,
	suppress: (uri: vscode.Uri, target: string) => (() => void) | undefined,
	refresh: (uri: vscode.Uri) => Promise<void>,
): void {
	context.subscriptions.push(
		vscode.languages.registerCodeActionsProvider(
			{ scheme: "file" },
			{
				provideCodeActions(document, _range, context) {
					if (!vscode.workspace.isTrusted || document.isDirty) return [];
					return context.diagnostics.flatMap((diagnostic) => {
						const target = targetFor(document.uri, diagnostic);
						if (target === undefined) return [];
						return [true, false].map((decision) => {
							const title = decision
								? "NLLint: Confirm violation"
								: "NLLint: Mark as no violation";
							const action = new vscode.CodeAction(
								title,
								vscode.CodeActionKind.QuickFix,
							);
							action.diagnostics = [diagnostic];
							action.command = {
								title,
								command: "nllint.annotateRange",
								arguments: [document.uri, target, decision],
							};
							return action;
						});
					});
				},
			},
			{ providedCodeActionKinds: [vscode.CodeActionKind.QuickFix] },
		),
		vscode.commands.registerCommand(
			"nllint.annotateRange",
			async (uri: vscode.Uri, target: string, decision: boolean) => {
				if (!vscode.workspace.isTrusted || uri.scheme !== "file") return;
				if (
					vscode.workspace.textDocuments.some(
						(document) =>
							document.uri.toString() === uri.toString() && document.isDirty,
					)
				) {
					void vscode.window.showErrorMessage(
						"NLLint: Save the file and wait for the diagnostic to refresh.",
					);
					return;
				}
				const restore = decision ? undefined : suppress(uri, target);
				if (!decision && restore === undefined) return;
				let saved = false;
				try {
					await save(uri, target, decision);
					saved = true;
					await refresh(uri);
					restore?.();
				} catch (error) {
					if (!saved) restore?.();
					void vscode.window.showErrorMessage(
						`NLLint: ${error instanceof Error ? error.message : String(error)}`,
					);
				}
			},
		),
	);
}
