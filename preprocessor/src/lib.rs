//! # RPi3B Preprocessing Engine
//!
//! Lightweight MC server preprocessing engine designed for Raspberry Pi 3B.
//! Implements the two-tier architecture: dedup → filter → aggregate → compress → sign.
//!
//! ## Design Principles
//! - Zero game logic computation (no entity AI, redstone, physics)
//! - Bounded memory usage (~30MB working set)
//! - Batch-oriented I/O (never blocks on SD card)
//! - Forward-compatible schema (version field enables 1.20+ migration)

pub mod types;
pub mod pipeline;
pub mod filter;
pub mod crypto;
pub mod storage;

pub use types::*;
pub use pipeline::PreprocessingPipeline;
pub use storage::{SqliteStore, SignedChunkDelta, CacheManager, CacheTier, CachedChunk, CacheConfig, CacheStats, BatchWriter, BatchWriterConfig};