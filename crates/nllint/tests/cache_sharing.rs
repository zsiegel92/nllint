use nllint::cache::Cache;

#[tokio::test]
async fn cache_is_shared_between_processes() -> anyhow::Result<()> {
    const PEER_PATH: &str = "NLLINT_TEST_CACHE_PEER_PATH";

    if let Some(path) = std::env::var_os(PEER_PATH) {
        let cache = Cache::open(path.as_ref()).await?;
        assert_eq!(
            cache.get_many::<u32>(vec!["parent".into()]).await?,
            vec![Some(1)]
        );
        cache.put_many(vec![("child".into(), 2)]).await?;
        return Ok(());
    }

    let dir = tempfile::tempdir()?;
    let path = dir.path().join("cache.redb");
    let cache = Cache::open(&path).await?;
    assert_eq!(
        cache.get_many::<u32>(vec!["parent".into()]).await?,
        vec![None]
    );
    cache.put_many(vec![("parent".into(), 1)]).await?;

    let peer = tokio::process::Command::new(std::env::current_exe()?)
        .args(["--exact", "cache_is_shared_between_processes"])
        .env(PEER_PATH, &path)
        .output()
        .await?;
    assert!(
        peer.status.success(),
        "cache peer failed:\n{}\n{}",
        String::from_utf8_lossy(&peer.stdout),
        String::from_utf8_lossy(&peer.stderr)
    );
    assert_eq!(
        cache
            .get_many::<u32>(vec!["parent".into(), "child".into()])
            .await?,
        vec![Some(1), Some(2)]
    );
    Ok(())
}

#[tokio::test]
async fn cache_cli_clears_the_configured_database_while_it_is_open() -> anyhow::Result<()> {
    let dir = tempfile::tempdir()?;
    let config = dir.path().join(".nllintrc.jsonc");
    tokio::fs::write(
        &config,
        r#"{"cache_dir":"custom","rule_sets":[{"match":["*.rs"],"warn":{"example":0.8}}]}"#,
    )
    .await?;
    let path = dir.path().canonicalize()?.join("custom/cache.redb");
    let run = |action| {
        let mut command = tokio::process::Command::new(env!("CARGO_BIN_EXE_nllint"));
        command.arg("--config").arg(&config).args(["cache", action]);
        async move {
            let output = command.output().await?;
            anyhow::ensure!(
                output.status.success(),
                "{}",
                String::from_utf8_lossy(&output.stderr)
            );
            Ok::<_, anyhow::Error>(String::from_utf8(output.stdout)?)
        }
    };

    assert_eq!(run("path").await?.trim_end(), path.to_str().unwrap());
    assert!(run("clear").await?.contains("Local cache is empty"));
    assert!(!path.exists());

    let cache = Cache::open(&path).await?;
    let keys = vec![String::from("file-result"), String::from("sync:example")];
    cache
        .put_many(vec![(keys[0].clone(), 1_u32), (keys[1].clone(), 2)])
        .await?;
    assert!(run("clear").await?.contains("Cleared local cache"));
    assert_eq!(cache.get_many::<u32>(keys.clone()).await?, vec![None, None]);
    assert!(run("clear").await?.contains("Local cache is empty"));

    cache.put_many(vec![(keys[0].clone(), 3_u32)]).await?;
    assert_eq!(cache.get_many::<u32>(keys).await?, vec![Some(3), None]);
    Ok(())
}
