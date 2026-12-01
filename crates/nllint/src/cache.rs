use std::{path::Path, sync::Arc};

use anyhow::Context;
use redb::{
    ConcurrencyMode, Database, ReadableDatabase, ReadableTable, TableDefinition, TableError,
};
use serde::{Serialize, de::DeserializeOwned};

pub(crate) const CACHE_FILE: &str = "cache.redb";
const RESULTS: TableDefinition<&str, &[u8]> = TableDefinition::new("results");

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
        let database = tokio::task::spawn_blocking(move || {
            Database::builder()
                .set_concurrency_mode(ConcurrencyMode::MultiWriter)
                .create(path)
        })
        .await??;
        Ok(Self {
            database: Arc::new(database),
        })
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
