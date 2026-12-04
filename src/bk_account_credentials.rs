//! Account shortcut credentials never use the native numeric-id password store.
use serde_derive::{Deserialize, Serialize};

pub const UNAVAILABLE: &str = "Account credential storage is unavailable";

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct SavedPassword {
    pub binding: String,
    pub salt: String,
    pub password: Vec<u8>,
}

pub fn read_bytes(scope: &str, key: &str) -> Result<Option<Vec<u8>>, &'static str> {
    validate(scope, key)?;
    platform::read(scope, key)
}

pub fn write_bytes(scope: &str, key: &str, bytes: &[u8]) -> Result<(), &'static str> {
    validate(scope, key)?;
    if bytes.is_empty() || bytes.len() > 2560 {
        return Err(UNAVAILABLE);
    }
    platform::write(scope, key, bytes)
}

pub fn read(scope: &str, key: &str) -> Result<Option<SavedPassword>, &'static str> {
    validate(scope, key)?;
    let Some(mut raw) = platform::read(scope, key)? else {
        return Ok(None);
    };
    let decoded = serde_json::from_slice(&raw);
    raw.fill(0);
    let value: SavedPassword = decoded.map_err(|_| UNAVAILABLE)?;
    if value.binding.len() != 64 || value.password.len() != 32 || value.salt.len() > 256 {
        return Err(UNAVAILABLE);
    }
    Ok(Some(value))
}

pub fn write(scope: &str, key: &str, value: &SavedPassword) -> Result<(), &'static str> {
    validate(scope, key)?;
    let mut bytes = serde_json::to_vec(value).map_err(|_| UNAVAILABLE)?;
    let result = platform::write(scope, key, &bytes);
    bytes.fill(0);
    result
}

pub fn remove(scope: &str, key: &str) -> Result<(), &'static str> {
    validate(scope, key)?;
    platform::remove(scope, key)
}

pub fn clear(scope: &str) -> Result<(), &'static str> {
    validate(scope, scope)?;
    platform::clear(scope)
}

fn validate(scope: &str, key: &str) -> Result<(), &'static str> {
    if [scope, key]
        .iter()
        .any(|s| s.len() != 64 || !s.bytes().all(|b| b.is_ascii_hexdigit()))
    {
        return Err(UNAVAILABLE);
    }
    Ok(())
}

#[cfg(target_os = "windows")]
#[path = "bk_account_credentials_windows.rs"]
mod platform;

#[cfg(target_os = "android")]
#[path = "bk_account_credentials_android.rs"]
mod platform;

#[cfg(not(any(target_os = "windows", target_os = "android")))]
mod platform {
    use super::UNAVAILABLE;
    pub fn read(_: &str, _: &str) -> Result<Option<Vec<u8>>, &'static str> {
        Err(UNAVAILABLE)
    }
    pub fn write(_: &str, _: &str, _: &[u8]) -> Result<(), &'static str> {
        Err(UNAVAILABLE)
    }
    pub fn remove(_: &str, _: &str) -> Result<(), &'static str> {
        Err(UNAVAILABLE)
    }
    pub fn clear(_: &str) -> Result<(), &'static str> {
        Err(UNAVAILABLE)
    }
}
