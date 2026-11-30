use std::collections::VecDeque;
use std::sync::{Mutex, OnceLock};

use base64::engine::general_purpose::STANDARD as BASE64_STANDARD;
use base64::Engine;
use sha2::{Digest, Sha256};

use crate::native_system::media::models::SystemMediaCoverResult;

pub(crate) const MAX_SYSTEM_MEDIA_COVER_BYTES: usize = 512 * 1024;
pub(crate) const MAX_CACHED_SYSTEM_MEDIA_COVERS: usize = 12;

pub(crate) fn system_media_cover_failure(
    track_key: &str,
    status: &str,
    reason: &str,
    bytes: usize,
) -> SystemMediaCoverResult {
    SystemMediaCoverResult {
        ok: false,
        status: status.to_string(),
        reason: reason.to_string(),
        track_key: track_key.to_string(),
        cover_key: String::new(),
        mime_type: String::new(),
        data_url: String::new(),
        bytes,
        cached: false,
    }
}

pub(crate) fn detect_cover_mime(bytes: &[u8]) -> Option<&'static str> {
    if bytes.len() >= 3 && bytes[0] == 0xFF && bytes[1] == 0xD8 && bytes[2] == 0xFF {
        return Some("image/jpeg");
    }
    if bytes.len() >= 8 && bytes[..8] == [0x89, b'P', b'N', b'G', 0x0D, 0x0A, 0x1A, 0x0A] {
        return Some("image/png");
    }
    if bytes.len() >= 12 && &bytes[..4] == b"RIFF" && &bytes[8..12] == b"WEBP" {
        return Some("image/webp");
    }
    if bytes.len() >= 6 && (&bytes[..6] == b"GIF87a" || &bytes[..6] == b"GIF89a") {
        return Some("image/gif");
    }
    if bytes.len() >= 2 && &bytes[..2] == b"BM" {
        return Some("image/bmp");
    }
    None
}

pub(crate) fn build_system_media_cover_payload(
    track_key: &str,
    bytes: &[u8],
) -> SystemMediaCoverResult {
    if bytes.is_empty() {
        return system_media_cover_failure(track_key, "empty", "empty_cover_bytes", 0);
    }
    if bytes.len() > MAX_SYSTEM_MEDIA_COVER_BYTES {
        return system_media_cover_failure(
            track_key,
            "too_large",
            "cover_exceeds_size_limit",
            bytes.len(),
        );
    }
    let Some(mime_type) = detect_cover_mime(bytes) else {
        return system_media_cover_failure(
            track_key,
            "unsupported_format",
            "unsupported_cover_format",
            bytes.len(),
        );
    };

    let digest = Sha256::digest(bytes);
    let mut hex = String::with_capacity(16);
    for byte in &digest[..8] {
        use std::fmt::Write;
        let _ = write!(&mut hex, "{byte:02x}");
    }
    let cover_key = format!("smtc:{hex}");
    let encoded = BASE64_STANDARD.encode(bytes);
    let data_url = format!("data:{mime_type};base64,{encoded}");

    SystemMediaCoverResult {
        ok: true,
        status: "ready".to_string(),
        reason: String::new(),
        track_key: track_key.to_string(),
        cover_key,
        mime_type: mime_type.to_string(),
        data_url,
        bytes: bytes.len(),
        cached: false,
    }
}

pub(crate) struct SystemMediaCoverCache {
    capacity: usize,
    entries: VecDeque<SystemMediaCoverResult>,
}

impl SystemMediaCoverCache {
    pub(crate) fn new(capacity: usize) -> Self {
        Self {
            capacity: capacity.max(1),
            entries: VecDeque::new(),
        }
    }

    pub(crate) fn get(&mut self, track_key: &str) -> Option<SystemMediaCoverResult> {
        let index = self
            .entries
            .iter()
            .position(|entry| entry.track_key == track_key)?;
        let entry = self.entries.remove(index)?;
        self.entries.push_back(entry.clone());
        let mut cached = entry;
        cached.cached = true;
        Some(cached)
    }

    pub(crate) fn peek_cover_key(&self, track_key: &str) -> Option<String> {
        self.entries
            .iter()
            .find(|entry| entry.track_key == track_key)
            .map(|entry| entry.cover_key.clone())
    }

    pub(crate) fn put(&mut self, entry: SystemMediaCoverResult) {
        if !entry.ok || entry.track_key.is_empty() || entry.data_url.is_empty() {
            return;
        }
        if let Some(index) = self
            .entries
            .iter()
            .position(|current| current.track_key == entry.track_key)
        {
            self.entries.remove(index);
        }
        while self.entries.len() >= self.capacity {
            self.entries.pop_front();
        }
        let mut stored = entry;
        stored.cached = false;
        self.entries.push_back(stored);
    }
}

fn global_cover_cache() -> &'static Mutex<SystemMediaCoverCache> {
    static CACHE: OnceLock<Mutex<SystemMediaCoverCache>> = OnceLock::new();
    CACHE.get_or_init(|| Mutex::new(SystemMediaCoverCache::new(MAX_CACHED_SYSTEM_MEDIA_COVERS)))
}

pub(crate) fn lookup_cached_cover_key(track_key: &str) -> Option<String> {
    if track_key.trim().is_empty() {
        return None;
    }
    global_cover_cache()
        .lock()
        .ok()
        .and_then(|cache| cache.peek_cover_key(track_key))
}

pub(crate) fn get_cached_cover(track_key: &str) -> Option<SystemMediaCoverResult> {
    if track_key.trim().is_empty() {
        return None;
    }
    global_cover_cache()
        .lock()
        .ok()
        .and_then(|mut cache| cache.get(track_key))
}

pub(crate) fn store_cached_cover(entry: &SystemMediaCoverResult) {
    if !entry.ok {
        return;
    }
    if let Ok(mut cache) = global_cover_cache().lock() {
        cache.put(entry.clone());
    }
}
