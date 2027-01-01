use std::{
    collections::BTreeSet,
    path::Path,
    sync::Arc,
    time::{SystemTime, UNIX_EPOCH},
};

use anyhow::{Context, ensure};
use serde::{Deserialize, Serialize};
use serde_json::json;

use crate::{
    cache::Cache,
    config::{self, Config},
    engine::LineRegion,
    hash, request_limit,
    rule::Rule,
};

#[derive(Clone, Deserialize, Serialize)]
pub struct RuleAnswer {
    pub rule_id: String,
    pub pair_id: i64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub run_id: Option<u64>,
    pub ranges: Vec<Finding>,
}

#[derive(Deserialize)]
pub struct GatewayRuleAnswer {
    #[serde(flatten)]
    pub answer: RuleAnswer,
    pub evaluated: bool,
}

#[derive(Clone, Deserialize, Serialize)]
pub struct Finding {
    #[serde(flatten)]
    pub region: LineRegion,
    pub confidence: f64,
}

pub const LINT_STATUS_BATCH_SIZE: usize = 256;

#[derive(Deserialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum LintStatus {
    Ready { results: Vec<GatewayRuleAnswer> },
    Pending,
    Failed,
}

#[derive(Deserialize)]
pub struct LintResult {
    pub id: String,
    version: String,
    #[serde(flatten)]
    pub status: LintStatus,
}

#[derive(Deserialize)]
pub struct LintSubmission {
    #[serde(flatten)]
    pub result: LintResult,
    pub new_rule_ids: BTreeSet<String>,
}

impl LintResult {
    fn validate(&self, expected_version: &str) -> anyhow::Result<()> {
        if self.version != expected_version {
            return Err(VersionChanged.into());
        }
        ensure!(
            self.id.len() == 32 && self.id.bytes().all(|c| c.is_ascii_hexdigit()),
            "invalid gateway job ID"
        );
        Ok(())
    }
}

type PairIdentity = [String; 5];

#[derive(Clone, Default, Deserialize, PartialEq, Serialize)]
pub struct SyncState {
    pub version: String,
    cursor: i64,
    #[serde(default)]
    fetched: u64,
    #[serde(default)]
    changes: Arc<Vec<Change>>,
}

#[derive(Clone, Deserialize, PartialEq, Serialize)]
struct Change {
    identity: PairIdentity,
    revision: i64,
}

impl SyncState {
    fn apply_delta(&mut self, delta: Self, now: u64) {
        if delta.cursor < self.cursor {
            self.changes = Arc::default();
        }
        self.cursor = delta.cursor;
        self.version = delta.version;
        self.fetched = now;
        if delta.changes.is_empty() {
            return;
        }

        let changes = Arc::make_mut(&mut self.changes);
        changes.extend(Arc::unwrap_or_clone(delta.changes));
        changes.sort_unstable_by(|left, right| {
            left.identity
                .cmp(&right.identity)
                .then(right.revision.cmp(&left.revision))
        });
        changes.dedup_by(|left, right| left.identity == right.identity);
    }

    pub fn revision(&self, identity: &PairIdentity) -> i64 {
        self.changes
            .binary_search_by(|change| change.identity.cmp(identity))
            .map_or(0, |index| self.changes[index].revision)
    }
}

#[derive(Default, Deserialize, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct Credentials {
    #[serde(rename = "$schema")]
    schema: Option<String>,
    gateway_base_url: Option<String>,
    gateway_api_key: Option<String>,
}

#[derive(Debug)]
pub struct VersionChanged;

impl std::fmt::Display for VersionChanged {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "gateway version changed during linting")
    }
}

impl std::error::Error for VersionChanged {}

pub struct Gateway {
    http: reqwest::Client,
    base_url: String,
    api_key: String,
    pub project: String,
    pub namespace: String,
}

impl Gateway {
    pub async fn from_config(config: &Config, root: &Path) -> anyhow::Result<Self> {
        let path = config::config_home().join("config.json");
        let saved: Credentials = match tokio::fs::read_to_string(path).await {
            Ok(text) => serde_json::from_str(&text).context("invalid nllint config.json")?,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => Credentials::default(),
            Err(error) => return Err(error.into()),
        };
        let required = |name, fallback: Option<String>| {
            std::env::var(name)
                .ok()
                .filter(|text| !text.trim().is_empty())
                .or(fallback)
                .filter(|text| !text.trim().is_empty())
                .with_context(|| format!("set {name} or configure nllint config.json"))
        };
        let base_url = required("NLLINT_GATEWAY_BASE_URL", saved.gateway_base_url)?;
        let base_url = base_url.trim_end_matches('/').to_owned();
        let url = url::Url::parse(&base_url)?;
        ensure!(
            matches!(url.scheme(), "http" | "https")
                && url.host().is_some()
                && url.username().is_empty()
                && url.password().is_none()
                && url.query().is_none()
                && url.fragment().is_none(),
            "invalid gateway base URL"
        );
        let api_key = required("NLLINT_GATEWAY_API_KEY", saved.gateway_api_key)?;
        let project = config.project_id.clone().unwrap_or_else(|| {
            let name = root.file_name().unwrap_or_default().to_string_lossy();
            let digest = hash::bytes(root.to_string_lossy().as_bytes());
            format!("{name}-{}", &digest[..12])
        });
        let namespace = hash::key("gateway", &(&base_url, &api_key, &project))?;
        Ok(Self {
            http: reqwest::Client::builder()
                .timeout(config.request_timeout())
                .redirect(reqwest::redirect::Policy::none())
                .build()?,
            base_url,
            api_key,
            project,
            namespace,
        })
    }

    async fn request<T: serde::de::DeserializeOwned>(
        &self,
        request: reqwest::RequestBuilder,
    ) -> anyhow::Result<T> {
        let _permit = request_limit::acquire().await?;
        self.send(request).await
    }

    async fn send<T: serde::de::DeserializeOwned>(
        &self,
        request: reqwest::RequestBuilder,
    ) -> anyhow::Result<T> {
        let response = request
            .bearer_auth(&self.api_key)
            .send()
            .await
            .context("gateway request failed")?
            .error_for_status()?;
        response
            .json()
            .await
            .context("invalid response from nllint gateway")
    }

    pub async fn review(
        &self,
        method: reqwest::Method,
        path: &str,
        body: Option<serde_json::Value>,
    ) -> anyhow::Result<serde_json::Value> {
        let mut request = self
            .http
            .request(method, format!("{}/v1/{path}", self.base_url))
            .header("X-NLLint-Client", "cli");
        if let Some(body) = body {
            request = request.json(&body);
        }
        let _permit = request_limit::acquire().await?;
        let response = request.bearer_auth(&self.api_key).send().await?;
        let status = response.status();
        if !status.is_success() {
            let detail = response
                .json::<serde_json::Value>()
                .await
                .ok()
                .and_then(|value| value.get("detail").cloned())
                .unwrap_or_default();
            anyhow::bail!("gateway returned {status}: {detail}");
        }
        Ok(response.json().await?)
    }

    pub async fn sync(
        &self,
        cache: &Cache,
        interval: u64,
        require_sync: bool,
    ) -> anyhow::Result<SyncState> {
        let key = format!("sync:{}", self.namespace);
        loop {
            let mut state: SyncState = cache
                .get_many(vec![key.clone()])
                .await?
                .pop()
                .flatten()
                .unwrap_or_default();
            let now = SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs();
            if !state.version.is_empty() && now.saturating_sub(state.fetched) < interval {
                return Ok(state);
            }
            let delta: SyncState = match self
                .request(self.http.get(format!("{}/v1/sync", self.base_url)).query(&[
                    ("project", self.project.as_str()),
                    ("cursor", &state.cursor.to_string()),
                ]))
                .await
            {
                Ok(delta) => delta,
                Err(error)
                    if !require_sync && !state.version.is_empty() && is_transient(&error) =>
                {
                    eprintln!("nllint: gateway sync unavailable; using previously cached metadata");
                    return Ok(state);
                }
                Err(error) => return Err(error),
            };
            let previous = state.clone();
            state.apply_delta(delta, now);
            if cache
                .replace_if_unchanged(&key, previous, state.clone())
                .await?
            {
                return Ok(state);
            }
        }
    }

    pub async fn submit_lint(
        &self,
        prompt: &str,
        path: &str,
        source: &str,
        rules: &[(&Rule, String)],
        expected_version: &str,
    ) -> anyhow::Result<LintSubmission> {
        // The engine bounds concurrent submissions independently of other HTTP calls.
        let submission: LintSubmission = self
            .send(
                self.http
                    .post(format!("{}/v1/lint", self.base_url))
                    .json(&json!({
                        "project": self.project, "path": path, "source": source, "prompt": prompt,
                        "rules": rules.iter().map(|(rule, path)| json!({
                            "id": rule.id, "path": path, "text": rule.markdown
                        })).collect::<Vec<_>>(),
                    })),
            )
            .await?;
        submission.result.validate(expected_version)?;
        Ok(submission)
    }

    pub async fn lint_results(
        &self,
        ids: &[String],
        expected_version: &str,
    ) -> anyhow::Result<Vec<LintResult>> {
        let results: Vec<LintResult> = self
            .request(
                self.http
                    .post(format!("{}/v1/lint/results", self.base_url))
                    .json(&json!({ "ids": ids })),
            )
            .await?;
        ensure!(
            results.iter().map(|result| &result.id).eq(ids),
            "gateway returned the wrong lint job IDs"
        );
        for result in &results {
            result.validate(expected_version)?;
        }
        Ok(results)
    }
}

pub(crate) fn is_transient(error: &anyhow::Error) -> bool {
    error.downcast_ref::<reqwest::Error>().is_some_and(|error| {
        error.is_connect()
            || error.is_timeout()
            || error.is_request()
            || error.is_body()
            || error
                .status()
                .is_some_and(|status| status.is_server_error() || status.as_u16() == 429)
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sync_reuses_unchanged_index_and_discards_stale_revisions() {
        let identity = ["path", "rule", "file", "hash", "prompt"].map(String::from);
        let delta = |cursor, revisions: &[i64]| SyncState {
            cursor,
            changes: Arc::new(
                revisions
                    .iter()
                    .map(|&revision| Change {
                        identity: identity.clone(),
                        revision,
                    })
                    .collect(),
            ),
            ..Default::default()
        };
        let mut state = SyncState::default();
        state.apply_delta(delta(1, &[1]), 10);
        let original = state.clone();
        state.apply_delta(delta(1, &[]), 20);
        assert!(Arc::ptr_eq(&state.changes, &original.changes));
        assert_eq!(state.fetched, 20);
        state.apply_delta(delta(3, &[3, 2]), 30);
        assert_eq!(state.revision(&identity), 3);
        assert_eq!(original.revision(&identity), 1);
        state.apply_delta(delta(0, &[]), 40);
        assert_eq!(state.revision(&identity), 0);
    }
}
