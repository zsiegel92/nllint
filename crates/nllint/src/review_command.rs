use std::{io::Read, path::PathBuf};

use anyhow::{Context, ensure};
use clap::Subcommand;
use nllint::{Config, config, gateway::Gateway};

#[derive(Subcommand)]
pub enum ReviewCommand {
    /// Search traces using a TraceSearch JSON query.
    Search {
        #[arg(long, default_value = "{}")]
        query: String,
    },
    /// Read a rule run and its annotations.
    Run { run_id: u64 },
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
    ConfigureLabeler {
        #[arg(long)]
        body: Option<String>,
    },
    /// Queue hosted annotations by run IDs or a sampling query.
    RequestAgent {
        #[arg(long)]
        body: Option<String>,
    },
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
    SaveEval {
        #[arg(long)]
        body: Option<String>,
    },
    /// Score a saved evaluation set.
    ScoreEval {
        set_id: u64,
        #[arg(long)]
        body: Option<String>,
    },
    /// Compare predictions against human file annotations.
    Alignment {
        #[arg(long)]
        body: Option<String>,
    },
    /// Queue prompt optimization for a hosted reviewer.
    #[command(alias = "optimize-agent")]
    OptimizeReviewerPrompt {
        #[arg(long)]
        body: Option<String>,
    },
}

pub async fn run(action: ReviewCommand, config_path: Option<PathBuf>) -> anyhow::Result<i32> {
    use reqwest::Method;
    let (root, config) = match config_path {
        Some(path) => config::load_project(&path).await?,
        None => (std::env::current_dir()?, Config::default()),
    };
    let gateway = Gateway::from_config(&config, &root).await?;
    let (method, path, body) = match action {
        ReviewCommand::Search { query } => (Method::POST, "traces/search".into(), Some(query)),
        ReviewCommand::Run { run_id } => (Method::GET, format!("runs/{run_id}"), None),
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
        ReviewCommand::ConfigureLabeler { body } => (
            Method::POST,
            "agentic-labelers".into(),
            Some(read_body(body)?),
        ),
        ReviewCommand::RequestAgent { body } => (
            Method::POST,
            "agent-requests".into(),
            Some(read_body(body)?),
        ),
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
        ReviewCommand::SaveEval { body } => {
            (Method::POST, "eval-sets".into(), Some(read_body(body)?))
        }
        ReviewCommand::ScoreEval { set_id, body } => (
            Method::POST,
            format!("eval-sets/{set_id}/score"),
            Some(read_body(body)?),
        ),
        ReviewCommand::Alignment { body } => (
            Method::POST,
            "evals/alignment".into(),
            Some(read_body(body)?),
        ),
        ReviewCommand::OptimizeReviewerPrompt { body } => (
            Method::POST,
            "reviewer-prompt-optimizations".into(),
            Some(read_body(body)?),
        ),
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
