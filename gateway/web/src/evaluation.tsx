import {useEffect, useState} from 'react';
import type {FormEvent} from 'react';
import {Download} from 'lucide-react';
import {probability} from './api';
import {parseAsInteger, useQueryState} from 'nuqs';
import {useAgentRequest} from './agentic';
import type {Api, Labeler, Project} from './api';
import {Link} from 'react-router';
import {evaluationSplits, gatewayQuery, sectionPaths, tracePath} from './navigation';
import {RulePicker} from './rule-picker';
import {SelectColumn, SelectTable} from './select-table';
import {TraceSelectionPanel} from './trace-selection';
import type {TraceSelectionActions} from './trace-selection';

type EvalSet = {id: number; name: string; examples: number; baseline_rule_version: string};
type Span = {start: number; end: number};
type Score = {
  file_counts: Record<string, number>;
  exact_range_counts: Record<string, number>;
  exact_range_examples: number;
  file_metrics: Record<string, number | null>;
  exact_range_metrics: Record<string, number | null>;
  examples: {reference_run_id: number; run_id: number | null; path: string; project: string; trace_id: string | null;
    outcome: string; expected: boolean; predicted: boolean | null; range_mismatch: boolean;
    expected_ranges: Span[] | null; predicted_ranges: Span[] | null}[];
  more: boolean;
};

export function BuildDataset({api, selection, onError}: {
  api: Api; selection: TraceSelectionActions; onError: (message: string) => void;
}) {
  const [name, setName] = useState('');
  const [source, setSource] = useState<'human' | 'mcp'>('human');
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(false);
  async function saveSet(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setStatus('');
    try {
      const examples = [...new Set(selection.items.map(item => item.run_id))].map(run_id => ({run_id}));
      const set = await api.json<EvalSet>('/eval-sets', 'POST', {name: name.trim(), annotation_source: source, examples});
      setName('');
      setStatus(`Saved ${set.examples} examples to ${set.name}`);
    } catch (error) {
      onError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return <TraceSelectionPanel title="Build dataset" selection={selection} detailsTitle="Save dataset">
    {selection.items.length > 0 && <>
      <p>Select runs from one rule revision. Each needs a file annotation from the source you choose.</p>
      <form className="create-project" onSubmit={saveSet}>
        <label>Dataset name<input required maxLength={120} value={name} onChange={event => setName(event.target.value)}/></label>
        <fieldset className="dataset-annotation-source">
          <legend>Annotation source</legend>
          <label className="inline-check"><input type="radio" name="dataset-annotation-source" checked={source === 'human'}
            onChange={() => setSource('human')}/>Human only</label>
          <label className="inline-check"><input type="radio" name="dataset-annotation-source" checked={source === 'mcp'}
            onChange={() => setSource('mcp')}/>All MCP annotations</label>
        </fieldset>
        <button className="primary" disabled={busy || !name.trim()}>Save dataset</button>
      </form>
      {status && <p role="status">{status} · <Link to={sectionPaths.datasets}>View datasets</Link></p>}
    </>}
  </TraceSelectionPanel>;
}

const fileLabels: Record<string, string> = {
  tp: 'True positives', fp: 'False positives', tn: 'True negatives', fn: 'False negatives',
  missing: 'Missing', failed: 'Failed', incomplete: 'Incomplete',
};

const metricLabels: Record<string, string> = {precision: 'Precision', recall: 'Recall', f1: 'F1'};
function Metrics({values}: {values: Record<string, number | null>}) {
  return <p>{Object.entries(values).map(([metric, value]) =>
    `${metricLabels[metric]} ${value === null ? '—' : `${(value * 100).toFixed(1)}%`}`).join(' · ')}</p>;
}
function spans(items: Span[] | null) {
  return items?.length ? items.map(item => `L${item.start}${item.end === item.start ? '' : `–${item.end}`}`).join(', ') : '';
}

export function Datasets({api, onError}: {api: Api; onError: (message: string) => void}) {
  const [sets, setSets] = useState<EvalSet[]>([]);
  const [setId, setSetId] = useState<number | null>(null);
  const [version, setVersion] = useState<string | null>(null);
  const [threshold, setThreshold] = useState('0.8');
  const [score, setScore] = useState<Score>();
  const [baselineScore, setBaselineScore] = useState<Score>();
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let active = true;
    api.json<EvalSet[]>('/eval-sets').then(rows => {if (active) setSets(rows);})
      .catch(error => {if (active) onError(error.message);});
    return () => {active = false;};
  }, [api, onError]);
  async function evaluate(event: FormEvent) {
    event.preventDefault();
    if (setId === null || version === null || busy) return;
    setScore(undefined);
    setBaselineScore(undefined);
    setBusy(true);
    try {
      const path = `/eval-sets/${setId}/score`;
      const baseline = sets.find(item => item.id === setId)?.baseline_rule_version;
      const [candidate, original] = await Promise.all([
        api.json<Score>(path, 'POST', {rule_version: version, threshold: Number(threshold)}),
        baseline && baseline !== version
          ? api.json<Score>(path, 'POST', {rule_version: baseline, threshold: Number(threshold), examples: 'none'})
          : undefined,
      ]);
      setScore(candidate);
      setBaselineScore(original);
    } catch (error) {
      onError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return <>
    <h1>Datasets</h1>
    <p>Build a dataset from selected runs in <Link to={sectionPaths.traces}>Traces</Link>, then download it as JSONL or use it to score a rule revision.</p>
    {sets.length ? <table className="settings-table dataset-table">
      <thead><tr><th scope="col">Dataset</th><th scope="col">Examples</th><th scope="col">Download</th></tr></thead>
      <tbody>{sets.map(item => <tr key={item.id}>
        <th scope="row">{item.name}</th><td>{item.examples}</td>
        <td><a className="primary icon-label dataset-download" href={`/api/eval-sets/${item.id}/export`}
          aria-label={`Download JSONL for ${item.name}`}><Download size={16} aria-hidden="true"/>Download JSONL</a></td>
      </tr>)}</tbody>
    </table> : <p className="empty">No datasets yet.</p>}
    {sets.length > 0 && <form className="dataset-score" onSubmit={evaluate}>
      <SelectTable>
        <SelectColumn label="Dataset" clearable value={setId} noSelectionOverlayText="Choose a dataset"
          options={sets.map(item => ({value: item.id, label: item.name}))} disabled={busy}
          onChange={id => {
            setSetId(id);
            setVersion(sets.find(item => item.id === id)?.baseline_rule_version ?? null);
            setScore(undefined);
          }}/>
        <RulePicker api={api} value={version} disabled={busy}
          onChange={next => {setVersion(next); setScore(undefined);}}/>
      </SelectTable>
      <div className="create-project">
      <label>Minimum range confidence<input type="number" min={0} max={1} step={0.01} required
        value={threshold} onChange={event => {setThreshold(event.target.value); setScore(undefined);}}/></label>
      <button className="primary" disabled={busy || setId === null || !version}>Score revision</button>
      </div>
    </form>}
    {score && <section>
      <h2>File outcomes</h2>
      <dl className="eval-counts">{Object.entries(score.file_counts).map(([key, count]) =>
        <div key={key}><dt>{fileLabels[key]}</dt><dd>{count}</dd>{baselineScore && <small>Baseline {baselineScore.file_counts[key]}</small>}</div>)}</dl>
      <Metrics values={score.file_metrics}/>
      {baselineScore && <div className="muted">Baseline <Metrics values={baselineScore.file_metrics}/></div>}
      <h2>Exact range outcomes</h2>
      <p>{score.exact_range_examples} evaluated examples with complete reference ranges</p>
      <dl className="eval-counts">{Object.entries(score.exact_range_counts).map(([key, count]) =>
        <div key={key}><dt>{fileLabels[key]}</dt><dd>{count}</dd>{baselineScore && <small>Baseline {baselineScore.exact_range_counts[key]}</small>}</div>)}</dl>
      <Metrics values={score.exact_range_metrics}/>
      {baselineScore && <div className="muted">Baseline <Metrics values={baselineScore.exact_range_metrics}/></div>}
      {score.examples.length > 0 && <table><thead><tr><th>File</th><th>Outcome</th><th>Expected</th><th>Pipeline</th></tr></thead><tbody>
        {score.examples.map(example => <tr key={example.reference_run_id}>
          <td>{example.trace_id && example.run_id
            ? <Link to={gatewayQuery(tracePath(example.project, example.trace_id), {run: example.run_id, mode: 'ranges'})}>{example.path}</Link>
            : example.path}</td>
          <td>{example.range_mismatch && ['tp', 'tn'].includes(example.outcome) ? 'Range mismatch' : fileLabels[example.outcome] ?? example.outcome}</td>
          <td>{example.expected ? 'Violation' : 'No violation'} <small>{spans(example.expected_ranges)}</small></td>
          <td>{example.predicted == null ? 'Unavailable' : example.predicted ? 'Violation' : 'No violation'} <small>{spans(example.predicted_ranges)}</small></td>
        </tr>)}
      </tbody></table>}
      {score.more && <p>Showing the first {score.examples.length} mismatches.</p>}
    </section>}
  </>;
}

const splits = evaluationSplits;
type Split = typeof splits[number];
type Alignment = {
  ready: boolean; minimum: number; counts: Record<Split, number>;
  scores?: Record<string, {accuracy: number | null; compared: number; total: number; false_positives: number; false_negatives: number}>;
  hosted_vs_agent_review?: {accuracy: number | null; compared: number} | null;
};
const systems: Record<string, string> = {
  pipeline_file: 'Pipeline file check', pipeline_ranges: 'Pipeline findings',
  agent_review: 'MCP / CLI review', hosted: 'Hosted agent',
};
const noRefresh = () => {};

export function AlignmentPanel({api, projects, labelers, onError}: {
  api: Api; projects: Project[]; labelers: Labeler[]; onError: (message: string) => void;
}) {
  const [promptOptimizationId, setPromptOptimizationId] = useQueryState('optimization', parseAsInteger);
  const [project, setProject] = useState('');
  const [split, setSplit] = useState<Split>('test');
  const [labeler, setLabeler] = useState<number>();
  const [threshold, setThreshold] = useState(0.8);
  const [state, setState] = useState<Alignment>();
  const [measured, setMeasured] = useState<Alignment>();
  const [busy, setBusy] = useState(false);
  const labelerId = labeler ?? labelers[0]?.id;
  const request = useAgentRequest(api, promptOptimizationId, noRefresh, onError);
  const result = request?.items[0]?.result;
  const ready = state?.ready === true;

  useEffect(() => {
    let active = true;
    setState(undefined);
    setMeasured(undefined);
    api.json<Alignment>('/evals/alignment?measure=false', 'POST', {project: project || null})
      .then(next => {if (active) setState(next);})
      .catch(error => {if (active) onError(error.message);});
    return () => {active = false;};
  }, [api, project, onError]);

  async function runEvaluationAction(action: 'compare' | 'optimize-prompt') {
    setBusy(true);
    try {
      const scope = {project: project || null, labeler_id: labelerId};
      if (action === 'optimize-prompt') {
        const created = await api.json<{id: number}>('/reviewer-prompt-optimizations', 'POST', scope);
        void setPromptOptimizationId(created.id);
      } else {
        setMeasured(await api.json<Alignment>('/evals/alignment', 'POST', {...scope, split, threshold}));
      }
    } catch (error) {
      onError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const requirement = `Requires ${state?.minimum ?? 10} distinct files with human file decisions per split.`;
  return <section className="human-alignment">
    <h2>Human alignment</h2>
    <SelectTable>
      <SelectColumn label="Project" clearable value={project || null} noSelectionOverlayText="All projects" disabled={busy}
        options={projects.map(item => ({value: item.name, label: item.name}))}
        onChange={next => setProject(next ?? '')}/>
      <SelectColumn label="Evaluation split" value={split} disabled={busy}
        options={splits.map(value => ({value, label: value[0].toUpperCase() + value.slice(1)}))}
        onChange={next => {setSplit(next); setMeasured(undefined);}}/>
      {labelerId === undefined ? <SelectColumn<number> label="Hosted labeler" clearable value={null}
        options={[]} disabled onChange={() => {}} emptyText="No labelers"/> :
        <SelectColumn label="Hosted labeler" value={labelerId} disabled={busy}
          options={labelers.map(item => ({value: item.id, label: item.name, detail: item.model}))}
          onChange={next => {setLabeler(next); setMeasured(undefined);}}/>}
    </SelectTable>
    <div className="filters">
      <label title="Minimum pipeline range confidence">Finding threshold<input type="number" min={0} max={1} step="any" disabled={busy}
        value={Number.isNaN(threshold) ? '' : threshold} onChange={event => {setThreshold(event.target.valueAsNumber); setMeasured(undefined);}}/></label>
    </div>
    <p className="alignment-counts" title={requirement}>{splits.map(item => <span key={item}>{item} {state?.counts[item] ?? '—'}/{state?.minimum ?? 10}</span>)}</p>
    <div className="matrix-bar">
      <span title={!ready ? requirement : undefined}><button disabled={busy || !ready || !(threshold >= 0 && threshold <= 1)} onClick={() => void runEvaluationAction('compare')}>Compare with human labels</button></span>
      <span title={!ready ? requirement : !labelerId ? 'Set up a hosted labeler' : 'Revise the hosted reviewer prompt and score it on the test split'}>
        <button disabled={busy || !ready || !labelerId || Boolean(promptOptimizationId && !request?.done)} onClick={() => void runEvaluationAction('optimize-prompt')}>Optimize reviewer prompt</button>
      </span>
    </div>
    <table><thead><tr><th>System</th><th>Agreement</th><th>Coverage</th><th>False positives</th><th>False negatives</th></tr></thead>
      <tbody>{Object.entries(systems).map(([key, name]) => {
        const score = measured?.scores?.[key];
        return <tr key={key}><td>{name}</td><td>{score?.accuracy == null ? '—' : probability(score.accuracy)}</td>
          <td>{score ? `${score.compared} / ${score.total}` : '—'}</td>
          <td>{score?.false_positives ?? '—'}</td><td>{score?.false_negatives ?? '—'}</td></tr>;
      })}</tbody>
    </table>
    {measured?.hosted_vs_agent_review?.accuracy != null &&
      <p>Hosted and MCP / CLI agreement · {probability(measured.hosted_vs_agent_review.accuracy)} · {measured.hosted_vs_agent_review.compared} compared</p>}
    {promptOptimizationId && <p role="status">Prompt optimization #{promptOptimizationId} · {request?.done ? (result?.error ?? 'Complete') : 'Queued or running'}
      {' '}<button type="button" className="quiet" onClick={() => void setPromptOptimizationId(null)}>Hide request</button></p>}
    {result?.test_candidate !== undefined && <details open>
      <summary>Held-out score · {probability(result.test_baseline ?? null)} → {probability(result.test_candidate)} · {result.test_count} files</summary>
      {result.instructions !== result.baseline_instructions
        ? <label>Proposed reviewer instructions<textarea readOnly value={result.instructions ?? ''} rows={5}/></label>
        : <p>Validation kept the current instructions.</p>}
    </details>}
  </section>;
}
