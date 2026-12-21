//! Lõi âm thanh của TA-LiveDub, viết bằng Rust thuần (không phụ thuộc Python).
//!
//! Tách từ `rust_audio/src/lib.rs` để dùng chung cho mọi bản: app Tauri gọi thẳng,
//! module PyO3 của app Python sau này chỉ còn là lớp bọc mỏng quanh crate này.

pub mod dsp;
pub mod player;
pub mod wav;

/// Tần số mẫu nội bộ: mọi clip được đưa về 48 kHz mono trước khi phát.
pub const SR: u32 = 48_000;

pub use player::{Player, PlayerStatus};
