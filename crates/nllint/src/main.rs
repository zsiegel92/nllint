mod gateway_process;
mod review_command;

use review_command::ReviewCommand;

use std::{
    collections::BTreeSet,
    ffi::OsStr,
    fs::OpenOptions,
    io::Write,
    path::{Path, PathBuf},
    sync::Arc,
};

use anyhow::{Context, ensure};
use clap::{Args, Parser, Subcommand};
use nllint::{
    Config, Engine,
    cache::Cache,
    config::{self, PROJECT_SETTINGS},
    files,
    gateway::{Credentials, Gateway},
    precondition::CommandPrecondition,
    report,
    watch::{self, WatchOptions},
};

#[derive(Parser)]
#[command(
    version,
    about = "Run NLLint checks for the current project. Bare nllint is an alias for nllint check."
)]
struct Cli {
    #[arg(long, global = true, value_name = "PATH")]
    config: Option<PathBuf>,
    #[arg(long, global = true)]
    include_git_ignored: bool,
    /// Stream file findings before the final report or watch snapshot.
    #[arg(long, global = true)]
    stream: bool,
    #[command(flatten)]
    check: CheckOptions,
    #[command(subcommand)]
    command: Option<Command>,
}

#[derive(Args)]
struct CheckOptions {
    /// List selected files without running checks.
    #[arg(long)]
    dry_run: bool,
    /// Check only this project-relative file. Repeat to check an evaluation set.
    #[arg(long = "file", value_name = "PATH")]
    paths: Vec<PathBuf>,
    /// Print a one-shot check as structured JSON instead of human-readable text.
    #[arg(long)]
    json: bool,
    /// Ignore cached results for this check without changing the project's cache.
    #[arg(long)]
    force_fresh: bool,
}

impl CheckOptions {
    fn merge(&mut self, other: Self) {
        self.dry_run |= other.dry_run;
        self.paths.extend(other.paths);
        self.json |= other.json;
        self.force_fresh |= other.force_fresh;
    }
}

#[derive(Subcommand)]
enum Command {
    /// Run the linter once (same as bare nllint).
    Check(CheckOptions),
    /// Watch the project and emit complete diagnostic snapshots as JSON Lines.
    Watch {
        /// Atomically replace this file with the latest JSON snapshot.
        #[arg(long)]
        output: Option<PathBuf>,
        /// Write snapshots only to --output, not standard output.
        #[arg(long)]
        no_stdout: bool,
    },
    /// Search, annotate, and evaluate gateway traces using JSON.
    Review {
        #[command(subcommand)]
        action: ReviewCommand,
    },
    /// Manage the local gateway HTTP server.
    Gateway {
        #[command(subcommand)]
        action: GatewayAction,
    },
    /// Find, create, or generate schemas for NLLint settings.
    Config {
        #[command(subcommand)]
        action: ConfigAction,
    },
    /// Inspect or clear the local lint cache.
    Cache {
        #[command(subcommand)]
        action: CacheAction,
    },
    /// Print and run the project's precondition without linting files.
    Precondition {
        #[command(subcommand)]
        action: Option<PreconditionAction>,
    },
}

#[derive(Subcommand)]
enum GatewayAction {
    /// Start the local gateway HTTP server and its web interface.
    Start {
        #[arg(short = 'd', long)]
        detach: bool,
    },
    /// Stop the local gateway started with gateway start --detach.
    Stop,
}

#[derive(Subcommand)]
enum ConfigAction {
    /// Print the discovered project settings path, if configured.
    Path,
    /// Create a starter JSONC config, prompt, and rule in the current project.
    Init,
    /// Print the JSON Schema derived from the Rust config types.
    Schema {
        /// Write the schema to this path instead of stdout.
        #[arg(long)]
        output: Option<PathBuf>,
        /// Generate the credentials schema instead of the project schema.
        #[arg(long)]
        credentials: bool,
    },
}

#[derive(Subcommand)]
enum CacheAction {
    /// Print the resolved path to the local cache database.
    Path,
    /// Clear cached lint results and gateway sync metadata.
    Clear,
}

#[derive(Subcommand)]
enum PreconditionAction {
    /// Print and run the configured precondition, the default action.
    Check,
    /// Print the configured command as a JSON array without running it.
    Print,
}

#[tokio::main]
async fn main() {
    let status = match run().await {
        Ok(status) => status,
        Err(error) => {
            eprintln!("nllint: {error:#}");
            2
        }
    };
    std::process::exit(status);
}

async fn run() -> anyhow::Result<i32> {
    let mut cli = Cli::parse();
    let explicit = cli.config.as_deref().map(absolute).transpose()?;
    let config_path = match &cli.command {
        Some(
            Command::Gateway { .. }
            | Command::Config {
                action: ConfigAction::Schema { .. },
            },
        ) => None,
        Some(Command::Config {
            action: ConfigAction::Init,
        }) => Some(explicit.unwrap_or(absolute(Path::new(PROJECT_SETTINGS))?)),
        _ => match explicit {
            Some(path) => Some(path),
            None => config::discover(&std::env::current_dir()?).await?,
        },
    };
    ensure!(
        cli.check.paths.is_empty() || matches!(cli.command, None | Some(Command::Check(_))),
        "--file is only valid for one-shot checks"
    );
    match cli.command {
        Some(Command::Gateway { action }) => match action {
            GatewayAction::Start { detach } => gateway_process::start(detach).await,
            GatewayAction::Stop => gateway_process::stop().await,
        },
        Some(Command::Review { action }) => review_command::run(action, config_path).await,
        Some(Command::Cache { action }) => {
            ensure!(
                !cli.check.dry_run,
                "use nllint cache path to inspect the cache"
            );
            ensure!(!cli.check.json, "--json is only valid for one-shot checks");
            ensure!(!cli.stream, "--stream is only valid for checks and watch");
            ensure!(
                !cli.check.force_fresh,
                "--force-fresh is only valid for one-shot checks"
            );
            let config_path = config_path.context("no project settings found")?;
            let (root, config) = config::load_project(&config_path).await?;
            let path = config.cache_path(&root);
            match action {
                CacheAction::Path => println!("{}", path.display()),
                CacheAction::Clear => {
                    if Cache::clear(&path).await? {
                        println!("Cleared local cache at {}", path.display());
                    } else {
                        println!("Local cache is empty at {}", path.display());
                    }
                }
            }
            Ok(0)
        }
        Some(Command::Config { action }) => match action {
            ConfigAction::Path => {
                if let Some(path) = config_path {
                    println!("{}", path.display());
                }
                Ok(0)
            }
            ConfigAction::Init => {
                ensure!(!cli.check.json, "--json is only valid for one-shot checks");
                ensure!(!cli.stream, "--stream is only valid for checks and watch");
                ensure!(
                    !cli.check.force_fresh,
                    "--force-fresh is only valid for one-shot checks"
                );
                init(&config_path.context("missing project settings path")?)?;
                Ok(0)
            }
            ConfigAction::Schema {
                output,
                credentials,
            } => {
                ensure!(!cli.check.json, "--json is only valid for one-shot checks");
                ensure!(!cli.stream, "--stream is only valid for checks and watch");
                ensure!(
                    !cli.check.force_fresh,
                    "--force-fresh is only valid for one-shot checks"
                );
                schema(output.as_deref(), credentials)?;
                Ok(0)
            }
        },
        Some(Command::Precondition { action }) => {
            ensure!(!cli.check.json, "--json is only valid for one-shot checks");
            ensure!(!cli.stream, "--stream is only valid for checks and watch");
            ensure!(
                !cli.check.dry_run,
                "use nllint precondition print to inspect the command"
            );
            ensure!(
                !cli.check.force_fresh,
                "--force-fresh is only valid for one-shot checks"
            );
            precondition(config_path, action.unwrap_or(PreconditionAction::Check)).await
        }

        Some(Command::Watch { output, no_stdout }) => {
            ensure!(!cli.check.json, "watch already emits JSON Lines");
            ensure!(
                !cli.check.force_fresh,
                "--force-fresh is only valid for one-shot checks"
            );
            ensure!(!cli.check.dry_run, "--dry-run cannot be used with watch");
            ensure!(!cli.stream || !no_stdout, "--stream requires stdout");
            ensure!(
                output.is_some() || !no_stdout,
                "watch needs stdout or --output"
            );
            let Some(config_path) = config_path else {
                return Ok(0);
            };
            watch::run(
                config_path,
                cli.include_git_ignored,
                WatchOptions {
                    snapshot_file: output.map(|path| absolute(&path)).transpose()?,
                    stdout: !no_stdout,
                    stream: cli.stream,
                },
            )
            .await?;
            Ok(0)
        }
        action @ (None | Some(Command::Check(_))) => {
            if let Some(Command::Check(options)) = action {
                cli.check.merge(options);
            }
            let Some(config_path) = config_path else {
                ensure!(
                    cli.check.paths.is_empty(),
                    "--file requires project settings"
                );
                if cli.check.json {
                    println!(
                        "{}",
                        serde_json::to_string(&nllint::engine::RunReport::default())?
                    );
                } else {
                    eprintln!("nllint: no settings for this project");
                }
                return Ok(0);
            };
            check(
                config_path,
                cli.include_git_ignored,
                cli.check.dry_run,
                cli.check.json,
                cli.stream,
                cli.check.force_fresh,
                cli.check.paths,
            )
            .await
        }
    }
}

async fn precondition(
    config_path: Option<PathBuf>,
    action: PreconditionAction,
) -> anyhow::Result<i32> {
    let Some(path) = config_path else {
        println!("No project settings found.");
        return Ok(0);
    };
    let (root, config) = config::load_project(&path).await?;
    let Some(condition) = config.precondition else {
        println!("No precondition configured.");
        return Ok(0);
    };
    println!("{}", serde_json::to_string(&condition.command)?);
    if matches!(action, PreconditionAction::Print) {
        return Ok(0);
    }
    std::io::stdout().flush()?;
    let status = CommandPrecondition::new(condition).run(&root).await?;
    if status.success() {
        println!("Precondition passed.");
        Ok(0)
    } else {
        eprintln!("nllint: precondition failed ({status})");
        Ok(1)
    }
}

fn schema(output: Option<&Path>, credentials: bool) -> anyhow::Result<()> {
    let schema = if credentials {
        schemars::schema_for!(Credentials)
    } else {
        schemars::schema_for!(Config)
    };
    let value = serde_json::to_string_pretty(&schema)?;
    match output {
        Some(path) => {
            if let Some(parent) = path.parent() {
                std::fs::create_dir_all(parent)?;
            }
            std::fs::write(path, format!("{value}\n"))?;
        }
        None => println!("{value}"),
    }
    Ok(())
}

fn init(path: &Path) -> anyhow::Result<()> {
    ensure!(
        path.extension() == Some(OsStr::new("jsonc")),
        "config path must end in .jsonc: {}",
        path.display()
    );
    let root = path.parent().context("config path has no parent")?;
    let mut config = Config::default();
    config.rule_sets = vec![nllint::config::RuleSet {
        patterns: vec!["*.rs".into(), "**/*.rs".into()],
        exclude: Vec::new(),
        error: [("example-rule".into(), 0.8)].into(),
        warn: Default::default(),
    }];
    let schema_path = std::env::current_exe()?
        .parent()
        .and_then(Path::parent)
        .map(|parent| parent.join("share/nllint/nllint.schema.json"));
    let schema_path = schema_path.filter(|path| path.is_file()).or_else(|| {
        Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../schema/nllint.schema.json")
            .canonicalize()
            .ok()
    });
    if let Some(schema_path) = schema_path {
        config.schema = Some(
            url::Url::from_file_path(schema_path)
                .map_err(|_| anyhow::anyhow!("invalid installed schema path"))?
                .to_string(),
        );
    }
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)
        .with_context(|| format!("cannot create {} (it may already exist)", path.display()))?;
    writeln!(file, "{}", serde_json::to_string_pretty(&config)?)?;
    let rules_dir = root.join(&config.rules_dir);
    std::fs::create_dir_all(&rules_dir)?;
    create_if_absent(
        &root.join(&config.system_prompt),
        "You are a conservative semantic code linter. Report only clear violations visible in the supplied file.\n",
    )?;
    create_if_absent(
        &rules_dir.join("example-rule.md"),
        "# Example rule\n\nDescribe the issue here.\n\n---\n\nWrite detailed instructions for the model here.\n",
    )?;
    println!("Created {}", path.display());
    Ok(())
}

fn create_if_absent(path: &Path, content: &str) -> anyhow::Result<()> {
    match OpenOptions::new().write(true).create_new(true).open(path) {
        Ok(mut file) => {
            file.write_all(content.as_bytes())?;
            Ok(())
        }
        Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => Ok(()),
        Err(error) => Err(error.into()),
    }
}

async fn check(
    config_path: PathBuf,
    include_git_ignored: bool,
    dry_run: bool,
    json: bool,
    stream: bool,
    force_fresh: bool,
    paths: Vec<PathBuf>,
) -> anyhow::Result<i32> {
    ensure!(!dry_run || !json, "--dry-run and --json cannot be combined");
    ensure!(
        !dry_run || !stream,
        "--dry-run and --stream cannot be combined"
    );
    ensure!(!json || !stream, "--json and --stream cannot be combined");
    ensure!(
        !dry_run || !force_fresh,
        "--dry-run and --force-fresh cannot be combined"
    );
    let (root, mut config) = config::load_project(&config_path).await?;
    config.include_git_ignored |= include_git_ignored;
    let mut selected = files::discover(&root, &config)?;
    if !paths.is_empty() {
        let requested: BTreeSet<_> = paths.into_iter().collect();
        for path in &requested {
            ensure!(
                selected.binary_search(path).is_ok(),
                "--file {} is not selected by the project settings",
                path.display()
            );
        }
        selected.retain(|path| requested.contains(path));
    }
    if dry_run {
        println!("nllint: would lint {} files", selected.len());
        for path in selected {
            println!("{}", path.display());
        }
        return Ok(0);
    }
    let temporary_cache = force_fresh.then(tempfile::tempdir).transpose()?;
    if let Some(directory) = &temporary_cache {
        config.cache_dir = directory.path().to_path_buf();
    }
    let provider = Arc::new(Gateway::from_config(&config, &root).await?);
    let engine = Engine::new(root, config, provider);
    let result = if stream {
        engine
            .run_files_with_progress(selected, |file| {
                let stdout = std::io::stdout();
                let mut output = stdout.lock();
                report::print_violations(&file.violations, &mut output)?;
                output.flush()?;
                Ok(())
            })
            .await?
    } else {
        engine.run_files(selected).await?
    };
    if json {
        println!("{}", serde_json::to_string(&result)?);
    } else if stream && result.precondition_failure.is_none() {
        report::print_summary(&result, std::io::stdout())?;
    } else {
        report::print(&result, std::io::stdout(), std::io::stderr())?;
    }
    Ok(
        if result.precondition_failure.is_some() || result.has_errors() {
            1
        } else {
            0
        },
    )
}

fn absolute(path: &Path) -> anyhow::Result<PathBuf> {
    if path.is_absolute() {
        Ok(path.to_owned())
    } else {
        Ok(std::env::current_dir()?.join(path))
    }
}
