import {useEffect, useState} from 'react';
import type {FormEvent} from 'react';
import {probability} from './api';
import {parseAsInteger, useQueryState} from 'nuqs';
import {useAgentRequest} from './agentic';
import type {Api, Labeler, Project, TraceSelection} from './api';
import {Disclosure} from './disclosure';
import {Link} from 'react-router';
import {gatewayQuery, tracePath} from './navigation';
import {RulePicker} from './rule-picker';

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

export function SelectionActions({api, selection, labelers, onError, matchingOnPage, onSelectPage, onClear}: {
  api: Api; selection: TraceSelection[]; labelers: Labeler[]; onError: (message: string) => void;
  matchingOnPage: number; onSelectPage: () => void; onClear: () => void;
}) {
  const [name, setName] = useState('');
  const [reference, setReference] = useState('');
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(false);
  async function saveSet(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setStatus('');
    try {
      const examples = [...new Set(selection.map(item => item.run_id))].map(run_id =>
        ({run_id, ...(reference ? {labeler_id: Number(reference)} : {})}));
      const set = await api.json<EvalSet>('/eval-sets', 'POST', {name: name.trim(), examples});
      setName('');
      setStatus(`Saved ${set.examples} examples to ${set.name}`);
    } catch (error) {
      onError((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const title = selection.length ? `Build eval set (${selection.length} selected)` : 'Build eval set';
  return <Disclosure label={title}>
    <div className="selection-controls">
      <p>Select individual rule results in the table or add this page’s matches. Selections carry across pages until you reload.</p>
      <div className="selection-button-group" role="group" aria-label="Manage selected runs">
        <button type="button" disabled={!matchingOnPage || selection.length >= 250} onClick={onSelectPage}>Add page matches</button>
        <button type="button" disabled={!selection.length} onClick={onClear}>Clear selection</button>
      </div>
    </div>
    {selection.length === 250 && <p role="status">250 runs selected. Deselect some to add more.</p>}
    {selection.length > 0 && <section className="selection-section" aria-label="Save an evaluation set">
      <h3>Save an evaluation set</h3>
      <p>Keep a copy of the expected answers so you can score later revisions of this rule on the same files. Select runs from one rule revision. Each needs a file annotation or a result from the chosen labeler.</p>
      <form className="create-project" onSubmit={saveSet}>
        <label>Evaluation set name<input required maxLength={120} value={name} onChange={event => setName(event.target.value)}/></label>
        <label>Reference labels<select value={reference} onChange={event => setReference(event.target.value)}>
          <option value="">Current file annotations</option>
          {labelers.map(item => <option key={item.id} value={item.id}>{item.name} · {item.model}</option>)}
        </select></label>
        <button className="primary" disabled={busy || !name.trim() || !selection.length}>Save evaluation set</button>
      </form>
      {status && <p role="status">{status} · <Link to="/eval-sets">View evaluation sets</Link></p>}
    </section>}
  </Disclosure>;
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

export function EvalSets({api, onError}: {api: Api; onError: (message: string) => void}) {
  const [sets, setSets] = useState<EvalSet[]>([]);
  const [setId, setSetId] = useState('');
  const [versions, setVersions] = useState<string[]>([]);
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
    setScore(undefined);
    setBaselineScore(undefined);
    setBusy(true);
    try {
      const path = `/eval-sets/${setId}/score`;
      const version = versions.at(-1);
      const baseline = sets.find(item => String(item.id) === setId)?.baseline_rule_version;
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
    <h1>Evaluation sets</h1>
    <p>Compare rule revisions on the same source using saved expected answers. To create a set, open <strong>Build eval set</strong> in Traces.</p>
    {sets.length ? <table><thead><tr><th>Set</th><th>Examples</th><th>Download</th></tr></thead>
      <tbody>{sets.map(item => <tr key={item.id}>
        <td>{item.name}</td><td>{item.examples}</td><td><a href={`/api/eval-sets/${item.id}/export`}>Export JSONL</a></td>
      </tr>)}</tbody></table> : <p>No evaluation sets yet.</p>}
    {sets.length > 0 && <form className="create-project" onSubmit={evaluate}>
      <label>Evaluation set<select value={setId} required onChange={event => {
        setSetId(event.target.value); setScore(undefined);
        const baseline = sets.find(item => String(item.id) === event.target.value);
        setVersions(baseline ? [baseline.baseline_rule_version] : []);
      }}>
        <option value="">Choose a set</option>
        {sets.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label>
      <RulePicker api={api} scope="" selected={versions} onChange={next => {setVersions(next.slice(-1)); setScore(undefined);}}/>
      <label>Minimum range confidence<input type="number" min={0} max={1} step={0.01} required
        value={threshold} onChange={event => {setThreshold(event.target.value); setScore(undefined);}}/></label>
      <button className="primary" disabled={busy || !setId || !versions.length}>Score revision</button>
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

const splits = ['train', 'validation', 'test'] as const;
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
    <div className="filters">
      <label>Project<select disabled={busy} value={project} onChange={event => setProject(event.target.value)}>
        <option value="">All projects</option>
        {projects.map(item => <option key={item.id} value={item.name}>{item.name}</option>)}
      </select></label>
      <label>Split<select disabled={busy} value={split} onChange={event => {setSplit(event.target.value as Split); setMeasured(undefined);}}>
        {splits.map(item => <option key={item}>{item}</option>)}
      </select></label>
      <label>Hosted labeler<select disabled={busy || !labelers.length} value={labelerId ?? ''} onChange={event => {setLabeler(Number(event.target.value)); setMeasured(undefined);}}>
        {!labelers.length && <option value="">No labelers</option>}
        {labelers.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label>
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
