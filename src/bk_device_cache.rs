//! Non-secret display caches commit under the same lock as login and logout.
use hbb_common::config::LocalConfig;
use serde_derive::Deserialize;
use serde_json::{json, Value};

const CHANGED: &str = "The account or server changed";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Scope {
    token: String,
    audience: String,
    service_domain_id: String,
    user_id: u64,
    generation: u64,
}

impl Scope {
    fn matches(&self, token: &str, audience: &str, domain: &str, user_id: u64, generation: u64) -> bool {
        !self.token.is_empty() && !self.service_domain_id.is_empty() && self.user_id > 0
            && self.token == token && self.audience == audience && self.service_domain_id == domain
            && self.user_id == user_id && self.generation == generation
    }
    fn check(&self) -> Result<(), &'static str> {
        let user: Value = serde_json::from_str(&LocalConfig::get_option("user_info")).map_err(|_| CHANGED)?;
        let snapshot = crate::bk_service_settings::cached_account()?;
        if !crate::bk_profiles::is_current()
            || !self.matches(&LocalConfig::get_option("access_token"),
                &LocalConfig::get_option("bk-account-session-origin"),
                &LocalConfig::get_option("bk-account-session-domain"),
                user.get("id").and_then(Value::as_u64).unwrap_or(0),
                crate::bk_account_auth::generation())
            || snapshot.account_origin().as_deref() != Ok(self.audience.as_str()) {
            return Err(CHANGED);
        }
        Ok(())
    }
    fn key(&self) -> String {
        let raw = format!("{}\0{}\0{}", self.audience, self.service_domain_id, self.user_id);
        format!("bk-remote-device-cache-v2:{}", crate::encode64(raw.as_bytes()).replace('+', "-").replace('/', "_"))
    }
}

fn sanitized_cache(cache: &Value) -> Result<Value, &'static str> {
    let devices = cache.get("devices").and_then(Value::as_array).ok_or("Invalid account server response")?;
    let synced_at = cache.get("synced_at").and_then(Value::as_str).ok_or("Invalid account server response")?;
    if devices.len() > 200 || synced_at.len() > 64 { return Err("Invalid account server response"); }
    let mut safe = Vec::new();
    for device in devices {
        let id = device.get("id").and_then(Value::as_str).filter(|v| !v.is_empty()).ok_or("Invalid account server response")?;
        let mut output = json!({"id":id});
        for key in ["service_domain_id","native_id","name","user_name","note","device_group_name",
            "state","last_account_heartbeat","owner_user_id","enrollment_generation","authorization_generation",
            "route_version","record_version","can_manage","account_heartbeat_state",
            "screen_permission","input_permission","file_permission"] {
            if let Some(value) = device.get(key).filter(|value| value.is_string() || value.is_number() || value.is_boolean()) {
                output[key] = value.clone();
            }
        }
        let mut info = json!({});
        for key in ["device_name","os","username"] {
            if let Some(value) = device.get("info").and_then(|info| info.get(key)).and_then(Value::as_str) {
                info[key] = json!(value);
            }
        }
        output["info"] = info;
        safe.push(output);
    }
    Ok(json!({"synced_at":synced_at,"devices":safe}))
}

pub(crate) fn store(scope: Scope, cache: Value) -> Result<Value, &'static str> {
    let cache = sanitized_cache(&cache)?.to_string();
    if cache.len() > 8192 { return Ok(json!({"stored":false})); }
    let _guard = crate::bk_remote::ACCOUNT_SESSION_WRITE.lock().map_err(|_| CHANGED)?;
    scope.check()?;
    LocalConfig::set_option(scope.key(), cache);
    Ok(json!({"stored":true}))
}

pub(crate) fn remember_device(scope: Scope, device_id: &str) -> Result<Value, &'static str> {
    if device_id.is_empty() || device_id.len() > 128 { return Err("Invalid account server response"); }
    let _guard = crate::bk_remote::ACCOUNT_SESSION_WRITE.lock().map_err(|_| CHANGED)?;
    scope.check()?;
    LocalConfig::set_option("bk-local-device-display".into(), json!({
        "service_domain_id":scope.service_domain_id,"device_id":device_id}).to_string());
    Ok(json!({"stored":true}))
}

#[cfg(test)]
mod tests {
    use super::*;
    fn scope() -> Scope { Scope { token:"old-session".into(), audience:"https://test.invalid".into(),
        service_domain_id:"test-domain".into(), user_id:7, generation:12 } }

    #[test]
    fn late_cache_cannot_commit_to_a_new_login_or_after_logout() {
        let s=scope();
        assert!(s.matches("old-session","https://test.invalid","test-domain",7,12));
        assert!(!s.matches("new-session","https://test.invalid","test-domain",8,13));
        assert!(!s.matches("","https://test.invalid","test-domain",7,13));
        assert!(!s.matches("old-session","https://test.invalid","test-domain",7,14));
        assert!(!s.matches("old-session","https://other.invalid","test-domain",7,12));
        assert!(!s.matches("old-session","https://test.invalid","other-domain",7,12));
    }

    #[test]
    fn cache_excludes_credentials_and_unexpected_nested_fields() {
        let safe=sanitized_cache(&json!({"synced_at":"2026-11-29T12:00:00Z","devices":[{
            "id":"device","name":"Workstation","password":"must-not-store","public_key":"must-not-store",
            "info":{"os":"windows","token":"must-not-store"}}]})).unwrap().to_string();
        assert!(!safe.contains("must-not-store"));
        assert!(safe.contains("Workstation"));
    }
}
