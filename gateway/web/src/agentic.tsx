import {useEffect, useState} from 'react';
import {FilePenLine} from 'lucide-react';
import {label, probability, rangeText, sourceName} from './api';
import type {AgentRequest, Api, Cell, Range} from './api';

export function agentRanges(cell: Cell): Range[] {
  return cell.agentic_labels.flatMap(agent => agent.ranges.map(bounds => {
    const reviewed = cell.ranges.find(range => range.start === bounds.start && range.end === bounds.end);
    return {...bounds, candidate: false, model_decision: null, confidence: null,
      annotation: reviewed?.annotation ?? null, labeler_identity: reviewed?.labeler_identity ?? null,
      agent: {id: agent.labeler_id, name: agent.labeler_identity.name ?? 'Agent labeler'}};
  }));
}

export function AgentResults({cell, open}: {cell: Cell; open?: (range: Range) => void}) {
  const ranges = agentRanges(cell);
  return cell.agentic_labels.map(agent => <section className="stage-card agent-result" key={agent.labeler_id}>
    <strong className="icon-label" title="Hosted reviewer. Explicit annotations take precedence.">
      <FilePenLine size={15} aria-hidden="true"/>{agent.labeler_identity.name ?? 'Agent labeler'}
    </strong>
    <small>{label(agent.violates)} · {agent.labeler_identity.model}{agent.labeler_identity.confidence != null && <span title="Agent-estimated confidence"> · {probability(agent.labeler_identity.confidence)}</span>}</small>
    {agent.labeler_identity.invoked_via && <small>Run via {sourceName(agent.labeler_identity.invoked_via)}</small>}
    <div>{ranges.filter(range => range.agent?.id === agent.labeler_id).map(range =>
      open ? <button key={`${range.start}-${range.end}`} className="range-link" type="button" onClick={() => open(range)}>{rangeText(range)}</button>
        : <small key={`${range.start}-${range.end}`}>{rangeText(range)}</small>
    )}</div>
  </section>);
}

export function useAgentRequest(api: Api, id: number | null, refresh: () => void, onError: (message: string) => void) {
  const [status, setStatus] = useState<AgentRequest>();
  useEffect(() => {
    if (id === null) return;
    let active = true;
    let timer: number;
    function poll() {
      api.json<AgentRequest>(`/agent-requests/${id}`).then(next => {
        if (!active) return;
        setStatus(next);
        if (next.done) refresh();
        else timer = window.setTimeout(poll, 1800);
      }).catch(error => {
        if (!active) return;
        onError(error.message);
      });
    }
    poll();
    return () => {active = false; window.clearTimeout(timer);};
  }, [api, id, refresh, onError]);
  return status?.id === id ? status : undefined;
}
