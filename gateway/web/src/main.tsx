import type { z } from "zod";
import {
	keysSchema,
	labelersSchema,
	projectSchema,
	projectsSchema,
	queuedRequestSchema,
	runSchema,
	sessionSchema,
	signInMethodSchema,
	traceIdSchema,
	tracePageSchema,
	tracesSchema,
} from "./api-schemas";
import { AcceleratedAnnotation } from "./accelerated-annotation";
import { AlignmentPanel, BuildDataset, Datasets } from "./evaluation";
import { AgentRequestResults, useAgentRequest } from "./agentic";
import { LabelerSettings } from "./labeler-settings";
import { Keys, ModelSettings } from "./settings";
import { TraceFilters, traceSearchQuery } from "./trace-filters";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";
import { createRoot } from "react-dom/client";
import { useQueryStates } from "nuqs";
import {
	BrowserRouter,
	Link,
	matchRoutes,
	Navigate,
	useLocation,
	useNavigate,
} from "react-router";
import { NuqsAdapter } from "nuqs/adapters/react-router/v7";
import {
	closedReview,
	gatewayQuery,
	modelsPath,
	navigation,
	rangeParam,
	routes,
	sectionPaths,
	tracePath,
} from "./navigation";
import { Api } from "./api";
import type {
	Cell,
	Key,
	Label,
	Labeler,
	Project,
	Range,
	ReviewMode,
	Trace,
	TraceSelection,
} from "./api";
import type { Section } from "./navigation";
import { isLanguage, languageForPath } from "./code";
import { Matrix, ReviewPanel } from "./review";
import {
	findFileRange,
	findRangePage,
	rangePosition,
} from "./range-navigation";
import type { Direction, RangeNavigation, RangeStep } from "./range-navigation";
import { TableStages } from "./stage-selector";
import { TooltipProvider } from "./tooltip-button";
import { traceSelectionLimit } from "./trace-selection";
import type { TraceSelectionActions } from "./trace-selection";
import { Disclosure } from "./disclosure";
import { FilePenLine, RefreshCw } from "lucide-react";
import type { Bounds } from "./source-review";
import brandIcon from "./assets/what-the-smell.png";
import "./style.css";

const pageSize = 20;
const devVerifierKey = "nllint.dev-verifier";
const devReturnKey = "nllint.dev-return";

function base64Url(bytes: Uint8Array): string {
	return btoa(String.fromCharCode(...bytes))
		.replaceAll("+", "-")
		.replaceAll("/", "_")
		.replace(/=+$/, "");
}
function App() {
	const location = useLocation();
	const matched = matchRoutes([...routes], location)?.at(-1);
	const [authenticated, setAuthenticated] = useState<boolean>();
	const api = useMemo(() => new Api(), []);
	const [loginError, setLoginError] = useState("");
	useEffect(() => {
		async function checkSession() {
			const current = window.location;
			const ticket = new URLSearchParams(current.hash.slice(1)).get(
				"dev_ticket",
			);
			if (ticket) {
				history.replaceState(
					history.state,
					"",
					current.pathname + current.search,
				);
				const verifier = sessionStorage.getItem(devVerifierKey);
				const destination = sessionStorage.getItem(devReturnKey);
				sessionStorage.removeItem(devVerifierKey);
				sessionStorage.removeItem(devReturnKey);
				if (!verifier)
					throw new Error("Start remote sign-in again in this tab.");
				await api.request("/session/dev/exchange", "POST", {
					ticket,
					verifier,
				});
				if (
					destination?.startsWith("/") &&
					!destination.startsWith("//") &&
					new URL(destination, current.origin).origin === current.origin &&
					destination !== current.pathname + current.search
				) {
					current.replace(destination);
					return;
				}
			}
			const session = await api.json("/session", sessionSchema);
			setAuthenticated(session.authenticated);
		}
		checkSession().catch((error) => {
			setLoginError(error.message);
			setAuthenticated(false);
		});
	}, [api]);
	if (authenticated === undefined)
		return (
			<main className="entry">
				<p role="status">Checking session…</p>
			</main>
		);
	if (!authenticated)
		return (
			<Login
				api={api}
				initialError={loginError}
				login={() => setAuthenticated(true)}
			/>
		);
	if (!matched)
		return (
			<main className="entry">
				<section className="entry-card">
					<h1>Page not found</h1>
					<Link to="/traces">Back to traces</Link>
				</section>
			</main>
		);
	if (matched.route.id === "home")
		return <Navigate replace to={sectionPaths.traces} />;
	if (matched.route.id === "find")
		return <FindRanges api={api} run={matched.params.runId ?? ""} />;
	const section: Section =
		matched.route.id === "accelerated"
			? "accelerated"
			: matched.route.id === "datasets"
				? "datasets"
				: matched.route.id === "labelers"
					? "labelers"
					: matched.route.id === "keys"
						? "keys"
						: matched.route.id === "projects" || matched.route.id === "models"
							? "projects"
							: "traces";
	return (
		<Workspace
			api={api}
			section={section}
			project={matched.params.projectId ?? ""}
			traceId={matched.params.traceId}
			models={matched.params.pipelineId}
			logout={() => {
				api.request("/session", "DELETE").then(() => setAuthenticated(false));
			}}
		/>
	);
}

type SignInMethod = z.infer<typeof signInMethodSchema>;

function Login({
	api,
	login,
	initialError,
}: {
	api: Api;
	login: () => void;
	initialError: string;
}) {
	const [token, setToken] = useState("");
	const [method, setMethod] = useState<SignInMethod>();
	const [error, setError] = useState(initialError);
	const [waiting, setWaiting] = useState(false);
	useEffect(() => {
		api
			.json("/session/method", signInMethodSchema)
			.then(setMethod)
			.catch((error) => setError(error.message));
	}, [api]);

	async function remoteSignIn(method: SignInMethod) {
		try {
			const verifier = base64Url(crypto.getRandomValues(new Uint8Array(32)));
			const hash = await crypto.subtle.digest(
				"SHA-256",
				new TextEncoder().encode(verifier),
			);
			sessionStorage.setItem(devVerifierKey, verifier);
			sessionStorage.setItem(devReturnKey, location.pathname + location.search);
			const start = new URL("/api/session/github/start", method.app_url);
			start.searchParams.set("dev_challenge", base64Url(new Uint8Array(hash)));
			location.assign(start);
		} catch (error) {
			setError((error as Error).message);
		}
	}

	function submit(event: FormEvent) {
		event.preventDefault();
		setWaiting(true);
		api
			.request("/session", "POST", { token: token.trim() })
			.then(login)
			.catch((error) => setError(error.message))
			.finally(() => setWaiting(false));
	}
	const signIn =
		"/api/session/github/start?" +
		new URLSearchParams({ next: location.pathname + location.search });
	const remote = Boolean(
		method?.app_url &&
			location.hostname === "localhost" &&
			new URL(method.app_url).protocol === "https:",
	);
	return (
		<main className="entry">
			<form className="entry-card" onSubmit={submit}>
				<div className="brand">
					<img className="brand-icon" src={brandIcon} alt="" /> NLLint Gateway
				</div>
				<h1>Sign in</h1>
				{method?.github && !remote && (
					<a className="primary button-link" href={signIn}>
						Continue with GitHub
					</a>
				)}
				{method?.github &&
					remote &&
					(method.remote_dev_origin === location.origin ? (
						<button
							type="button"
							className="primary"
							onClick={() => remoteSignIn(method)}
						>
							Continue with GitHub
						</button>
					) : (
						<p>
							Set NLLINT_REMOTE_DEV_ORIGIN to {location.origin} on the backend
							to use GitHub from Vite.
						</p>
					))}
				{method?.github === false && (
					<>
						<label>
							Local development token
							<input
								type="password"
								autoComplete="current-password"
								required
								value={token}
								onChange={(event) => setToken(event.target.value)}
							/>
						</label>
						<button type="submit" className="primary" disabled={waiting}>
							Continue
						</button>
					</>
				)}
				{error && (
					<p role="alert" className="error">
						{error}
					</p>
				)}
			</form>
		</main>
	);
}

function FindRanges({ api, run }: { api: Api; run: string }) {
	const navigate = useNavigate();
	const [error, setError] = useState("");
	const [attempt, setAttempt] = useState(0);
	// biome-ignore lint/correctness/useExhaustiveDependencies: These dependencies intentionally trigger refreshes when the revision changes.
	useEffect(() => {
		let active = true;
		let timer: number | undefined;
		async function wait(trace: string) {
			const result = await api.json(
				`/runs/${encodeURIComponent(run)}`,
				runSchema,
			);
			if (!active) return;
			if (result.stage === "ready") {
				const view = await api.json(
					`/traces?${new URLSearchParams({ trace_id: trace })}`,
					tracesSchema,
				);
				if (!view.traces[0]) throw new Error("Trace not found");
				if (active)
					void navigate(
						gatewayQuery(tracePath(view.traces[0].project, trace), {
							run: Number(run),
							mode: "ranges",
						}),
						{ replace: true },
					);
			} else if (result.stage === "failed") {
				throw new Error(
					`Range processing failed${result.error ? ` (${result.error})` : ""}.`,
				);
			} else timer = window.setTimeout(() => wait(trace).catch(fail), 1400);
		}
		const fail = (error: Error) => {
			if (active) setError(error.message);
		};
		api
			.json(
				`/runs/${encodeURIComponent(run)}/find-ranges`,
				traceIdSchema,
				"POST",
			)
			.then((result) => {
				if (active) return wait(result.trace_id);
			})
			.catch(fail);
		return () => {
			active = false;
			clearTimeout(timer);
		};
	}, [api, navigate, run, attempt]);

	return (
		<main className="entry">
			<section className="entry-card">
				<div className="brand">
					<img className="brand-icon" src={brandIcon} alt="" /> NLLint Gateway
				</div>
				<h1>Finding ranges</h1>
				{error ? (
					<>
						<p role="alert" className="error">
							{error}
						</p>
						<button
							type="button"
							onClick={() => {
								setError("");
								setAttempt((value) => value + 1);
							}}
						>
							Try again
						</button>
					</>
				) : (
					<p role="status">
						<span className="spinner" /> Looking for possible violations and
						checking each range…
					</p>
				)}
				<Link to="/traces">Back to traces</Link>
			</section>
		</main>
	);
}

function Workspace({
	api,
	logout,
	section,
	project,
	traceId,
	models,
}: {
	api: Api;
	logout: () => void;
	section: Section;
	project: string;
	traceId?: string;
	models?: string;
}) {
	const navigate = useNavigate();
	const [query, setQuery] = useQueryStates(navigation, { history: "push" });
	const { mode, stages, key, rules } = query;
	const page = Math.max(0, query.page);
	const selectedTrace = query.reviewTrace ?? (query.run ? traceId : undefined);
	const [selection, setSelection] = useState<TraceSelection[]>([]);
	const [labelers, setLabelers] = useState<Labeler[]>([]);
	const [submittingRuns, setSubmittingRuns] = useState<number[] | null>(null);
	const [queuedAgent, setQueuedAgent] = useState<{
		id: number;
		run_ids: number[];
	}>();
	const [agentControlsOpen, setAgentControlsOpen] = useState(false);
	const [stoppingAgent, setStoppingAgent] = useState(false);
	const [sampleLimit, setSampleLimit] = useState<number>();
	const [sampleAllOnPage, setSampleAllOnPage] = useState(false);
	const [sampleThreshold, setSampleThreshold] = useState(1);
	const [agentOnly, setAgentOnly] = useState(false);
	const [keys, setKeys] = useState<Key[]>([]);
	const [projects, setProjects] = useState<Project[]>([]);
	const [filteredProjects, setFilteredProjects] = useState<Project[]>([]);
	const routingProject = projects.find((item) => String(item.id) === models);
	const [projectName, setProjectName] = useState("");
	const [tracePage, setTracePage] = useState<{
		path: string;
		traces: Trace[];
		more: boolean;
	}>();
	const [error, setError] = useState("");
	const [busy, setBusy] = useState(false);
	const [annotationBusy, setAnnotationBusy] = useState(false);
	// Only a fetch started after the write can release the annotation controls.
	const annotationRefresh = useRef<{ traceId: string } | undefined>(undefined);
	const [reload, setReload] = useState(0);
	const [reloadingTraces, setReloadingTraces] = useState(false);
	const [fallbackTrace, setFallbackTrace] = useState<Trace>();
	const refresh = useCallback(() => setReload((value) => value + 1), []);
	const finishAnnotationRefresh = useCallback(
		(request: { traceId: string } | undefined) => {
			if (request && annotationRefresh.current === request) {
				annotationRefresh.current = undefined;
				setAnnotationBusy(false);
			}
		},
		[],
	);
	const close = useCallback(() => {
		void setQuery(closedReview);
	}, [setQuery]);

	// biome-ignore lint/correctness/useExhaustiveDependencies: These dependencies intentionally trigger refreshes when the revision changes.
	useEffect(() => {
		let mounted = true;
		Promise.all([
			api.json("/keys", keysSchema),
			api.json("/projects", projectsSchema),
			api.json("/agentic-labelers", labelersSchema),
		])
			.then(([keys, projects, labelers]) => {
				if (mounted) {
					setKeys(keys);
					setProjects(projects);
					setLabelers(labelers);
				}
			})
			.catch((error) => {
				if (mounted) setError(error.message);
			});
		return () => {
			mounted = false;
		};
	}, [api, reload]);

	// biome-ignore lint/correctness/useExhaustiveDependencies: These dependencies intentionally trigger refreshes when the revision changes.
	useEffect(() => {
		if (!key || section !== "projects") return;
		let mounted = true;
		api
			.json(`/projects?${new URLSearchParams({ key_id: key })}`, projectsSchema)
			.then((items) => {
				if (mounted) setFilteredProjects(items);
			})
			.catch((error) => {
				if (mounted) setError(error.message);
			});
		return () => {
			mounted = false;
		};
	}, [api, key, reload, section]);

	const scope = useMemo(() => {
		const params = new URLSearchParams();
		if (key) params.set("key_id", key);
		if (project) params.set("project", project);
		if (traceId) params.set("trace_id", traceId);
		for (const version of rules) params.append("rule_version", version);
		return params;
	}, [key, project, traceId, rules]);
	const ruleScope = new URLSearchParams();
	if (project) ruleScope.set("project", project);
	if (key) ruleScope.set("key_id", key);
	if (traceId) ruleScope.set("trace_id", traceId);
	const search = traceSearchQuery(scope, query);
	const traceRequest = JSON.stringify({
		...search,
		limit: pageSize,
		offset: page * pageSize,
	});
	const data = tracePage?.path === traceRequest ? tracePage : undefined;
	// biome-ignore lint/correctness/useExhaustiveDependencies: These dependencies intentionally trigger refreshes when the revision changes.
	useEffect(() => {
		if (section !== "traces") return;
		let mounted = true;
		let timer: number;
		const annotation = annotationRefresh.current;
		function fetchData() {
			api
				.json(
					"/traces/search",
					tracePageSchema,
					"POST",
					JSON.parse(traceRequest),
				)
				.then((next) => {
					if (!mounted) return;
					setTracePage({ ...next, path: traceRequest });
					if (
						annotation?.traceId !== selectedTrace ||
						next.traces.some((trace) => trace.id === selectedTrace)
					)
						finishAnnotationRefresh(annotation);
					if (
						next.traces.some((trace) =>
							trace.cells.some(
								(cell) => !["ready", "failed"].includes(cell.stage),
							),
						)
					) {
						timer = window.setTimeout(fetchData, 2200);
					}
				})
				.catch((error) => {
					if (mounted) {
						setError(error.message);
						finishAnnotationRefresh(annotation);
					}
				})
				.finally(() => {
					if (mounted) setReloadingTraces(false);
				});
		}
		fetchData();
		return () => {
			mounted = false;
			clearTimeout(timer);
		};
	}, [
		api,
		finishAnnotationRefresh,
		reload,
		section,
		selectedTrace,
		traceRequest,
	]);

	function changeMode(next: ReviewMode) {
		void setQuery({ mode: next });
	}

	async function saveAnnotation(write: () => Promise<Response>) {
		if (annotationBusy || !selectedTrace) return;
		setAnnotationBusy(true);
		setError("");
		try {
			await write();
			annotationRefresh.current = { traceId: selectedTrace };
			refresh();
		} catch (error) {
			setError((error as Error).message);
			setAnnotationBusy(false);
		}
	}

	function saveRange(cell: Cell, range: Bounds, decision: Label) {
		void saveAnnotation(() =>
			api.range(cell.pair_id, range.start, range.end, decision),
		);
	}

	function saveFile(cell: Cell, decision: Label, rejectAll = false) {
		void saveAnnotation(() =>
			api.file(cell.pair_id, cell.run_id, decision, rejectAll),
		);
	}

	function createProject(event: FormEvent) {
		event.preventDefault();
		setBusy(true);
		setError("");
		api
			.json("/projects", projectSchema, "POST", { name: projectName.trim() })
			.then((created) => {
				setProjectName("");
				void navigate(
					gatewayQuery(modelsPath(created.id), { ...query, key: "" }),
				);
				refresh();
			})
			.catch((error) => setError(error.message))
			.finally(() => setBusy(false));
	}

	const traces = data?.traces ?? [];
	const visibleTrace = tracePage?.traces.find(
		(trace) => trace.id === selectedTrace,
	);
	// biome-ignore lint/correctness/useExhaustiveDependencies: These dependencies intentionally trigger refreshes when the revision changes.
	useEffect(() => {
		if (section !== "traces" || !selectedTrace || visibleTrace) return;
		let active = true;
		const annotation = annotationRefresh.current;
		api
			.json(
				`/traces?${new URLSearchParams({ trace_id: selectedTrace })}`,
				tracesSchema,
			)
			.then((result) => {
				if (active) {
					setFallbackTrace(result.traces[0]);
					finishAnnotationRefresh(annotation);
				}
			})
			.catch((error) => {
				if (active) {
					setError(error.message);
					finishAnnotationRefresh(annotation);
				}
			});
		return () => {
			active = false;
		};
	}, [
		api,
		finishAnnotationRefresh,
		reload,
		section,
		selectedTrace,
		visibleTrace,
	]);

	const agentStatus = useAgentRequest(
		api,
		section === "traces" ? query.agentRequest : null,
		refresh,
		setError,
	);
	const agentBusy =
		submittingRuns !== null ||
		Boolean(query.agentRequest && !agentStatus?.done);
	const selectedLabeler =
		labelers.find((item) => item.id === query.agent) ?? labelers[0];
	const pageSelection = traces.flatMap((trace) =>
		trace.matching_run_ids.map((run_id) => ({ trace_id: trace.id, run_id })),
	);
	const visibleLabeledRuns = new Set(
		traces
			.flatMap((trace) => trace.cells)
			.filter((cell) =>
				cell.agentic_labels.some(
					(result) => result.labeler_id === selectedLabeler?.id,
				),
			)
			.map((cell) => cell.run_id),
	);
	if (agentStatus && agentStatus.labeler_id === selectedLabeler?.id) {
		for (const item of agentStatus.items) {
			if (item.run_id !== null && item.status === "completed")
				visibleLabeledRuns.add(item.run_id);
		}
	}
	const queuedRuns =
		!agentStatus && queuedAgent?.id === query.agentRequest
			? queuedAgent.run_ids
			: [];
	const pendingAgentRuns = new Set(submittingRuns ?? queuedRuns);
	for (const item of agentStatus?.items ?? []) {
		if (item.run_id !== null && item.status === "pending")
			pendingAgentRuns.add(item.run_id);
	}
	const pageMatchCount = new Set(pageSelection.map((item) => item.run_id)).size;
	const sampleCount = sampleLimit ?? Math.min(100, pageMatchCount || 10);
	const browsingRequest = agentOnly && query.agentRequest !== null;
	const selectedRuns = [
		...new Set(selection.map((item) => item.run_id)),
	].filter((id) => !visibleLabeledRuns.has(id));
	const selectionKey = (item: TraceSelection) =>
		`${item.trace_id}:${item.run_id}`;
	const selected = new Set(selection.map(selectionKey));
	function selectItems(items: TraceSelection[]) {
		setSelection((current) =>
			[
				...new Map(
					[...current, ...items].map((item) => [selectionKey(item), item]),
				).values(),
			].slice(0, traceSelectionLimit),
		);
	}
	const selectionActions: TraceSelectionActions = {
		items: selection,
		matchingOnPage: pageSelection.length,
		addPageMatches: () => selectItems(pageSelection),
		clear: () => setSelection([]),
	};
	function toggleItem(item: TraceSelection) {
		if (selected.has(selectionKey(item))) {
			setSelection((current) =>
				current.filter((entry) => selectionKey(entry) !== selectionKey(item)),
			);
		} else selectItems([item]);
	}
	async function queueAgent(ids?: number[]) {
		if (agentBusy || (ids && !ids.length)) return;
		if (!ids && sampleAllOnPage && !pageMatchCount) return;
		if (!selectedLabeler) {
			setAgentControlsOpen(true);
			return;
		}
		setSubmittingRuns(ids ?? []);
		setStoppingAgent(false);
		setError("");
		const target = ids
			? { run_ids: ids }
			: {
					sample: {
						...search,
						limit: sampleAllOnPage ? undefined : sampleCount,
					},
					...(sampleAllOnPage
						? { sample_trace_ids: traces.map((trace) => trace.id) }
						: { sample_priority_trace_ids: traces.map((trace) => trace.id) }),
					sample_all_on_page: sampleAllOnPage,
					below_confidence: sampleThreshold,
				};
		try {
			const next = await api.json(
				"/agent-requests",
				queuedRequestSchema,
				"POST",
				{ labeler_id: selectedLabeler.id, ...target },
			);
			setQueuedAgent(next);
			await setQuery({ agentRequest: next.id });
		} catch (error) {
			setError((error as Error).message);
		} finally {
			setSubmittingRuns(null);
		}
	}

	async function stopAgentBatch() {
		if (!query.agentRequest) return;
		setStoppingAgent(true);
		try {
			await api.request(`/agent-requests/${query.agentRequest}/cancel`, "POST");
		} catch (error) {
			setError((error as Error).message);
			setStoppingAgent(false);
		}
	}
	const active =
		visibleTrace ??
		(fallbackTrace?.id === selectedTrace ? fallbackTrace : undefined);
	const current = active?.cells.find((cell) => cell.run_id === query.run);
	const language =
		query.syntax && isLanguage(query.syntax) ? query.syntax : undefined;
	const rangePageScope = JSON.stringify([
		traceRequest,
		section,
		mode,
		selectedTrace,
		query.run,
		query.range,
		agentOnly,
		browsingRequest,
	]);
	const [rangePageMove, setRangePageMove] = useState<{
		scope: string;
		direction: Direction;
	}>();
	const rangePagePending = rangePageMove?.scope === rangePageScope;

	useEffect(() => {
		if (!rangePageMove) return;
		if (rangePageMove.scope !== rangePageScope) {
			setRangePageMove(undefined);
			return;
		}
		let active = true;
		const { direction } = rangePageMove;

		async function findPage() {
			const request = JSON.parse(traceRequest);
			const next = await findRangePage(
				page,
				direction,
				agentOnly,
				async (nextPage) => {
					const payload = { ...request, offset: nextPage * pageSize };
					const result = await api.json(
						"/traces/search",
						tracePageSchema,
						"POST",
						payload,
					);
					if (active) return { ...result, path: JSON.stringify(payload) };
				},
			);
			if (!active) return;
			if (next) {
				const { target } = next;
				setTracePage(next.result);
				await setQuery({
					page: next.page,
					reviewTrace: target.trace.id,
					run: target.cell.run_id,
					range: rangeParam(target.range),
					syntax: null,
				});
				return;
			}
			setError(
				direction === 1
					? "No ranges on later pages."
					: "No ranges on earlier pages.",
			);
		}

		void findPage()
			.catch((error: Error) => {
				if (active) setError(error.message);
			})
			.finally(() => {
				if (active) setRangePageMove(undefined);
			});
		return () => {
			active = false;
		};
	}, [
		agentOnly,
		api,
		page,
		rangePageMove,
		rangePageScope,
		setQuery,
		traceRequest,
	]);
	const open = (
		trace: Trace,
		cell: Cell | undefined,
		view: ReviewMode,
		range?: Range,
	) => {
		void setQuery({
			run: cell?.run_id ?? null,
			reviewTrace: trace.id,
			mode: view,
			range: range ? rangeParam(range) : null,
			syntax: selectedTrace === trace.id ? query.syntax : null,
		});
	};

	function navigateRanges(
		trace: Trace,
		cell: Cell,
		range: Range,
	): RangeNavigation {
		const { ranges, index } = rangePosition(trace, cell, range, agentOnly);
		function step(direction: Direction): RangeStep {
			const nearby = ranges[index + direction];
			if (nearby)
				return {
					scope: "range",
					go: () => open(trace, nearby.cell, "ranges", nearby.range),
				};
			const file = browsingRequest
				? undefined
				: findFileRange(traces, direction, agentOnly, trace.id);
			if (file)
				return {
					scope: "file",
					go: () => open(file.trace, file.cell, "ranges", file.range),
				};
			const canPaginate =
				!traceId &&
				!browsingRequest &&
				data &&
				(direction === -1 ? page > 0 : data.more);
			return {
				scope: "page",
				go: canPaginate
					? () => {
							setError("");
							setRangePageMove({ scope: rangePageScope, direction });
						}
					: undefined,
			};
		}
		return {
			previous: step(-1),
			next: step(1),
			position: index + 1,
			total: ranges.length,
		};
	}
	return (
		<>
			<header className="topbar">
				<Link className="brand" to="/traces">
					<img className="brand-icon" src={brandIcon} alt="" /> NLLint Gateway
				</Link>
				<nav aria-label="Workspace">
					<Link
						to="/traces"
						aria-current={section === "traces" ? "page" : undefined}
					>
						Traces
					</Link>
					<Link
						to={sectionPaths.accelerated}
						aria-current={section === "accelerated" ? "page" : undefined}
					>
						Accelerated annotation
					</Link>
					<Link
						to="/pipelines"
						aria-current={section === "projects" ? "page" : undefined}
					>
						Projects
					</Link>
					<Link
						to="/agentic-labelers"
						aria-current={section === "labelers" ? "page" : undefined}
					>
						Agent labelers
					</Link>
					<Link
						to={sectionPaths.datasets}
						aria-current={section === "datasets" ? "page" : undefined}
					>
						Datasets
					</Link>
					<Link
						to="/api-keys"
						aria-current={section === "keys" ? "page" : undefined}
					>
						API keys
					</Link>
				</nav>
				<button className="quiet" type="button" onClick={logout}>
					Sign out
				</button>
			</header>
			<main
				className={
					section === "traces"
						? `workspace trace-workspace${active ? " with-review" : ""}`
						: "workspace"
				}
			>
				<section className="workspace-main">
					{error && (
						<p role="alert" className="error">
							{error}{" "}
							<button type="button" onClick={() => setError("")}>
								Dismiss
							</button>
						</p>
					)}
					{section === "traces" && (
						<>
							<div className="page-heading">
								<div>
									<h1>{traceId ? "Trace review" : "Lint traces"}</h1>
									<p className="muted trace-intro">
										Each row is a file snapshot. Each rule has its own results
										for that file.
									</p>
								</div>
							</div>
							{traceId && (
								<Link
									to={gatewayQuery(tracePath(project), {
										...query,
										...closedReview,
										page: null,
									})}
								>
									← Project traces
								</Link>
							)}
							<section
								className="trace-filter-group"
								aria-label="Trace filters"
							>
								<TraceFilters
									api={api}
									query={query}
									setQuery={setQuery}
									project={project}
									projects={projects}
									keys={keys}
									labelers={labelers}
									ruleScope={ruleScope.toString()}
									onError={setError}
								/>
								<div className="trace-table-actions">
									<div className="trace-view-options">
										<TableStages
											selected={stages}
											inactive={agentOnly}
											onChange={(stages) => {
												setAgentOnly(false);
												void setQuery({ stages });
											}}
										/>
										<div className="trace-agent-view">
											<button
												type="button"
												aria-pressed={agentOnly}
												onClick={() => setAgentOnly((value) => !value)}
											>
												Agent results only
											</button>
										</div>
									</div>
									<button
										className="quiet icon-label"
										type="button"
										aria-busy={reloadingTraces}
										disabled={reloadingTraces}
										onClick={() => {
											setReloadingTraces(true);
											refresh();
										}}
									>
										<RefreshCw size={16} aria-hidden="true" />
										Reload traces
									</button>
								</div>
							</section>
							<section className="trace-actions" aria-label="Trace actions">
								<div className="trace-action-panels">
									<Disclosure
										label={
											<span className="icon-label">
												{agentBusy ? (
													<span className="spinner" aria-hidden="true" />
												) : (
													<FilePenLine size={17} aria-hidden="true" />
												)}
												<span>
													Agentic Labeling
													{agentBusy && (
														<span className="sr-only"> in progress</span>
													)}
													{Boolean(agentStatus?.counts.failed) && (
														<small className="action-title-count">
															{" "}
															{agentStatus?.counts.failed} failed
														</small>
													)}
												</span>
											</span>
										}
										open={agentControlsOpen}
										onOpenChange={setAgentControlsOpen}
									>
										<div className="agent-controls">
											{selectedLabeler ? (
												<>
													<label>
														<span className="icon-label">
															<FilePenLine size={15} aria-hidden="true" />
															Labeler to run
														</span>
														<select
															value={selectedLabeler.id}
															disabled={agentBusy}
															onChange={(event) =>
																void setQuery({
																	agent: Number(event.target.value),
																})
															}
														>
															{labelers.map((item) => (
																<option key={item.id} value={item.id}>
																	{item.name}
																	{item.built_in ? " (built-in)" : ""}
																</option>
															))}
														</select>
													</label>
													<form
														className="agent-sample"
														onSubmit={(event) => {
															event.preventDefault();
															void queueAgent();
														}}
													>
														<fieldset
															className="sample-choices"
															disabled={agentBusy}
														>
															<legend>Run count</legend>
															<div className="sample-limit">
																<label>
																	<input
																		type="radio"
																		name="sample-size"
																		checked={!sampleAllOnPage}
																		aria-describedby="sample-priority-note"
																		onChange={() => setSampleAllOnPage(false)}
																	/>
																	Max runs
																</label>
																<input
																	type="number"
																	aria-label="Maximum number of runs"
																	required
																	min={1}
																	max={100}
																	disabled={sampleAllOnPage}
																	value={
																		Number.isNaN(sampleCount) ? "" : sampleCount
																	}
																	onChange={(event) =>
																		setSampleLimit(event.target.valueAsNumber)
																	}
																/>
															</div>
															<label>
																<input
																	type="radio"
																	name="sample-size"
																	checked={sampleAllOnPage}
																	onChange={() => setSampleAllOnPage(true)}
																/>
																Any on page
															</label>
															<small
																className="sample-priority-note"
																id="sample-priority-note"
															>
																Max runs starts on this page and fills any
																remaining slots from off-page filter matches.
															</small>
														</fieldset>
														<label>
															File confidence cutoff{" "}
															<input
																type="number"
																required
																min={0}
																max={1}
																step="any"
																value={
																	Number.isNaN(sampleThreshold)
																		? ""
																		: sampleThreshold
																}
																onChange={(event) =>
																	setSampleThreshold(event.target.valueAsNumber)
																}
															/>
														</label>
														<button
															type="submit"
															disabled={
																agentBusy ||
																(sampleAllOnPage && !pageMatchCount)
															}
															title="Within each group, queue the lowest-confidence unlabeled runs first. A cutoff of 1 includes all confidence levels."
														>
															Queue sample
														</button>
													</form>
													{selection.length > 0 && (
														<button
															type="button"
															disabled={agentBusy || !selectedRuns.length}
															onClick={() => void queueAgent(selectedRuns)}
														>
															Queue selected runs
														</button>
													)}
													{query.agentRequest && (
														<div className="agent-request-status">
															<span role="status">
																{agentStatus
																	? `Request #${agentStatus.id} · ${agentStatus.counts.completed} completed · ${agentStatus.counts.pending} pending${agentStatus.counts.failed ? ` · ${agentStatus.counts.failed} failed` : ""}${agentStatus.counts.cancelled ? ` · ${agentStatus.counts.cancelled} cancelled` : ""}`
																	: `Loading request #${query.agentRequest}…`}
															</span>
															{agentStatus && !agentStatus.done && (
																<button
																	type="button"
																	disabled={stoppingAgent}
																	onClick={() => void stopAgentBatch()}
																>
																	Cancel queued runs
																</button>
															)}
															<Link
																to={gatewayQuery(sectionPaths.accelerated, {
																	agentRequest: query.agentRequest,
																})}
															>
																Review disagreements
															</Link>
															{Boolean(agentStatus?.counts.failed) && (
																<details>
																	<summary>Request errors</summary>
																	<ul>
																		{agentStatus?.items
																			.filter(
																				(item) => item.status === "failed",
																			)
																			.map((item) => (
																				<li key={item.run_id}>
																					Run {item.run_id} ·{" "}
																					{item.result?.error}
																				</li>
																			))}
																	</ul>
																</details>
															)}
														</div>
													)}
												</>
											) : (
												<Link to="/agentic-labelers">
													Set up an agent labeler
												</Link>
											)}
										</div>
									</Disclosure>
									<BuildDataset
										api={api}
										selection={selectionActions}
										onError={setError}
									/>
								</div>
							</section>
							{!traceId && !browsingRequest && (
								<nav
									className="matrix-bar pagination trace-pagination"
									aria-label="Trace pages"
								>
									<button
										type="button"
										disabled={!page}
										onClick={() => void setQuery({ page: page - 1 })}
									>
										← Previous
									</button>
									<span>Page {page + 1}</span>
									<button
										type="button"
										disabled={!data?.more}
										onClick={() => void setQuery({ page: page + 1 })}
									>
										Next →
									</button>
								</nav>
							)}
							{browsingRequest ? (
								<AgentRequestResults
									request={agentStatus}
									reviewLink={(item) => {
										const trace = item.trace_id ?? item.result?.trace_id;
										return trace && item.run_id !== null
											? gatewayQuery(tracePath(project, traceId), {
													...query,
													run: item.run_id,
													reviewTrace: trace,
													mode: "ranges",
													range: null,
													syntax: null,
												})
											: undefined;
									}}
								/>
							) : tracePage ? (
								<div inert={!data}>
									<Matrix
										selected={selected}
										onSelect={toggleItem}
										agentOnly={agentOnly}
										compareLink={(trace) =>
											gatewayQuery(tracePath(trace.project), {
												pathContains: trace.file_path,
												key: String(trace.key_id),
												sort: "newest",
											})
										}
										agent={{
											run: (ids) => void queueAgent(ids),
											labeler: selectedLabeler,
											busy: agentBusy,
											pendingRuns: pendingAgentRuns,
											labeledRuns: visibleLabeledRuns,
										}}
										traces={tracePage.traces}
										stages={stages}
										open={open}
										languages={
											selectedTrace && language
												? { [selectedTrace]: language }
												: {}
										}
										openFile={(trace) => open(trace, undefined, "files")}
										traceLink={(trace) =>
											gatewayQuery(tracePath(trace.project, trace.id), {
												...query,
												...closedReview,
												page: null,
											})
										}
										selectedRules={rules}
										onRule={(version) =>
											void setQuery({
												rules: rules.includes(version)
													? rules.filter((id) => id !== version)
													: [...rules, version],
												page: null,
											})
										}
									/>
								</div>
							) : (
								<p role="status">Loading traces…</p>
							)}
						</>
					)}
					{section === "accelerated" && (
						<AcceleratedAnnotation
							api={api}
							projects={projects}
							keys={keys}
							labelers={labelers}
							onError={setError}
						/>
					)}
					{section === "datasets" && (
						<>
							<Datasets api={api} onError={setError} />
							<AlignmentPanel
								api={api}
								projects={projects}
								labelers={labelers}
								onError={setError}
							/>
						</>
					)}
					{section === "labelers" && (
						<LabelerSettings
							api={api}
							items={labelers}
							refresh={refresh}
							onError={setError}
							onDeleted={(id) =>
								setLabelers((items) => items.filter((item) => item.id !== id))
							}
						/>
					)}
					{section === "keys" && (
						<Keys api={api} keys={keys} refresh={refresh} onError={setError} />
					)}
					{section === "projects" && (
						<>
							<h1>Projects</h1>
							<p>
								A project groups lint traces and model settings under the{" "}
								<code>project_id</code> from your lint configuration.
							</p>
							<form className="create-project" onSubmit={createProject}>
								<label>
									Project ID
									<input
										value={projectName}
										maxLength={200}
										required
										onChange={(event) => setProjectName(event.target.value)}
									/>
								</label>
								<button
									type="submit"
									className="primary"
									disabled={busy || !projectName.trim()}
								>
									Create project
								</button>
							</form>
							<p className="muted">
								The first lint request creates the project automatically. Create
								it here to choose its models in advance.
							</p>
							<div className="filters">
								<label>
									Filter by API key
									<select
										value={key}
										onChange={(event) =>
											void setQuery({ key: event.target.value, page: null })
										}
									>
										<option value="">All keys</option>
										{keys.map((item) => (
											<option key={item.id} value={item.id}>
												{item.name}
											</option>
										))}
									</select>
								</label>
							</div>
							{(key ? filteredProjects : projects).length ? (
								<table className="settings-table">
									<thead>
										<tr>
											<th>Project</th>
											<th>Rules</th>
											<th title="Unique lint requests recorded as traces">
												Requests
											</th>
											<th>Include rule history from</th>
											<th>Models</th>
										</tr>
									</thead>
									<tbody>
										{(key ? filteredProjects : projects).map((item) => (
											<tr key={item.id}>
												<th>
													<Link
														to={gatewayQuery(tracePath(item.name), { key })}
													>
														{item.name}
													</Link>
												</th>
												<td>{item.rules}</td>
												<td>{item.requests.toLocaleString()}</td>
												<td>
													<select
														aria-label={`Include rule history from another project for ${item.name}`}
														value={item.parent ?? ""}
														onChange={(event) => {
															api
																.request(
																	`/projects/${item.id}/inheritance`,
																	"PUT",
																	{ parent: event.target.value || null },
																)
																.then(refresh)
																.catch((error) => setError(error.message));
														}}
													>
														<option value="">This project only</option>
														{projects
															.filter((parent) => parent.id !== item.id)
															.map((parent) => (
																<option value={parent.name} key={parent.id}>
																	{parent.name}
																</option>
															))}
													</select>
												</td>
												<td>
													<button
														type="button"
														onClick={() =>
															void navigate(
																gatewayQuery(modelsPath(item.id), { key }),
															)
														}
													>
														Configure models
													</button>
												</td>
											</tr>
										))}
									</tbody>
								</table>
							) : (
								<div className="empty">
									{key
										? "No projects have work submitted using this API key."
										: "No projects yet."}
								</div>
							)}
							{routingProject && (
								<ModelSettings
									key={routingProject.id}
									api={api}
									project={routingProject}
									close={() =>
										void navigate(gatewayQuery(sectionPaths.projects, { key }))
									}
								/>
							)}
						</>
					)}
				</section>
				{section === "traces" && active && (
					<ReviewPanel
						key={`${active.id}:${current?.run_id ?? "all"}`}
						api={api}
						cell={current}
						trace={active}
						mode={mode}
						close={close}
						refresh={refresh}
						saveFile={saveFile}
						saveRange={saveRange}
						busy={annotationBusy}
						language={language ?? languageForPath(active.file_path)}
						onLanguage={(syntax) => void setQuery({ syntax })}
						onMode={changeMode}
						selectedRange={query.range}
						onRange={(range) => void setQuery({ range: rangeParam(range) })}
						navigateRanges={(cell, range) =>
							navigateRanges(active, cell, range)
						}
						navigationPending={rangePagePending}
						onAllRules={() => open(active, undefined, mode)}
					/>
				)}
			</main>
		</>
	);
}

const root = document.getElementById("root");
if (!root) throw new Error("Root element not found");
createRoot(root).render(
	<BrowserRouter>
		<NuqsAdapter>
			<TooltipProvider delayDuration={200}>
				<App />
			</TooltipProvider>
		</NuqsAdapter>
	</BrowserRouter>,
);
