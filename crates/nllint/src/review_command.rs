use std::{io::Read, path::PathBuf};

use anyhow::{Context, ensure};
use clap::Subcommand;
use nllint::{Config, config, gateway::Gateway, report::IssueRef};
use serde::Deserialize;
use serde_json::{Value, json};

#[derive(clap::Args)]
pub struct JsonBody {
    #[arg(long)]
    body: Option<String>,
}

#[derive(Clone, Copy, clap::ValueEnum)]
pub enum Verdict {
    Confirm,
    Reject,
    Clear,
}

impl Verdict {
    fn decision(self) -> Option<bool> {
        match self {
            Self::Confirm => Some(true),
            Self::Reject => Some(false),
            Self::Clear => None,
        }
    }
}

#[derive(Subcommand)]
pub enum ReviewCommand {
    /// Inspect the saved source and rule for an issue printed by nllint.
    Issue {
        #[arg(value_name = "PAIR:LINE[-END]")]
        target: IssueRef,
        /// Inspect the exact pipeline run from JSON output.
        #[arg(long)]
        run: Option<u64>,
        #[arg(long)]
        json: bool,
    },
    /// Confirm, reject, or clear a saved diagnostic range.
    Annotate {
        #[arg(value_name = "PAIR:LINE[-END]")]
        target: IssueRef,
        #[arg(value_enum)]
        verdict: Verdict,
        /// Explain the evidence for this decision.
        #[arg(long)]
        reason: Option<String>,
        /// Fail if the range already has an annotation.
        #[arg(long)]
        require_unannotated: bool,
        #[arg(long)]
        json: bool,
    },
    /// Record a human review of a saved editor diagnostic.
    #[command(hide = true)]
    EditorAnnotate {
        target: IssueRef,
        #[arg(value_enum)]
        verdict: Verdict,
        #[arg(long)]
        source: PathBuf,
    },
    /// Sample uncertain runs for hosted review. Defaults to the current project.
    Sample {
        #[arg(long)]
        project: Option<String>,
        #[arg(long)]
        limit: Option<u8>,
        #[arg(long)]
        path: Option<String>,
        #[arg(long)]
        rule: Option<String>,
        #[arg(long)]
        labeler_id: Option<u64>,
        #[arg(long)]
        key_id: Option<u64>,
        /// Sample runs strictly below this file confidence.
        #[arg(long)]
        below_confidence: Option<f64>,
        /// Reuse this UUID when retrying the same request.
        #[arg(long)]
        idempotency_key: Option<String>,
        #[arg(long)]
        json: bool,
    },
    /// Check a sampling batch and open its human review queue.
    Batch {
        request_id: u64,
        /// Wait up to 20 seconds for completion.
        #[arg(long, default_value_t = 0, value_parser = clap::value_parser!(u8).range(0..=20))]
        wait_seconds: u8,
        #[arg(long)]
        json: bool,
    },
    /// List disputed ranges from a batch or an AcceleratedSearch JSON query.
    Candidates {
        #[arg(required_unless_present = "query", conflicts_with = "query")]
        request_id: Option<u64>,
        #[arg(long)]
        query: Option<String>,
        #[arg(long)]
        json: bool,
    },
    /// Search traces using a TraceSearch JSON query.
    Search {
        #[arg(long, default_value = "{}")]
        query: String,
    },
    /// Read a rule run and its annotations.
    Run { run_id: u64 },
    /// Read the context lookups from a hosted review as JSON.
    Trajectory { trajectory_id: String },
    /// Read the stored source for a trace.
    Source { trace_id: String },
    /// List the history of a file–rule pair.
    History { pair_id: u64 },
    /// Set or clear a file annotation. Read JSON from stdin when --body is omitted.
    AnnotateFile {
        pair_id: u64,
        #[arg(long)]
        body: Option<String>,
    },
    /// Set or clear an inclusive range. Read JSON from stdin when --body is omitted.
    AnnotateRange {
        pair_id: u64,
        #[arg(long)]
        body: Option<String>,
    },
    /// List hosted agent labelers.
    Labelers,
    /// Create or update a hosted labeler by name.
    ConfigureLabeler(JsonBody),
    /// Read the hosted agent trigger plan and its revision.
    AgentTriggers,
    /// Search for rule paths to include or exclude in a hosted agent trigger.
    TriggerRules { search: Option<String> },
    /// Save a hosted agent trigger plan from --body or standard input.
    ConfigureAgentTriggers(JsonBody),
    /// Queue hosted annotations by run IDs or a sampling query.
    RequestAgent(JsonBody),
    /// Poll a hosted agent request.
    AgentRequest {
        request_id: u64,
        #[arg(long)]
        disagreements_only: bool,
    },
    /// Cancel queued items from a hosted request.
    CancelAgent { request_id: u64 },
    /// List saved evaluation sets.
    EvalSets,
    /// List frozen evaluation examples.
    EvalExamples {
        set_id: u64,
        #[arg(long, default_value_t = 0)]
        offset: u32,
        #[arg(long, default_value_t = 20)]
        limit: u8,
    },
    /// Save a named set of evaluation examples.
    SaveEval(JsonBody),
    /// Score a saved evaluation set.
    ScoreEval {
        set_id: u64,
        #[arg(long)]
        body: Option<String>,
    },
    /// Compare predictions against human file annotations.
    Alignment(JsonBody),
    /// Queue prompt optimization for a hosted reviewer.
    OptimizeReviewerPrompt(JsonBody),
}

pub async fn run(action: ReviewCommand, config_path: Option<PathBuf>) -> anyhow::Result<i32> {
    use reqwest::Method;
    let (root, config) = match config_path {
        Some(path) => config::load_project(&path).await?,
        None => (std::env::current_dir()?, Config::default()),
    };
    let gateway = Gateway::from_config(&config, &root).await?;
    let post_json = |path: &str, body: JsonBody| -> anyhow::Result<_> {
        Ok((Method::POST, path.to_owned(), Some(read_body(body.body)?)))
    };
    let (method, path, body) = match action {
        ReviewCommand::Issue { target, run, json } => {
            let mut path = format!("pairs/{}/issue", target.pair_id);
            if let Some(run) = run {
                path.push_str(&format!("?run_id={run}"));
            }
            let result = gateway
                .review(
                    Method::POST,
                    &path,
                    Some(serde_json::to_value(&target.span)?),
                )
                .await?;
            if json {
                println!("{result}");
            } else {
                print_issue(serde_json::from_value(result)?)?;
            }
            return Ok(0);
        }
        ReviewCommand::Annotate {
            target,
            verdict,
            reason,
            require_unannotated,
            json,
        } => {
            let result = gateway.review(
                Method::PUT,
                &format!("pairs/{}/range", target.pair_id),
                Some(json!({
                    "start": target.span.start,
                    "end": target.span.end,
                    "decision": verdict.decision(),
                    "require_unannotated": require_unannotated,
                    "labeler_identity": reason.map(|reason| json!({"type": "BOT", "reason": reason})),
                })),
            ).await?;
            if json {
                println!("{result}");
            } else {
                let action = match verdict {
                    Verdict::Confirm => "Confirmed violation",
                    Verdict::Reject => "Marked as no violation",
                    Verdict::Clear => "Cleared annotation",
                };
                println!("{action} for issue {target}");
            }
            return Ok(0);
        }
        ReviewCommand::EditorAnnotate {
            target,
            verdict,
            source,
        } => {
            let decision = verdict
                .decision()
                .context("editor annotations require a verdict")?;
            let source = tokio::fs::read_to_string(&source)
                .await
                .with_context(|| format!("cannot read {}", source.display()))?;
            gateway
                .review(
                    Method::PUT,
                    &format!("editor/pairs/{}/range", target.pair_id),
                    Some(json!({
                        "source": source,
                        "start": target.span.start,
                        "end": target.span.end,
                        "decision": decision,
                    })),
                )
                .await?;
            return Ok(0);
        }
        ReviewCommand::Sample {
            project,
            limit,
            path,
            rule,
            labeler_id,
            key_id,
            below_confidence,
            idempotency_key,
            json,
        } => {
            let mut body = json!({
                "project": project.as_deref().unwrap_or(&gateway.project),
                "path": path,
                "rule": rule,
                "labeler_id": labeler_id,
                "key_id": key_id,
                "idempotency_key": idempotency_key,
            });
            if let Some(limit) = limit {
                body["limit"] = limit.into();
            }
            if let Some(confidence) = below_confidence {
                ensure!(
                    (0.0..=1.0).contains(&confidence),
                    "confidence must be between 0 and 1"
                );
                body["below_confidence"] = confidence.into();
            }
            let result = gateway
                .review(Method::POST, "annotation-batches", Some(body))
                .await?;
            print_batch(result, json)?;
            return Ok(0);
        }
        ReviewCommand::Batch {
            request_id,
            wait_seconds,
            json,
        } => {
            let path = format!("annotation-batches/{request_id}?wait_seconds={wait_seconds}");
            let result = gateway.review(Method::GET, &path, None).await?;
            print_batch(result, json)?;
            return Ok(0);
        }
        ReviewCommand::Candidates {
            request_id,
            query,
            json,
        } => {
            let body = match query {
                Some(query) => serde_json::from_str(&query).context("invalid review query")?,
                None => json!({ "request_id": request_id }),
            };
            let result = gateway
                .review(Method::POST, "accelerated-annotation/search", Some(body))
                .await?;
            if json {
                println!("{result}");
            } else {
                print_candidates(serde_json::from_value(result)?)?;
            }
            return Ok(0);
        }
        ReviewCommand::Search { query } => (Method::POST, "traces/search".into(), Some(query)),
        ReviewCommand::Run { run_id } => (Method::GET, format!("runs/{run_id}"), None),
        ReviewCommand::Trajectory { trajectory_id } => {
            ensure!(
                trajectory_id.len() == 32
                    && trajectory_id.bytes().all(|byte| byte.is_ascii_hexdigit()),
                "invalid trajectory ID"
            );
            (
                Method::GET,
                format!("agent-trajectories/{trajectory_id}"),
                None,
            )
        }
        ReviewCommand::Source { trace_id } => {
            ensure!(
                trace_id.len() == 32 && trace_id.bytes().all(|byte| byte.is_ascii_hexdigit()),
                "invalid trace ID"
            );
            (Method::GET, format!("traces/{trace_id}/source"), None)
        }
        ReviewCommand::History { pair_id } => {
            (Method::GET, format!("pairs/{pair_id}/history"), None)
        }
        ReviewCommand::AnnotateFile { pair_id, body } => (
            Method::PUT,
            format!("pairs/{pair_id}/file"),
            Some(read_body(body)?),
        ),
        ReviewCommand::AnnotateRange { pair_id, body } => (
            Method::PUT,
            format!("pairs/{pair_id}/range"),
            Some(read_body(body)?),
        ),
        ReviewCommand::Labelers => (Method::GET, "agentic-labelers".into(), None),
        ReviewCommand::ConfigureLabeler(body) => post_json("agentic-labelers", body)?,
        ReviewCommand::AgentTriggers => (Method::GET, "agent-triggers".into(), None),
        ReviewCommand::TriggerRules { search } => {
            let query = url::form_urlencoded::Serializer::new(String::new())
                .append_pair("search", search.as_deref().unwrap_or_default())
                .finish();
            (Method::GET, format!("agent-triggers/rules?{query}"), None)
        }
        ReviewCommand::ConfigureAgentTriggers(body) => (
            Method::PUT,
            "agent-triggers".into(),
            Some(read_body(body.body)?),
        ),
        ReviewCommand::RequestAgent(body) => post_json("agent-requests", body)?,
        ReviewCommand::AgentRequest {
            request_id,
            disagreements_only,
        } => (
            Method::GET,
            format!("agent-requests/{request_id}?disagreements_only={disagreements_only}"),
            None,
        ),
        ReviewCommand::CancelAgent { request_id } => (
            Method::POST,
            format!("agent-requests/{request_id}/cancel"),
            None,
        ),
        ReviewCommand::EvalSets => (Method::GET, "eval-sets".into(), None),
        ReviewCommand::EvalExamples {
            set_id,
            offset,
            limit,
        } => (
            Method::GET,
            format!("eval-sets/{set_id}/examples?offset={offset}&limit={limit}"),
            None,
        ),
        ReviewCommand::SaveEval(body) => post_json("eval-sets", body)?,
        ReviewCommand::ScoreEval { set_id, body } => (
            Method::POST,
            format!("eval-sets/{set_id}/score"),
            Some(read_body(body)?),
        ),
        ReviewCommand::Alignment(body) => post_json("evals/alignment", body)?,
        ReviewCommand::OptimizeReviewerPrompt(body) => {
            post_json("reviewer-prompt-optimizations", body)?
        }
    };
    let body = body
        .as_deref()
        .map(serde_json::from_str)
        .transpose()
        .context("invalid review JSON")?;
    println!("{}", gateway.review(method, &path, body).await?);
    Ok(0)
}

fn read_body(body: Option<String>) -> anyhow::Result<String> {
    if let Some(body) = body {
        return Ok(body);
    }
    let mut body = String::new();
    std::io::stdin().read_to_string(&mut body)?;
    Ok(body)
}

#[derive(Deserialize)]
struct Issue {
    run_id: u64,
    pair_id: u64,
    file_path: String,
    rule_path: String,
    rule: String,
    file_decision: Option<bool>,
    file_label: Option<bool>,
    annotation_range: nllint::engine::LineRegion,
    source_excerpt: Excerpt,
    ranges: Vec<IssueRange>,
}

#[derive(Deserialize)]
struct Excerpt {
    start: usize,
    end: usize,
    line_count: usize,
    lines: Vec<String>,
}

#[derive(Deserialize)]
struct IssueRange {
    start: usize,
    end: usize,
    model_decision: Option<bool>,
    confidence: Option<f64>,
    annotation: Option<bool>,
}

fn print_issue(issue: Issue) -> anyhow::Result<()> {
    use std::io::{self, Write};
    let mut out = io::stdout().lock();
    let target = IssueRef {
        pair_id: issue.pair_id,
        span: issue.annotation_range,
    };
    writeln!(
        out,
        "{} · issue {target} · run {}",
        issue.file_path, issue.run_id
    )?;
    for (line, source) in (issue.source_excerpt.start..).zip(issue.source_excerpt.lines) {
        let marker = if (target.span.start..=target.span.end).contains(&line) {
            ">"
        } else {
            " "
        };
        writeln!(out, "{marker} {line:>5} | {source}")?;
    }
    if issue.source_excerpt.end < target.span.end {
        writeln!(
            out,
            "Range continues to line {} of {}. Use nllint review run {} for full source.",
            target.span.end, issue.source_excerpt.line_count, issue.run_id
        )?;
    }
    writeln!(out, "\n{}\n{}", issue.rule_path, issue.rule.trim_end())?;
    writeln!(
        out,
        "\nFile decision {} · annotation {}",
        decision_text(issue.file_decision),
        decision_text(issue.file_label)
    )?;
    for range in issue.ranges {
        let confidence = range
            .confidence
            .map(|value| format!(" ({value:.2})"))
            .unwrap_or_default();
        writeln!(
            out,
            "Lines {}–{} · pipeline {}{confidence} · annotation {}",
            range.start,
            range.end,
            decision_text(range.model_decision),
            decision_text(range.annotation)
        )?;
    }
    Ok(())
}

fn decision_text(decision: Option<bool>) -> &'static str {
    match decision {
        Some(true) => "violation",
        Some(false) => "no violation",
        None => "unset",
    }
}

fn print_batch(result: Value, json: bool) -> anyhow::Result<()> {
    if json {
        println!("{result}");
        return Ok(());
    }
    #[derive(Deserialize)]
    struct Batch {
        id: u64,
        done: bool,
        counts: std::collections::BTreeMap<String, u64>,
        human_review_url: String,
    }
    let batch: Batch = serde_json::from_value(result)?;
    let status = if batch.done {
        "finished"
    } else {
        "in progress"
    };
    let counts = batch
        .counts
        .iter()
        .map(|(name, value)| format!("{value} {name}"))
        .collect::<Vec<_>>()
        .join(", ");
    println!("Review batch {} {status} · {counts}", batch.id);
    println!("Human review {}", batch.human_review_url);
    if !batch.done {
        println!("Check progress with nllint review batch {}", batch.id);
    }
    Ok(())
}

#[derive(Deserialize)]
struct CandidatePage {
    candidates: Vec<Candidate>,
    more: bool,
    human_review_url: Option<String>,
}

#[derive(Deserialize)]
struct Candidate {
    file_path: String,
    rule_id: String,
    pair_id: u64,
    run_id: u64,
    start_line: usize,
    end_line: usize,
    pipeline_decision: bool,
    agent_decision: Option<bool>,
    hosted_decision: Option<bool>,
    hosted_trajectory_id: Option<String>,
}

fn print_candidates(page: CandidatePage) -> anyhow::Result<()> {
    use std::io::{self, Write};
    let mut out = io::stdout().lock();
    if page.candidates.is_empty() {
        writeln!(out, "No disputed ranges match the query.")?;
    }
    for found in page.candidates {
        let target = IssueRef {
            pair_id: found.pair_id,
            span: nllint::engine::LineRegion {
                start: found.start_line,
                end: found.end_line,
            },
        };
        writeln!(
            out,
            "{}:{} [{}] · issue {target} · run {} · pipeline {} · agent {} · hosted {}",
            found.file_path,
            found.start_line,
            found.rule_id,
            found.run_id,
            decision_text(Some(found.pipeline_decision)),
            decision_text(found.agent_decision),
            decision_text(found.hosted_decision)
        )?;
        if let Some(id) = found.hosted_trajectory_id {
            writeln!(out, "  Hosted trajectory {id}")?;
        }
    }
    if page.more {
        writeln!(
            out,
            "More candidates available. Use --query with limit and offset to browse."
        )?;
    }
    if let Some(url) = page.human_review_url {
        writeln!(out, "Human review {url}")?;
    }
    Ok(())
}
