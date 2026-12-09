use std::{
    collections::{BTreeMap, BTreeSet},
    fmt,
    path::PathBuf,
    sync::Arc,
    time::Duration,
};

use anyhow::{Context, ensure};
use serde::{Deserialize, Serialize};
use tokio::{task::JoinSet, time::Instant};

use crate::{
    cache::Cache,
    config::Config,
    files,
    gateway::{
        Gateway, GatewayRuleAnswer, LINT_STATUS_BATCH_SIZE, LintResult, LintStatus, RuleAnswer,
        SyncState, VersionChanged, is_transient,
    },
    hash,
    precondition::{CommandPrecondition, Precondition, PreconditionFailure},
    rule::{self, Rule, Severity},
};

#[derive(Debug, Default, Deserialize, Serialize)]
pub struct RunReport {
    pub files_checked: usize,
    pub rules: usize,
    pub api_requests: usize,
    #[serde(flatten)]
    pub pairs: PairCounts,
    pub violations: Vec<Violation>,
    pub precondition_failure: Option<PreconditionFailure>,
}

#[derive(Clone, Copy, Debug, Default, Deserialize, Serialize)]
pub struct PairCounts {
    pub client_cached: usize,
    pub gateway_evaluated: usize,
    pub gateway_reused: usize,
}

impl PairCounts {
    fn total(self) -> usize {
        self.client_cached + self.gateway_evaluated + self.gateway_reused
    }
}

impl fmt::Display for PairCounts {
    fn fmt(&self, output: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            output,
            "{} pairs ({} client cached, {} gateway evaluated, {} gateway reused)",
            self.total(),
            self.client_cached,
            self.gateway_evaluated,
            self.gateway_reused
        )
    }
}

impl RunReport {
    pub fn count(&self, severity: Severity) -> usize {
        self.violations
            .iter()
            .filter(|violation| violation.severity == severity)
            .count()
    }

    pub fn has_errors(&self) -> bool {
        self.violations
            .iter()
            .any(|violation| violation.severity == Severity::Error)
    }
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct Violation {
    pub path: PathBuf,
    pub rule_id: String,
    pub pair_id: i64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub run_id: Option<u64>,
    pub rule_path: PathBuf,
    pub message: String,
    pub confidence: f64,
    pub severity: Severity,
    pub regions: Vec<DiagnosticRegion>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
pub struct LineRegion {
    pub start: usize,
    pub end: usize,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct DiagnosticRegion {
    pub start_line: usize,
    pub end_line: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub annotation_range: Option<LineRegion>,
}

impl DiagnosticRegion {
    pub fn new(visible: LineRegion, original: LineRegion) -> Self {
        Self {
            start_line: visible.start,
            end_line: visible.end,
            annotation_range: (visible != original).then_some(original),
        }
    }

    pub fn annotation_target(&self) -> LineRegion {
        self.annotation_range.clone().unwrap_or(LineRegion {
            start: self.start_line,
            end: self.end_line,
        })
    }
}

pub struct Engine {
    root: PathBuf,
    config: Config,
    provider: Arc<Gateway>,
    precondition: Option<Arc<dyn Precondition>>,
}

impl Engine {
    pub fn new(root: PathBuf, config: Config, provider: Arc<Gateway>) -> Self {
        let precondition = config
            .precondition
            .clone()
            .map(|value| Arc::new(CommandPrecondition::new(value)) as Arc<dyn Precondition>);
        Self {
            root,
            config,
            provider,
            precondition,
        }
    }

    pub fn selected_files(&self) -> anyhow::Result<Vec<PathBuf>> {
        files::discover(&self.root, &self.config)
    }

    pub async fn run(&self) -> anyhow::Result<RunReport> {
        let files = self.selected_files()?;
        self.run_files(files).await
    }

    pub async fn run_files(&self, files: Vec<PathBuf>) -> anyhow::Result<RunReport> {
        self.run_files_with_progress(files, |_| Ok(())).await
    }

    pub async fn run_with_progress(
        &self,
        on_file: impl FnMut(&FileProgress) -> anyhow::Result<()>,
    ) -> anyhow::Result<RunReport> {
        let files = self.selected_files()?;
        self.run_files_with_progress(files, on_file).await
    }

    pub async fn run_files_with_progress(
        &self,
        files: Vec<PathBuf>,
        on_file: impl FnMut(&FileProgress) -> anyhow::Result<()>,
    ) -> anyhow::Result<RunReport> {
        self.run_files_with_sync(files, 0, false, on_file, None)
            .await
    }

    pub(crate) async fn run_files_with_sync(
        &self,
        files: Vec<PathBuf>,
        interval: u64,
        require_sync: bool,
        mut on_file: impl FnMut(&FileProgress) -> anyhow::Result<()>,
        mut on_queue: Option<&mut dyn FnMut(QueueProgress) -> anyhow::Result<()>>,
    ) -> anyhow::Result<RunReport> {
        let rules = Arc::new(rule::load(&self.root.join(&self.config.rules_dir)).await?);
        validate_rule_sets(&self.config, &rules)?;
        let matcher = files::FileMatcher::new(&self.config)?;
        let jobs = files
            .into_iter()
            .map(|path| {
                let selected = matcher.rules_for(&path);
                let rules = rules
                    .iter()
                    .enumerate()
                    .filter_map(|(index, rule)| {
                        selected.get(rule.id.as_str()).map(|setting| SelectedRule {
                            index,
                            setting: *setting,
                        })
                    })
                    .collect();
                FileJob { path, rules }
            })
            .collect::<Vec<_>>();
        let precondition_files = jobs.iter().map(|job| job.path.clone()).collect::<Vec<_>>();
        if let Some(precondition) = &self.precondition
            && let Some(failure) = precondition.check(&self.root, &precondition_files).await?
        {
            return Ok(RunReport {
                rules: rules.len(),
                precondition_failure: Some(failure),
                ..RunReport::default()
            });
        }

        let prompt =
            match tokio::fs::read_to_string(self.root.join(&self.config.system_prompt)).await {
                Ok(prompt) => prompt,
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => String::new(),
                Err(error) => return Err(error.into()),
            };
        let prompt_hash = hash::bytes(&prompt);
        let cache = Cache::open(&self.config.cache_path(&self.root)).await?;
        let sync = self.provider.sync(&cache, interval, require_sync).await?;
        let context = Arc::new(FileContext {
            root: self.root.clone(),
            sync,
            rules_dir: self.root.join(&self.config.rules_dir),
            prompt,
            prompt_hash,
            rules,
            cache,
            provider: Arc::clone(&self.provider),
        });
        let mut reports = match self
            .dispatch(Arc::clone(&context), &jobs, &mut on_file, &mut on_queue)
            .await
        {
            Err(error) if error.is::<VersionChanged>() => {
                let mut updated = (*context).clone();
                updated.sync = self.provider.sync(&updated.cache, 0, require_sync).await?;
                self.dispatch(Arc::new(updated), &jobs, &mut on_file, &mut on_queue)
                    .await?
            }
            result => result?,
        };

        reports.sort_by(|a, b| a.path.cmp(&b.path));
        Ok(RunReport {
            files_checked: reports.len(),
            rules: context.rules.len(),
            api_requests: reports.iter().map(|x| x.api_requests).sum(),
            pairs: reports
                .iter()
                .fold(PairCounts::default(), |mut total, file| {
                    total.client_cached += file.pairs.client_cached;
                    total.gateway_evaluated += file.pairs.gateway_evaluated;
                    total.gateway_reused += file.pairs.gateway_reused;
                    total
                }),
            violations: reports.into_iter().flat_map(|x| x.violations).collect(),
            precondition_failure: None,
        })
    }

    async fn dispatch(
        &self,
        context: Arc<FileContext>,
        jobs: &[FileJob],
        on_file: &mut impl FnMut(&FileProgress) -> anyhow::Result<()>,
        on_queue: &mut Option<&mut dyn FnMut(QueueProgress) -> anyhow::Result<()>>,
    ) -> anyhow::Result<Vec<FileProgress>> {
        let mut files = jobs.iter().cloned();
        let mut submissions = JoinSet::new();
        let mut polls = JoinSet::new();
        let mut pending = BTreeMap::new();
        let mut reports = Vec::new();
        let initial_delay = Duration::from_millis(500);
        let mut poll_delay = initial_delay;
        let mut next_poll = Instant::now();
        let mut polling = 0;
        let mut next_update = Instant::now();
        let total_checks: usize = jobs.iter().map(|job| job.rules.len()).sum();

        while submissions.len() < self.config.concurrency.get() {
            let Some(job) = files.next() else { break };
            spawn_file(&mut submissions, Arc::clone(&context), job);
        }

        while !submissions.is_empty() || !pending.is_empty() {
            if let Some(update) = on_queue
                && Instant::now() >= next_update
            {
                let completed_checks: usize = reports
                    .iter()
                    .map(|file: &FileProgress| file.pairs.total())
                    .sum();
                update(QueueProgress {
                    total: jobs.len(),
                    completed: reports.len(),
                    remaining_checks: total_checks - completed_checks,
                    waiting: files.len(),
                    submitting: submissions.len(),
                    gateway_pending: pending.len(),
                    polling,
                })?;
                next_update = Instant::now() + Duration::from_millis(250);
            }
            tokio::select! {
                _ = tokio::time::sleep_until(next_update), if on_queue.is_some() => {}
                result = submissions.join_next(), if !submissions.is_empty() => {
                    let (file, result) = result.expect("submission task")??;
                    if let Some(job) = files.next() {
                        spawn_file(&mut submissions, Arc::clone(&context), job);
                    }
                    match result {
                        Some(LintResult { id, status: LintStatus::Pending, .. }) => {
                            if pending.is_empty() {
                                poll_delay = initial_delay;
                                next_poll = Instant::now() + poll_delay;
                            }
                            ensure!(pending.insert(id, file).is_none(), "duplicate lint job ID");
                            continue;
                        }
                        Some(LintResult { status: LintStatus::Failed, id, .. }) => {
                            anyhow::bail!("gateway job {id} failed; open its trace for details");
                        }
                        Some(LintResult { status: LintStatus::Ready { results }, .. }) => {
                            reports.push(file.finish(&context, results, on_file).await?);
                        }
                        None => reports.push(file.finish(&context, Vec::new(), on_file).await?),
                    }
                }
                _ = tokio::time::sleep_until(next_poll), if !pending.is_empty() && polls.is_empty() => {
                    let ids = pending.keys().cloned().collect::<Vec<_>>();
                    polling = ids.len();
                    let context = Arc::clone(&context);
                    polls.spawn(async move {
                        let mut completed = Vec::new();
                        let mut failed_jobs = 0;
                        let mut poll_error = None;
                        for batch in ids.chunks(LINT_STATUS_BATCH_SIZE) {
                            match context.provider.lint_results(batch, &context.sync.version).await {
                                Ok(results) => completed.extend(results.into_iter().filter(
                                    |result| !matches!(result.status, LintStatus::Pending),
                                )),
                                Err(error) if is_transient(&error) => {
                                    failed_jobs += batch.len();
                                    poll_error.get_or_insert(error);
                                }
                                Err(error) => return Err(error).context("lint result poll failed"),
                            }
                        }
                        Ok((completed, failed_jobs, poll_error))
                    });
                }
                result = polls.join_next(), if !polls.is_empty() => {
                    polling = 0;
                    let (completed, failed_jobs, poll_error) = result.expect("bulk poll task")??;
                    let progressed = !completed.is_empty();
                    for result in completed {
                        match result.status {
                            LintStatus::Pending => {}
                            LintStatus::Failed => anyhow::bail!(
                                "gateway job {} failed; open its trace for details", result.id
                            ),
                            LintStatus::Ready { results } => {
                                let file = pending.remove(&result.id).context("unknown lint job ID")?;
                                reports.push(file.finish(&context, results, on_file).await?);
                            }
                        }
                    }
                    poll_delay = if progressed {
                        initial_delay
                    } else {
                        (poll_delay * 2).min(Duration::from_secs(5))
                    };
                    next_poll = Instant::now() + poll_delay;
                    if let Some(error) = poll_error {
                        eprintln!(
                            "nllint: could not poll {failed_jobs} lint results ({error:#}); retrying in {:.1}s",
                            poll_delay.as_secs_f64(),
                        );
                    }
                }
            }
        }
        Ok(reports)
    }
}

fn validate_rule_sets(config: &Config, rules: &[Rule]) -> anyhow::Result<()> {
    let known = rules
        .iter()
        .map(|rule| rule.id.as_str())
        .collect::<BTreeSet<_>>();
    for (set_index, rule_set) in config.rule_sets.iter().enumerate() {
        for rule_id in rule_set
            .error
            .iter()
            .chain(rule_set.warn.iter())
            .filter_map(|(id, threshold)| (*threshold >= 0.0).then_some(id))
        {
            ensure!(
                known.contains(rule_id.as_str()),
                "rule_sets[{set_index}] references unknown rule {rule_id:?}"
            );
        }
    }
    Ok(())
}

fn spawn_file(
    tasks: &mut JoinSet<anyhow::Result<(PreparedFile, Option<LintResult>)>>,
    context: Arc<FileContext>,
    job: FileJob,
) {
    tasks.spawn(async move { submit_file(context, job).await });
}

#[derive(Clone)]
struct FileJob {
    path: PathBuf,
    rules: Vec<SelectedRule>,
}

#[derive(Clone)]
struct SelectedRule {
    index: usize,
    setting: files::RuleSetting,
}

#[derive(Clone)]
struct FileContext {
    root: PathBuf,
    sync: SyncState,
    rules_dir: PathBuf,
    prompt: String,
    prompt_hash: String,
    rules: Arc<Vec<Rule>>,
    cache: Cache,
    provider: Arc<Gateway>,
}

#[derive(Clone, Copy, PartialEq, Eq, Serialize)]
pub(crate) struct QueueProgress {
    pub total: usize,
    pub completed: usize,
    pub remaining_checks: usize,
    pub waiting: usize,
    pub submitting: usize,
    pub gateway_pending: usize,
    pub polling: usize,
}

pub struct FileProgress {
    pub path: PathBuf,
    pub api_requests: usize,
    pub pairs: PairCounts,
    pub violations: Vec<Violation>,
}

struct PreparedFile {
    path: PathBuf,
    selections: Vec<SelectedRule>,
    keys: Vec<String>,
    answers: Vec<Option<RuleAnswer>>,
    missing: Vec<usize>,
    new_rule_ids: BTreeSet<String>,
    lines: usize,
    ignored_lines: BTreeSet<usize>,
}

async fn submit_file(
    context: Arc<FileContext>,
    job: FileJob,
) -> anyhow::Result<(PreparedFile, Option<LintResult>)> {
    let FileJob {
        path,
        rules: selections,
    } = job;
    let display_path = path.to_string_lossy().replace('\\', "/");
    let source = tokio::fs::read_to_string(context.root.join(&path))
        .await
        .with_context(|| format!("failed to read {}", path.display()))?;
    let file_hash = hash::bytes(&source);
    let rules = selections
        .iter()
        .map(|selection| {
            let rule = &context.rules[selection.index];
            let relative = rule
                .source_path
                .strip_prefix(&context.root)
                .or_else(|_| rule.source_path.strip_prefix(&context.rules_dir))
                .unwrap_or(&rule.source_path);
            (rule, relative.to_string_lossy().replace('\\', "/"))
        })
        .collect::<Vec<_>>();
    let keys = rules
        .iter()
        .map(|(rule, rule_path)| {
            let identity = [
                display_path.clone(),
                rule_path.clone(),
                file_hash.clone(),
                rule.hash.clone(),
                context.prompt_hash.clone(),
            ];
            hash::key(
                "file-rule-v3",
                &(
                    &context.provider.namespace,
                    &context.sync.version,
                    context.sync.revision(&identity),
                    &identity,
                ),
            )
        })
        .collect::<anyhow::Result<Vec<_>>>()?;
    let answers: Vec<Option<RuleAnswer>> = context.cache.get_many(keys.clone()).await?;
    let missing = answers
        .iter()
        .enumerate()
        .filter_map(|(index, answer)| answer.is_none().then_some(index))
        .collect::<Vec<_>>();
    let (result, new_rule_ids) = if missing.is_empty() {
        (None, BTreeSet::new())
    } else {
        let requested = missing
            .iter()
            .map(|&index| rules[index].clone())
            .collect::<Vec<_>>();
        let submission = context
            .provider
            .submit_lint(
                &context.prompt,
                &display_path,
                &source,
                &requested,
                &context.sync.version,
            )
            .await
            .with_context(|| format!("lint submission failed for {display_path}"))?;
        (Some(submission.result), submission.new_rule_ids)
    };
    let ignored_lines = source
        .lines()
        .enumerate()
        .filter_map(|(index, line)| line.contains("nllint-ignore").then_some(index + 1))
        .collect();
    Ok((
        PreparedFile {
            path,
            selections,
            keys,
            answers,
            missing,
            new_rule_ids,
            lines: source.lines().count(),
            ignored_lines,
        },
        result,
    ))
}

impl PreparedFile {
    async fn finish(
        self,
        context: &FileContext,
        fresh: Vec<GatewayRuleAnswer>,
        on_file: &mut impl FnMut(&FileProgress) -> anyhow::Result<()>,
    ) -> anyhow::Result<FileProgress> {
        let Self {
            path,
            selections,
            keys,
            mut answers,
            missing,
            new_rule_ids,
            lines,
            ignored_lines,
        } = self;
        let mut fresh = fresh
            .into_iter()
            .map(|result| (result.answer.rule_id.clone(), result))
            .collect::<BTreeMap<_, _>>();
        ensure!(
            fresh.len() == missing.len(),
            "gateway returned the wrong rule answers"
        );
        let mut entries = Vec::new();
        let mut gateway_evaluated = 0;
        for index in &missing {
            let GatewayRuleAnswer { answer, evaluated } = fresh
                .remove(&context.rules[selections[*index].index].id)
                .context("gateway omitted a rule")?;
            // Poll results describe the run. Credit new work only to the submission that created it.
            gateway_evaluated += usize::from(evaluated && new_rule_ids.contains(&answer.rule_id));
            for finding in &answer.ranges {
                ensure!(
                    finding.region.start > 0
                        && finding.region.end >= finding.region.start
                        && finding.region.end <= lines
                        && (0.0..=1.0).contains(&finding.confidence),
                    "gateway returned an invalid range or confidence"
                );
            }
            entries.push((keys[*index].clone(), answer.clone()));
            answers[*index] = Some(answer);
        }
        if !entries.is_empty() {
            context.cache.put_many(entries).await?;
        }
        let mut violations = Vec::new();
        for (answer, selection) in answers.into_iter().zip(selections) {
            let rule = &context.rules[selection.index];
            let answer = answer.context("missing result")?;
            let ranges = answer.ranges;
            let selected = ranges
                .into_iter()
                .filter(|finding| finding.confidence >= selection.setting.threshold)
                .collect::<Vec<_>>();
            if !selected.is_empty() {
                violations.push(Violation {
                    path: path.clone(),
                    rule_id: rule.id.clone(),
                    pair_id: answer.pair_id,
                    run_id: answer.run_id,
                    rule_path: rule
                        .source_path
                        .strip_prefix(&context.root)
                        .unwrap_or(&rule.source_path)
                        .to_owned(),
                    message: format!(
                        "{}\nApply a fix only when it improves the code.",
                        rule.message
                    ),
                    confidence: selected
                        .iter()
                        .map(|finding| finding.confidence)
                        .fold(0.0, f64::max),
                    severity: selection.setting.severity,
                    regions: selected
                        .into_iter()
                        .flat_map(|finding| visible_regions(finding.region, &ignored_lines))
                        .collect(),
                });
            }
        }
        violations.retain(|violation| !violation.regions.is_empty());
        let report = FileProgress {
            path,
            api_requests: usize::from(!missing.is_empty()),
            pairs: PairCounts {
                client_cached: keys.len() - missing.len(),
                gateway_evaluated,
                gateway_reused: missing.len() - gateway_evaluated,
            },
            violations,
        };
        on_file(&report)?;
        Ok(report)
    }
}

fn visible_regions(original: LineRegion, ignored_lines: &BTreeSet<usize>) -> Vec<DiagnosticRegion> {
    if ignored_lines
        .range(original.start..=original.end)
        .next()
        .is_none()
    {
        return vec![DiagnosticRegion::new(original.clone(), original)];
    }
    let visible_lines = (original.start..=original.end)
        .filter(|line| !ignored_lines.contains(line))
        .collect::<Vec<_>>();
    regions(&visible_lines)
        .into_iter()
        .map(|visible| DiagnosticRegion::new(visible, original.clone()))
        .collect()
}

fn regions(lines: &[usize]) -> Vec<LineRegion> {
    let mut result = Vec::new();
    for &line in lines {
        match result.last_mut() {
            Some(LineRegion { end, .. }) if *end + 1 == line => *end = line,
            _ => result.push(LineRegion {
                start: line,
                end: line,
            }),
        }
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn diagnostic_regions_preserve_annotation_bounds_after_inline_ignores() {
        let original = LineRegion { start: 4, end: 8 };
        let visible = visible_regions(original.clone(), &BTreeSet::from([6]));
        assert_eq!(
            serde_json::to_value(&visible).unwrap(),
            serde_json::json!([
                {"start_line": 4, "end_line": 5, "annotation_range": {"start": 4, "end": 8}},
                {"start_line": 7, "end_line": 8, "annotation_range": {"start": 4, "end": 8}},
            ])
        );
        assert!(
            visible
                .iter()
                .all(|region| region.annotation_target() == original)
        );
        assert!(visible_regions(original, &BTreeSet::from([4, 5, 6, 7, 8])).is_empty());
    }
}
