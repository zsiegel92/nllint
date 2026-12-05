import {parseAsString, useQueryState} from 'nuqs';
import {useEffect, useMemo, useRef, useState} from 'react';
import {Link} from 'react-router';
import {label, probability, rangeText} from './api';
import type {Api, Key, Labeler, Project, Run} from './api';
import {CodeBlock, CodeExcerpt, highlightLines, languageForPath} from './code';
import {Disclosure} from './disclosure';
import {gatewayQuery, tracePath} from './navigation';
import {RulePicker} from './rule-picker';
import {SelectColumn, SelectTable} from './select-table';

const disagreements = {
  both: 'MCP disagrees with pipeline and hosted agent',
  'pipeline-only': 'MCP disagrees with pipeline · no hosted result',
  'hosted-only': 'MCP disagrees with hosted agent',
} as const;
const disagreementOptions = [
  {value: 'both', label: 'Both'},
  {value: 'pipeline-only', label: 'Pipeline only'},
  {value: 'hosted-only', label: 'Hosted agent only'},
] as const;
const sortOptions = [
  {value: 'leverage', label: 'Review leverage'},
  {value: 'confidence-desc', label: 'Highest pipeline confidence'},
  {value: 'confidence-asc', label: 'Lowest pipeline confidence'},
  {value: 'newest', label: 'Newest'},
] as const;

type Disagreement = keyof typeof disagreements;
type Sort = typeof sortOptions[number]['value'];
type Candidate = {
  trace_id: string; file_path: string; project: string; rule_id: string; run_id: number; pair_id: number;
  file_confidence: number | null; start_line: number | null; end_line: number | null;
  mcp_decision: boolean; pipeline_decision: boolean; hosted_decision: boolean | null;
  hosted_labeler_name: string | null; disagreement: Disagreement;
};
type CandidatePage = {candidates: Candidate[]; more: boolean};
const pageSize = 20;

function candidateKey(candidate: Candidate) {
  return `${candidate.pair_id}:${candidate.start_line}:${candidate.end_line}`;
}

export function AcceleratedAnnotation({api, projects, keys, labelers, onError}: {
  api: Api; projects: Project[]; keys: Key[]; labelers: Labeler[]; onError: (message: string) => void;
}) {
  const [project, setProject] = useQueryState('project', parseAsString);
  const [key, setKey] = useState<number | null>(null);
  const [rules, setRules] = useState<string[]>([]);
  const [labeler, setLabeler] = useState<number | null>(null);
  const [disagreement, setDisagreement] = useState<Disagreement | null>(null);
  const [sort, setSort] = useState<Sort>('leverage');
  const scope = new URLSearchParams();
  if (project) scope.set('project', project);
  if (key !== null) scope.set('key_id', String(key));
  const search = JSON.stringify({
    reviewer: 'human', project, key_id: key, rule_version: rules, agent_labeler_id: labeler, disagreement, sort,
  });

  return <>
    <div className="page-heading"><h1>Accelerated annotation</h1></div>
    <section className="trace-search" aria-label="Review filters">
      <SelectTable>
        <SelectColumn label="Disagreement" clearable value={disagreement} options={[...disagreementOptions]}
          noSelectionOverlayText="All disagreements" onChange={setDisagreement}/>
        <SelectColumn label="Sort" value={sort} options={[...sortOptions]} onChange={setSort}/>
        <SelectColumn label="Project" clearable value={project} noSelectionOverlayText="All projects"
          options={projects.map(item => ({value: item.name, label: item.name}))}
          onChange={value => {void setProject(value); setRules([]);}}/>
        <SelectColumn label="API key" clearable value={key} noSelectionOverlayText="All keys"
          options={keys.map(item => ({value: item.id, label: item.name}))}
          onChange={value => {setKey(value); setRules([]);}}/>
        <RulePicker api={api} scope={scope.toString()} multiple value={rules} onChange={setRules}/>
        <SelectColumn label="Hosted labeler" clearable value={labeler} noSelectionOverlayText="Any labeler"
          options={labelers.map(item => ({value: item.id, label: item.name}))} onChange={setLabeler}/>
      </SelectTable>
    </section>
    <AnnotationQueue key={search} api={api} search={search} onError={onError}/>
  </>;
}

function AnnotationQueue({api, search, onError}: {api: Api; search: string; onError: (message: string) => void}) {
  const [batch, setBatch] = useState<CandidatePage>();
  const [offset, setOffset] = useState(0);
  const [revision, setRevision] = useState(0);
  const [skipped, setSkipped] = useState<Set<string>>(() => new Set());
  const [reviewed, setReviewed] = useState(0);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [loadedRun, setLoadedRun] = useState<Run>();
  const [sourceError, setSourceError] = useState<{runId: number; message: string}>();
  const actions = useRef<HTMLDivElement>(null);
  const candidate = batch?.candidates.find(item => !skipped.has(candidateKey(item)));

  useEffect(() => {
    let active = true;
    api.json<CandidatePage>('/accelerated-annotation/search', 'POST', {...JSON.parse(search), limit: pageSize, offset})
      .then(result => {if (active) setBatch(result);})
      .catch(error => {if (active) {setFailed(true); onError(error.message);}});
    return () => {active = false;};
  }, [api, offset, onError, revision, search]);

  const runId = candidate?.run_id;
  const run = loadedRun?.run_id === runId ? loadedRun : undefined;
  useEffect(() => {
    if (runId === undefined) return;
    let active = true;
    api.json<Run>(`/runs/${runId}`).then(result => {
      if (active) {
        setSourceError(undefined);
        setLoadedRun(result);
      }
    }).catch(error => {if (active) setSourceError({runId, message: error.message});});
    return () => {active = false;};
  }, [api, runId]);

  useEffect(() => {
    if (!candidate && batch?.more) {
      setBatch(undefined);
      setOffset(value => value + pageSize);
    }
  }, [batch, candidate]);

  function refresh() {
    setBatch(undefined);
    setFailed(false);
    setOffset(0);
    setRevision(value => value + 1);
  }

  async function save(decision: boolean) {
    if (!candidate || !run || busy) return;
    actions.current?.focus();
    setBusy(true);
    try {
      const expected = candidate.mcp_decision;
      if (candidate.start_line === null || candidate.end_line === null) {
        await api.file(candidate.pair_id, candidate.run_id, decision, false, expected);
      } else {
        await api.range(candidate.pair_id, candidate.start_line, candidate.end_line, decision, expected);
      }
      setReviewed(value => value + 1);
      refresh();
    } catch (error) {
      onError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return <section className="annotation-queue" aria-label="Review queue">
    <div className="matrix-bar">
      <span role="status">{reviewed} reviewed · {skipped.size} skipped</span>
      <button className="quiet" type="button" disabled={busy} onClick={() => {
        setSkipped(new Set());
        refresh();
      }}>Refresh queue</button>
    </div>
    {candidate ? <AnnotationCard key={candidateKey(candidate)} candidate={candidate} run={run}
      error={sourceError?.runId === runId ? sourceError?.message : undefined} busy={busy} onSave={save}/>
      : failed ? <p className="empty">Could not load review candidates.</p>
      : !batch || batch.more ? <p className="empty" role="status">Loading review queue…</p>
      : <p className="empty" role="status">No eligible disagreements remaining.</p>}
    <div className="annotation-actions" ref={actions} tabIndex={-1} role="group" aria-label="Annotate or skip" onKeyDown={event => {
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.repeat || !run || busy) return;
      if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
        event.preventDefault();
        void save(event.key === 'ArrowRight');
      }
    }}>
      <button type="button" disabled={busy || !run} aria-keyshortcuts="ArrowLeft" onClick={() => void save(false)}>← No violation</button>
      <button type="button" disabled={busy || !candidate} onClick={() => {
        if (!candidate) return;
        actions.current?.focus();
        setSkipped(values => new Set(values).add(candidateKey(candidate)));
      }}>Skip</button>
      <button type="button" className="primary" disabled={busy || !run} aria-keyshortcuts="ArrowRight" onClick={() => void save(true)}>Violates →</button>
    </div>
  </section>;
}

function AnnotationCard({candidate, run, error, busy, onSave}: {
  candidate: Candidate; run?: Run; error?: string; busy: boolean; onSave: (decision: boolean) => void;
}) {
  const swipe = useRef<{x: number; y: number} | null>(null);
  const {start_line: start, end_line: end} = candidate;
  const span = start !== null && end !== null ? {start, end} : undefined;
  const language = languageForPath(candidate.file_path);
  const lines = useMemo(() => run ? highlightLines(run.source, language) : [], [language, run]);

  const reviewLink = gatewayQuery(tracePath(candidate.project, candidate.trace_id), {
    run: candidate.run_id, mode: span ? 'ranges' : 'files', range: span ? `${span.start}-${span.end}` : null,
  });
  return <article className="annotation-card">
    <div className="panel-heading">
      <div>
        <div className="muted">{candidate.project} · {candidate.rule_id}</div>
        <h2>{candidate.file_path}</h2>
        <p>{span ? rangeText(span) : 'File decision'} · {disagreements[candidate.disagreement]}</p>
      </div>
      <Link to={reviewLink}>Open in Traces</Link>
    </div>
    <dl className="annotation-comparison"
      onPointerDown={event => {
        if (event.pointerType === 'touch' && event.isPrimary) {
          swipe.current = {x: event.clientX, y: event.clientY};
          event.currentTarget.setPointerCapture(event.pointerId);
        }
      }}
      onPointerCancel={() => {swipe.current = null;}}
      onPointerUp={event => {
        const start = swipe.current;
        swipe.current = null;
        if (!start || !run || busy || event.pointerType !== 'touch' || !event.isPrimary) return;
        const dx = event.clientX - start.x;
        if (Math.abs(dx) > 80 && Math.abs(dx) > Math.abs(event.clientY - start.y) * 1.5) onSave(dx > 0);
      }}>
      <div><dt>MCP</dt><dd>{label(candidate.mcp_decision)}</dd></div>
      <div><dt>Pipeline</dt><dd>{label(candidate.pipeline_decision)}
        {candidate.file_confidence !== null && <small>{probability(candidate.file_confidence)} file-check confidence</small>}
      </dd></div>
      <div><dt>{candidate.hosted_labeler_name || 'Hosted agent'}</dt>
        <dd>{candidate.hosted_decision === null ? 'No result' : label(candidate.hosted_decision)}</dd></div>
    </dl>
    {error ? <p role="alert">{error}</p> : !run ? <p role="status">Loading source and rule…</p> : <>
      <Disclosure label="Rule" defaultOpen><CodeBlock source={run.rule} language="markdown"/></Disclosure>
      {span && <div className="annotation-source" aria-label={`Source at ${rangeText(span)}`}>
        <CodeExcerpt lines={lines.slice(span.start - 1, span.end)}/>
      </div>}
      {span ? <Disclosure label="Full source"><CodeExcerpt lines={lines}/></Disclosure>
        : <div className="annotation-source" aria-label="Source"><CodeExcerpt lines={lines}/></div>}
    </>}
  </article>;
}
