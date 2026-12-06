use std::{
    fmt,
    io::{self, Write},
    str::FromStr,
};

use anyhow::{Context, ensure};

use crate::engine::{LineRegion, RunReport, Violation};
use crate::rule::Severity;

pub fn print(report: &RunReport, mut output: impl Write, mut errors: impl Write) -> io::Result<()> {
    if let Some(failure) = &report.precondition_failure {
        writeln!(
            errors,
            "nllint: precondition failed (exit {})",
            failure
                .status
                .map_or_else(|| "signal".into(), |x| x.to_string())
        )?;
        writeln!(errors, "command: {}", failure.command.join(" "))?;
        if !failure.output.is_empty() {
            writeln!(errors, "{}", failure.output)?;
        }
        for path in &failure.files {
            writeln!(errors, "{}: skipped (precondition failed)", path.display())?;
        }
        return Ok(());
    }
    print_violations(&report.violations, &mut output)?;
    print_summary(report, output)
}

pub fn print_violations(violations: &[Violation], mut output: impl Write) -> io::Result<()> {
    for violation in violations {
        if violation.regions.is_empty() {
            writeln!(
                output,
                "{}: {} [{}] {} (rule: {}, confidence: {:.2})",
                violation.path.display(),
                violation.severity,
                violation.rule_id,
                compact_message(&violation.message),
                violation.rule_path.display(),
                violation.confidence
            )?;
        } else {
            for region in &violation.regions {
                writeln!(
                    output,
                    "{}:{}: {} [{}] {} (rule: {}, confidence: {:.2}; issue {})",
                    violation.path.display(),
                    display_region(region.start_line, region.end_line),
                    violation.severity,
                    violation.rule_id,
                    compact_message(&violation.message),
                    violation.rule_path.display(),
                    violation.confidence,
                    IssueRef {
                        pair_id: violation.pair_id as u64,
                        span: region.annotation_target()
                    }
                )?;
            }
        }
    }
    Ok(())
}

pub fn print_summary(report: &RunReport, mut output: impl Write) -> io::Result<()> {
    writeln!(
        output,
        "nllint: {} files, {} rules, {} submitted, {}, {} errors, {} warnings",
        report.files_checked,
        report.rules,
        report.api_requests,
        report.pairs,
        report.count(Severity::Error),
        report.count(Severity::Warning)
    )
}

fn compact_message(message: &str) -> String {
    message
        .lines()
        .map(str::trim)
        .filter(|line| !line.is_empty())
        .map(|line| line.trim_start_matches('#').trim_start())
        .collect::<Vec<_>>()
        .join(" ")
}

fn display_region(start: usize, end: usize) -> String {
    if start == end {
        start.to_string()
    } else {
        format!("{start}-{end}")
    }
}

#[derive(Clone, Debug)]
pub struct IssueRef {
    pub pair_id: u64,
    pub span: LineRegion,
}

impl fmt::Display for IssueRef {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "{}:{}",
            self.pair_id,
            display_region(self.span.start, self.span.end)
        )
    }
}

impl FromStr for IssueRef {
    type Err = anyhow::Error;

    fn from_str(value: &str) -> anyhow::Result<Self> {
        let (pair, span) = value
            .split_once(':')
            .context("expected PAIR:LINE or PAIR:START-END")?;
        let (start, end) = span.split_once('-').unwrap_or((span, span));
        let pair_id = pair.parse()?;
        let start = start.parse()?;
        let end = end.parse()?;
        ensure!(
            pair_id > 0 && start > 0 && end >= start,
            "expected a positive pair ID and an ordered, one-based range"
        );
        Ok(Self {
            pair_id,
            span: LineRegion { start, end },
        })
    }
}
