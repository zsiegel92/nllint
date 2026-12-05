import {ruleVersionsSchema} from './api-schemas';
import {useEffect, useState} from 'react';
import type {Api, RuleVersion} from './api';
import {SelectColumn} from './select-table';

type RulePickerProps = {
  api: Api;
  scope?: string;
  disabled?: boolean;
} & (
  | {multiple: true; value: string[]; onChange: (value: string[]) => void; legacyPath?: string}
  | {multiple?: false; value: string | null; onChange: (value: string | null) => void}
);

export function RulePicker(props: RulePickerProps) {
  const {api, scope = '', disabled} = props;
  const [search, setSearch] = useState('');
  const [result, setResult] = useState<{scope: string; query: string; rules: RuleVersion[] | null}>();
  const params = new URLSearchParams(scope);
  if (search.trim()) params.set('search', search.trim());
  const selected = props.multiple ? props.value : props.value ? [props.value] : [];
  for (const id of selected) params.append('rule_version', id);
  const query = params.toString();

  useEffect(() => {
    let active = true;
    const timer = window.setTimeout(() => {
      api.json(`/rules?${query}`, ruleVersionsSchema).then(rules => {
        if (active) setResult({scope, query, rules});
      }).catch(() => {
        if (active) setResult({scope, query, rules: null});
      });
    }, search ? 150 : 0);
    return () => {active = false; window.clearTimeout(timer);};
  }, [api, query, scope, search]);

  const rules = result?.scope === scope ? result.rules : undefined;
  const options = (rules ?? []).map(rule => ({
    value: rule.id, label: rule.name, detail: `${rule.path} · ${rule.project} · ${rule.hash.slice(0, 8)}`,
  })).sort((a, b) => a.label.localeCompare(b.label) || a.detail.localeCompare(b.detail));
  const emptyText = result?.query !== query ? 'Loading rules…' : rules === null ? 'Could not load rules' : 'No matching rules';
  const toolbar = <input type="search" aria-label="Search rules" placeholder="Search rules"
    disabled={disabled} value={search} onChange={event => setSearch(event.target.value)} maxLength={200}/>;
  const common = {toolbar, emptyText, disabled};
  if (props.multiple) {
    const legacy = props.legacyPath ? {value: `path:${props.legacyPath}`, label: props.legacyPath} : null;
    return <SelectColumn {...common} clearable label="Rules" multiple noSelectionOverlayText="All rules"
      options={legacy ? [legacy, ...options] : options}
      value={legacy ? [legacy.value, ...selected] : selected}
      onChange={next => props.onChange(next.filter(value => value !== legacy?.value))}/>;
  }
  return <SelectColumn {...common} clearable label="Rule revision" options={options} value={props.value}
    noSelectionOverlayText="Choose a revision" onChange={props.onChange}/>;
}
