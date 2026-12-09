//! SQLite storage backend with WAL mode optimization for RPi3B SD card.
//! 
//! Schema matches ARCHITECTURE.md section 4.1:
//!   - chunks: metadata index (chunk_x, chunk_z, dimension)
//!   - deltas: append-only log of compressed ChunkDelta payloads
//!   - player_state: cached player positions for fast validation lookups

use crate::types::*;
use anyhow::{Result, Context};
use std::path::Path;
use std::sync::Mutex;

/// SQLite store configured for RPi3B SD card characteristics.
/// Wrapped in Mutex for thread-safe sharing across BatchWriter background thread.
pub struct SqliteStore {
    conn: Mutex<rusqlite::Connection>,
}

impl SqliteStore {
    /// Open or create the database at the given path.
    /// Applies RPi3B-optimized PRAGMA settings from ARCHITECTURE.md §4.2.
    pub fn open(db_path: &Path) -> Result<Self> {
        let conn = rusqlite::Connection::open(db_path)
            .with_context(|| format!("Failed to open database at {:?}", db_path))?;

        // Apply optimizations for SD card + 1GB RAM device
        conn.execute_batch(
            "PRAGMA journal_mode = WAL;
             PRAGMA synchronous = NORMAL;
             PRAGMA cache_size = -8000;
             PRAGMA mmap_size = 268435456;
             PRAGMA wal_autocheckpoint = 1000;
             PRAGMA temp_store = MEMORY;"
        ).context("Failed to set PRAGMA optimizations")?;

        // Create tables if not exists
        Self::create_tables(&conn)?;

        Ok(Self { conn: Mutex::new(conn) })
    }

    /// Create the schema defined in ARCHITECTURE.md §4.1.
    fn create_tables(conn: &rusqlite::Connection) -> Result<()> {
        conn.execute_batch(
            "CREATE TABLE IF NOT EXISTS chunks (
                chunk_x INTEGER NOT NULL,
                chunk_z INTEGER NOT NULL,
                dimension TEXT NOT NULL DEFAULT 'overworld',
                last_modified INTEGER NOT NULL,
                delta_count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chunk_x, chunk_z, dimension)
            );

             CREATE TABLE IF NOT EXISTS deltas (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chunk_x INTEGER NOT NULL,
                chunk_z INTEGER NOT NULL,
                dimension TEXT NOT NULL,
                timestamp INTEGER NOT NULL,
                compressed_payload BLOB NOT NULL,
                hmac_signature BLOB NOT NULL,
                merkle_root BLOB NOT NULL,
                FOREIGN KEY (chunk_x, chunk_z, dimension) 
                    REFERENCES chunks(chunk_x, chunk_z, dimension)
            );

             CREATE TABLE IF NOT EXISTS player_state (
                uuid TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                last_known_x REAL NOT NULL DEFAULT 0.0,
                last_known_y REAL NOT NULL DEFAULT 0.0,
                last_known_z REAL NOT NULL DEFAULT 0.0,
                last_seen INTEGER NOT NULL DEFAULT 0,
                permissions TEXT DEFAULT 'default'
            );

             CREATE INDEX IF NOT EXISTS idx_deltas_chunk 
                ON deltas(chunk_x, chunk_z, dimension, timestamp DESC);
             CREATE INDEX IF NOT EXISTS idx_chunks_modified 
                ON chunks(last_modified DESC);"
        ).context("Failed to create tables")?;

        Ok(())
    }

    /// Insert a batch of ChunkDeltas in a single transaction.
    /// Returns the number of deltas inserted.
    pub fn insert_batch(&self, deltas: &[SignedChunkDelta]) -> Result<usize> {
        let mut conn = self.conn.lock().map_err(|e| anyhow::anyhow!("Mutex poisoned: {}", e))?;
        let tx = conn.transaction()?;

        for delta in deltas {
            // Upsert chunk metadata
            tx.execute(
                "INSERT INTO chunks (chunk_x, chunk_z, dimension, last_modified, delta_count)
                 VALUES (?1, ?2, ?3, ?4, 1)
                 ON CONFLICT(chunk_x, chunk_z, dimension) 
                 DO UPDATE SET last_modified = excluded.last_modified, 
                               delta_count = delta_count + 1",
                rusqlite::params![
                    delta.chunk_delta.region.chunk_x,
                    delta.chunk_delta.region.chunk_z,
                    dimension_to_str(delta.chunk_delta.region.dimension),
                    delta.chunk_delta.timestamp as i64,
                ],
            )?;

            // Insert the delta payload
            tx.execute(
                "INSERT INTO deltas (chunk_x, chunk_z, dimension, timestamp, compressed_payload, hmac_signature, merkle_root)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
                rusqlite::params![
                    delta.chunk_delta.region.chunk_x,
                    delta.chunk_delta.region.chunk_z,
                    dimension_to_str(delta.chunk_delta.region.dimension),
                    delta.chunk_delta.timestamp as i64,
                    delta.compressed_payload.as_slice(),
                    delta.chunk_delta.hmac_signature.as_slice(),
                    delta.chunk_delta.merkle_root.as_slice(),
                ],
            )?;
        }

        tx.commit()?;
        Ok(deltas.len())
    }

    /// Load the latest delta for a specific chunk region.
    pub fn load_latest_delta(&self, region: &RegionKey) -> Result<Option<Vec<u8>>> {
        let conn = self.conn.lock().map_err(|e| anyhow::anyhow!("Mutex poisoned: {}", e))?;
        let mut stmt = conn.prepare(
            "SELECT compressed_payload FROM deltas 
             WHERE chunk_x = ?1 AND chunk_z = ?2 AND dimension = ?3 
             ORDER BY timestamp DESC LIMIT 1"
        )?;

        let result = stmt.query_row(
            rusqlite::params![
                region.chunk_x,
                region.chunk_z,
                dimension_to_str(region.dimension),
            ],
            |row| row.get::<_, Vec<u8>>(0),
        );

        match result {
            Ok(payload) => Ok(Some(payload)),
            Err(rusqlite::Error::QueryReturnedNoRows) => Ok(None),
            Err(e) => Err(e.into()),
        }
    }

    /// Update player position cache.
    pub fn update_player_position(&self, uuid: &str, username: &str, x: f32, y: f32, z: f32) -> Result<()> {
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs() as i64;

        let conn = self.conn.lock().map_err(|e| anyhow::anyhow!("Mutex poisoned: {}", e))?;
        conn.execute(
            "INSERT INTO player_state (uuid, username, last_known_x, last_known_y, last_known_z, last_seen)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6)
             ON CONFLICT(uuid) DO UPDATE SET 
                last_known_x = excluded.last_known_x,
                last_known_y = excluded.last_known_y,
                last_known_z = excluded.last_known_z,
                last_seen = excluded.last_seen",
            rusqlite::params![uuid, username, x as f64, y as f64, z as f64, now],
        )?;

        Ok(())
    }

    /// Checkpoint WAL to main database (call periodically or on clean shutdown).
    pub fn checkpoint(&self) -> Result<()> {
        let conn = self.conn.lock().map_err(|e| anyhow::anyhow!("Mutex poisoned: {}", e))?;
        conn.execute_batch("PRAGMA wal_checkpoint(TRUNCATE);")?;
        Ok(())
    }

    /// Get database file size in bytes.
    pub fn db_size(&self) -> Result<u64> {
        let conn = self.conn.lock().map_err(|e| anyhow::anyhow!("Mutex poisoned: {}", e))?;
        let page_count: i64 = conn.query_row("PRAGMA page_count", [], |row| row.get(0))?;
        let page_size: i64 = conn.query_row("PRAGMA page_size", [], |row| row.get(0))?;
        Ok((page_count * page_size) as u64)
    }
}

/// A ChunkDelta paired with its compressed payload (for storage).
#[derive(Debug)]
pub struct SignedChunkDelta {
    pub chunk_delta: ChunkDelta,
    pub compressed_payload: Vec<u8>,
}

/// Convert Dimension enum to string for SQLite storage.
fn dimension_to_str(dim: Dimension) -> &'static str {
    match dim {
        Dimension::Overworld => "overworld",
        Dimension::Nether => "nether",
        Dimension::End => "end",
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::crypto::HmacKey;
    use tempfile::NamedTempFile;

    fn test_delta(cx: i32, cz: i32) -> SignedChunkDelta {
        let delta = ChunkDelta {
            version: SCHEMA_VERSION,
            mc_protocol: MC_PROTOCOL_1_12_2,
            timestamp: 1701984000,
            region: RegionKey { chunk_x: cx, chunk_z: cz, dimension: Dimension::Overworld },
            blocks: vec![],
            entities: vec![],
            merkle_root: [0u8; 32],
            hmac_signature: [0u8; 32],
        };

        let payload = bincode::serialize(&delta).unwrap();
        SignedChunkDelta { chunk_delta: delta, compressed_payload: payload }
    }

    #[test]
    fn test_open_creates_tables() {
        let tmp = NamedTempFile::new().unwrap();
        let store = SqliteStore::open(tmp.path()).unwrap();
        
        // Verify tables exist by querying schema
        let conn = store.conn.lock().unwrap();
        let count: i64 = conn.query_row(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table'", [], |r| r.get(0)
        ).unwrap();
        assert!(count >= 3); // chunks, deltas, player_state
    }

    #[test]
    fn test_insert_and_load_batch() {
        let tmp = NamedTempFile::new().unwrap();
        let store = SqliteStore::open(tmp.path()).unwrap();

        let deltas = vec![test_delta(10, -5), test_delta(11, -5), test_delta(10, -4)];
        let inserted = store.insert_batch(&deltas).unwrap();
        assert_eq!(inserted, 3);

        // Load back one of them
        let region = RegionKey { chunk_x: 10, chunk_z: -5, dimension: Dimension::Overworld };
        let loaded = store.load_latest_delta(&region).unwrap();
        assert!(loaded.is_some());
    }

    #[test]
    fn test_upsert_increments_count() {
        let tmp = NamedTempFile::new().unwrap();
        let store = SqliteStore::open(tmp.path()).unwrap();

        let region = RegionKey { chunk_x: 5, chunk_z: 5, dimension: Dimension::Overworld };
        
        // Insert same chunk twice
        store.insert_batch(&[test_delta(5, 5)]).unwrap();
        store.insert_batch(&[test_delta(5, 5)]).unwrap();

        let count: i64 = {
            let conn = store.conn.lock().unwrap();
            conn.query_row(
                "SELECT delta_count FROM chunks WHERE chunk_x=5 AND chunk_z=5", [], |r| r.get(0)
            ).unwrap()
        };
        assert_eq!(count, 2);
    }

    #[test]
    fn test_player_position_update() {
        let tmp = NamedTempFile::new().unwrap();
        let store = SqliteStore::open(tmp.path()).unwrap();

        store.update_player_position("uuid-123", "Steve", 100.5, 64.0, -200.3).unwrap();
        
        let (x, y, z): (f64, f64, f64) = {
            let conn = store.conn.lock().unwrap();
            conn.query_row(
                "SELECT last_known_x, last_known_y, last_known_z FROM player_state WHERE uuid='uuid-123'",
                [], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?))
            ).unwrap()
        };

        assert!((x - 100.5).abs() < 0.01);
        assert!((y - 64.0).abs() < 0.01);
        assert!((z - (-200.3)).abs() < 0.01);
    }
}