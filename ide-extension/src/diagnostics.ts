import { readFileSync } from "node:fs";
import path from "node:path";
import * as vscode from "vscode";
import { resolveAnnotationTarget } from "./annotation-target.js";
import type { FileResult, LintDiagnostic, Snapshot } from "./protocol.js";

const annotationTargets = new WeakMap<vscode.Diagnostic, string>();

type FileDiagnostics = {
	uri: vscode.Uri;
	diagnostics: readonly vscode.Diagnostic[];
};

export class DiagnosticStore implements vscode.Disposable {
	private readonly collection =
		vscode.languages.createDiagnosticCollection("nllint");
	private readonly byWatcher = new Map<string, Map<string, FileDiagnostics>>();

	private readonly pending = new Map<string, Set<string>>();

	suppress(uri: vscode.Uri, target: string): (() => void) | undefined {
		const targets = this.pending.get(uri.fsPath) ?? new Set<string>();
		if (targets.has(target)) return undefined;
		targets.add(target);
		this.pending.set(uri.fsPath, targets);
		this.refresh(new Set([uri.fsPath]));
		return () => {
			targets.delete(target);
			if (targets.size === 0 && this.pending.get(uri.fsPath) === targets) {
				this.pending.delete(uri.fsPath);
			}
			this.refresh(new Set([uri.fsPath]));
		};
	}

	watchersFor(uri: vscode.Uri): string[] {
		return [...this.byWatcher]
			.filter(([, files]) => files.has(uri.fsPath))
			.map(([id]) => id);
	}

	watcherForAnnotation(uri: vscode.Uri, target: string): string | undefined {
		for (const [id, files] of this.byWatcher) {
			const file = files.get(uri.fsPath);
			if (
				file?.diagnostics.some(
					(diagnostic) => annotationTargets.get(diagnostic) === target,
				)
			)
				return id;
		}
		return undefined;
	}

	annotationTarget(
		uri: vscode.Uri,
		diagnostic: vscode.Diagnostic,
	): string | undefined {
		const candidates = [...this.byWatcher.values()].flatMap(
			(files) => files.get(uri.fsPath)?.diagnostics ?? [],
		);
		return resolveAnnotationTarget(diagnostic, candidates, (candidate) =>
			annotationTargets.get(candidate),
		);
	}

	update(watcherId: string, snapshot: Snapshot): void {
		const incoming = groupDiagnostics(snapshot.root, snapshot.diagnostics);
		const previous = this.byWatcher.get(watcherId) ?? new Map();
		const current = snapshot.fullUpdate ? new Map(incoming) : new Map(previous);
		const updated = snapshot.fullUpdate
			? new Set([...previous.keys(), ...incoming.keys()])
			: new Set(
					snapshot.updatedPaths.map((filePath) =>
						path.resolve(snapshot.root, filePath),
					),
				);
		if (!snapshot.fullUpdate) {
			for (const filePath of updated) {
				const replacement = incoming.get(filePath);
				if (replacement === undefined) current.delete(filePath);
				else current.set(filePath, replacement);
			}
		}
		this.byWatcher.set(watcherId, current);
		this.refresh(updated);
	}

	updateFile(watcherId: string, result: FileResult): void {
		const filePath = path.resolve(result.root, result.path);
		const current =
			this.byWatcher.get(watcherId) ?? new Map<string, FileDiagnostics>();
		const replacement = groupDiagnostics(result.root, result.diagnostics).get(
			filePath,
		);
		if (replacement === undefined) current.delete(filePath);
		else current.set(filePath, replacement);
		this.byWatcher.set(watcherId, current);
		this.refresh(new Set([filePath]));
	}

	remove(watcherId: string): void {
		const previous = this.byWatcher.get(watcherId);
		if (previous === undefined) return;
		this.byWatcher.delete(watcherId);
		this.refresh(new Set(previous.keys()));
	}

	dispose(): void {
		this.byWatcher.clear();
		this.pending.clear();
		this.collection.dispose();
	}

	private refresh(paths: ReadonlySet<string>): void {
		for (const filePath of paths) {
			const pending = this.pending.get(filePath);
			const stillPresent = new Set<string>();
			let uri: vscode.Uri | undefined;
			const diagnostics: vscode.Diagnostic[] = [];
			for (const files of this.byWatcher.values()) {
				const file = files.get(filePath);
				if (file !== undefined) {
					uri = file.uri;
					diagnostics.push(
						...file.diagnostics.filter((diagnostic) => {
							const target = annotationTargets.get(diagnostic);
							if (target !== undefined) stillPresent.add(target);
							return target === undefined || !pending?.has(target);
						}),
					);
				}
			}
			if (pending !== undefined) {
				for (const target of pending)
					if (!stillPresent.has(target)) pending.delete(target);
				if (pending.size === 0) this.pending.delete(filePath);
			}
			if (uri === undefined || diagnostics.length === 0)
				this.collection.delete(vscode.Uri.file(filePath));
			else this.collection.set(uri, diagnostics);
		}
	}
}

function groupDiagnostics(
	root: string,
	diagnostics: readonly LintDiagnostic[],
): Map<string, FileDiagnostics> {
	const grouped = new Map<string, FileDiagnostics>();
	const documents = new Map(
		vscode.workspace.textDocuments.map((document) => [
			document.uri.toString(),
			document,
		]),
	);
	const diskLines = new Map<string, string[]>();
	for (const lint of diagnostics) {
		const filePath = path.resolve(root, lint.path);
		const uri = vscode.Uri.file(filePath);
		const document = documents.get(uri.toString());
		let lines = diskLines.get(filePath);
		if (document === undefined && lines === undefined) {
			try {
				lines = readFileSync(filePath, "utf8").split(/\r\n|\r|\n/);
			} catch {
				lines = [];
			}
			diskLines.set(filePath, lines);
		}
		const existing = grouped.get(filePath)?.diagnostics ?? [];
		grouped.set(filePath, {
			uri,
			diagnostics: [
				...existing,
				...toDiagnostics(root, lint, (line) => {
					if (document !== undefined && line < document.lineCount) {
						return document.lineAt(line).firstNonWhitespaceCharacterIndex;
					}
					const text = lines?.[line];
					return text === undefined ? 0 : text.length - text.trimStart().length;
				}),
			],
		});
	}
	return grouped;
}

function toDiagnostics(
	root: string,
	lint: LintDiagnostic,
	startColumn: (line: number) => number,
): vscode.Diagnostic[] {
	const regions: LintDiagnostic["regions"] =
		lint.regions.length === 0 ? [{ startLine: 1, endLine: 1 }] : lint.regions;
	return regions.map((region) => {
		const range = new vscode.Range(
			region.startLine - 1,
			startColumn(region.startLine - 1),
			region.endLine - 1,
			Number.MAX_SAFE_INTEGER,
		);
		const severity =
			lint.severity === "error"
				? vscode.DiagnosticSeverity.Error
				: vscode.DiagnosticSeverity.Warning;
		const confidence = `${Math.round(lint.confidence * 100)}% confidence`;
		const diagnostic = new vscode.Diagnostic(
			range,
			`${plainMessage(lint.message)} (${confidence})`,
			severity,
		);
		diagnostic.source = "nllint";
		diagnostic.code = {
			value: lint.ruleId,
			target: vscode.Uri.file(path.resolve(root, lint.rulePath)),
		};
		if (lint.regions.length)
			annotationTargets.set(
				diagnostic,
				[
					lint.pairId,
					[
						region.annotationRange?.start ?? region.startLine,
						region.annotationRange?.end ?? region.endLine,
					].join("-"),
				].join(":"),
			);
		return diagnostic;
	});
}

function plainMessage(markdown: string): string {
	return markdown
		.split("\n")
		.map((line) => line.trim().replace(/^#+\s*/, ""))
		.filter((line) => line.length > 0)
		.join(" ");
}
