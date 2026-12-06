use std::{io::ErrorKind, path::Path, sync::Arc};

use anyhow::Context;
use redb::{
    Builder, ConcurrencyMode, Database, DatabaseError, ReadableDatabase, ReadableTable,
    StorageError, TableDefinition, TableError,
};
use serde::{Serialize, de::DeserializeOwned};

pub(crate) const CACHE_FILE: &str = "cache.redb";
const RESULTS: TableDefinition<&str, &[u8]> = TableDefinition::new("results");

fn database_builder() -> Builder {
    let mut builder = Database::builder();
    builder.set_concurrency_mode(ConcurrencyMode::MultiWriter);
    builder
}

#[derive(Clone)]
pub struct Cache {
    database: Arc<Database>,
}

impl Cache {
    pub async fn open(path: &Path) -> anyhow::Result<Self> {
        if let Some(parent) = path.parent() {
            tokio::fs::create_dir_all(parent).await?;
        }
        let path = path.to_owned();
        let database =
            tokio::task::spawn_blocking(move || database_builder().create(path)).await??;
        Ok(Self {
            database: Arc::new(database),
        })
    }

    pub async fn clear(path: &Path) -> anyhow::Result<bool> {
        let path = path.to_owned();
        tokio::task::spawn_blocking(move || {
            let database = match database_builder().open(&path) {
                Ok(database) => database,
                Err(DatabaseError::Storage(StorageError::Io(error)))
                    if error.kind() == ErrorKind::NotFound =>
                {
                    return Ok(false);
                }
                Err(error) => {
                    return Err(error)
                        .with_context(|| format!("failed to open cache {}", path.display()));
                }
            };
            let transaction = database.begin_write()?;
            let cleared = transaction.delete_table(RESULTS)?;
            transaction.commit()?;
            Ok(cleared)
        })
        .await?
    }

    pub async fn get_many<T>(&self, keys: Vec<String>) -> anyhow::Result<Vec<Option<T>>>
    where
        T: DeserializeOwned + Send + 'static,
    {
        let database = Arc::clone(&self.database);
        tokio::task::spawn_blocking(move || {
            let transaction = database.begin_read()?;
            let table = match transaction.open_table(RESULTS) {
                Ok(table) => table,
                Err(TableError::TableDoesNotExist(_)) => {
                    return Ok(keys.into_iter().map(|_| None).collect());
                }
                Err(error) => return Err(error.into()),
            };
            let mut results = Vec::with_capacity(keys.len());
            for key in keys {
                let value = match table.get(key.as_str())? {
                    Some(bytes) => {
                        let decoded = serde_json::from_slice(bytes.value())
                            .context("invalid cached value")?;
                        Some(decoded)
                    }
                    None => None,
                };
                results.push(value);
            }
            Ok(results)
        })
        .await?
    }

    pub(crate) async fn replace_if_unchanged<T>(
        &self,
        key: &str,
        previous: T,
        next: T,
    ) -> anyhow::Result<bool>
    where
        T: DeserializeOwned + Serialize + Default + PartialEq + Send + 'static,
    {
        let database = Arc::clone(&self.database);
        let key = key.to_owned();
        tokio::task::spawn_blocking(move || {
            let encoded = serde_json::to_vec(&next)?;
            let transaction = database.begin_write()?;
            let mut table = transaction.open_table(RESULTS)?;
            let current: T = match table.get(key.as_str())? {
                Some(bytes) => {
                    serde_json::from_slice(bytes.value()).context("invalid cached value")?
                }
                None => T::default(),
            };
            if current != previous {
                return Ok(false);
            }
            table.insert(key.as_str(), encoded.as_slice())?;
            drop(table);
            transaction.commit()?;
            Ok(true)
        })
        .await?
    }

    pub async fn put_many<T>(&self, values: Vec<(String, T)>) -> anyhow::Result<()>
    where
        T: Serialize + Send + 'static,
    {
        let database = Arc::clone(&self.database);
        tokio::task::spawn_blocking(move || {
            // Encode before taking the cross-process writer lock.
            let mut entries = Vec::with_capacity(values.len());
            for (key, value) in values {
                entries.push((key, serde_json::to_vec(&value)?));
            }

            let transaction = database.begin_write()?;
            let mut table = transaction.open_table(RESULTS)?;
            for (key, bytes) in entries {
                table.insert(key.as_str(), bytes.as_slice())?;
            }
            drop(table);
            transaction.commit()?;
            Ok(())
        })
        .await?
    }
}

#[cfg(test)]
mod tests {
    use super::Cache;

    #[tokio::test]
    async fn stale_sync_cannot_replace_another_handles_update() -> anyhow::Result<()> {
        let dir = tempfile::tempdir()?;
        let path = dir.path().join("cache.redb");
        let first = Cache::open(&path).await?;
        let second = Cache::open(&path).await?;

        assert!(first.replace_if_unchanged("sync", 0_u64, 2).await?);
        assert!(!second.replace_if_unchanged("sync", 0_u64, 1).await?);
        assert_eq!(
            second.get_many::<u64>(vec!["sync".into()]).await?,
            vec![Some(2)]
        );
        Ok(())
    }
}
