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
