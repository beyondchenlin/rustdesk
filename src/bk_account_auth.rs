//! Self-hosted account authentication is independent from receiving-device identity.
use hbb_common::config::LocalConfig;
use serde_derive::Deserialize;
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    io::Read,
    sync::{atomic::{AtomicU64, Ordering}, Mutex, OnceLock},
    time::{Duration, Instant},
};

const CHANGED: &str = "The account or server changed";
const FAILED: &str = "The account request failed";
static GENERATION: AtomicU64 = AtomicU64::new(0);
static LOGOUTS: OnceLock<Mutex<HashMap<String, (Instant, Option<bool>)>>> = OnceLock::new();

pub fn generation() -> u64 { GENERATION.load(Ordering::Acquire) }
pub fn invalidate() { GENERATION.fetch_add(1, Ordering::AcqRel); }

pub fn session_matches(snapshot: &crate::bk_service_settings::Snapshot, token: &str) -> bool {
    !token.is_empty()
        && LocalConfig::get_option("access_token") == token
        && snapshot.account_origin().as_deref()
            == Ok(LocalConfig::get_option("bk-account-session-origin").as_str())
}


fn public_user(value: &Value) -> Result<Value, &'static str> {
    if value.get("id").and_then(Value::as_u64).unwrap_or(0) == 0
        || value.get("name").and_then(Value::as_str).map_or(true, |name| name.is_empty() || name.len() > 256)
    {
        return Err("Invalid account server response");
    }
    let mut result = serde_json::Map::new();
    for key in ["id", "name", "display_name", "avatar", "status", "is_admin"] {
        if let Some(field) = value.get(key) { result.insert(key.to_owned(), field.clone()); }
    }
    Ok(Value::Object(result))
}

fn exchange(
    snapshot: &crate::bk_service_settings::Snapshot,
    path: &str,
    token: &str,
    body: &Value,
) -> Result<(u16, Value), &'static str> {
    if !matches!(path, "/api/login" | "/api/currentUser" | "/api/logout") {
        return Err(FAILED);
    }
    let encoded = serde_json::to_vec(body).map_err(|_| FAILED)?;
    if encoded.len() > 16 * 1024 || !body.is_object() { return Err(FAILED); }
    let audience = snapshot.account_origin()?;
    crate::bk_account_transport::validate_device_route(&audience, snapshot.socks.is_some())?;
    let client = crate::bk_account_transport::native_client(&audience, &snapshot.socks)?;
    let mut outgoing = client.post(format!("{audience}{path}"))
        .timeout(Duration::from_secs(10))
        .header(reqwest::header::CONTENT_TYPE, "application/json")
        .header(reqwest::header::ACCEPT, "application/json")
        .header("X-BK-Protocol-Version", "2")
        .body(encoded);
    if !token.is_empty() { outgoing = outgoing.bearer_auth(token); }
    let response = outgoing.send().map_err(|_| FAILED)?;
    let status = response.status().as_u16();
    if response.content_length().is_some_and(|size| size > 1024 * 1024) { return Err(FAILED); }
    let mut bytes = Vec::new();
    response.take(1024 * 1024 + 1).read_to_end(&mut bytes).map_err(|_| FAILED)?;
    if bytes.len() > 1024 * 1024 { return Err(FAILED); }
    let data = if bytes.is_empty() { Value::Null } else {
        serde_json::from_slice(&bytes).map_err(|_| FAILED)?
    };
    let current = crate::bk_service_settings::cached_account()?;
    if !snapshot.same_route(&current) { return Err(CHANGED); }
    Ok((status, data))
}

#[derive(Deserialize)]
#[serde(tag="op", rename_all="snake_case", deny_unknown_fields)]
enum Request {
    Context,
    Login { generation: u64, body: Value },
    CommitLogin { generation: u64, audience: String, token: String, user: Value },
    CancelLogin { generation: u64 },
    CurrentUser,
    BeginLogout { audience: String, token: String, generation: Option<u64> },
    LogoutStatus { request_id: String },
}

fn perform(request: Request) -> Result<Value, &'static str> {
    match request {
        Request::Context => {
            if crate::bk_profiles::current() == crate::bk_profiles::Profile::Official {
                return Ok(json!({"managed":false}));
            }
            let _guard = crate::bk_remote::ACCOUNT_SESSION_WRITE.lock().unwrap();
            let snapshot = crate::bk_service_settings::cached_account()?;
            Ok(json!({"managed":true,"generation":generation(),"audience":snapshot.account_origin()?,
                "session_bound":session_matches(&snapshot, &LocalConfig::get_option("access_token"))}))
        }
        Request::CancelLogin { generation: expected } => {
            let _guard = crate::bk_remote::ACCOUNT_SESSION_WRITE.lock().unwrap();
            if generation() == expected { invalidate(); }
            Ok(json!({"canceled":true}))
        }
        Request::CommitLogin { generation: expected, audience, token, user } => {
            let _guard = crate::bk_remote::ACCOUNT_SESSION_WRITE.lock().unwrap();
            let snapshot = crate::bk_service_settings::cached_account()?;
            if generation() != expected || token.is_empty() || token.len() > 8192
                || !user.is_object() || snapshot.account_origin().as_deref() != Ok(audience.as_str()) {
                return Err(CHANGED);
            }
            let user = public_user(&user)?;
            if !LocalConfig::get_option("access_token").is_empty() {
                crate::bk_account_connection::clear_current().map_err(|_| "Saved account credentials could not be removed")?;
            }
            LocalConfig::set_option("access_token".to_owned(), token);
            LocalConfig::set_option("user_info".to_owned(), user.to_string());
            LocalConfig::set_option("bk-account-session-origin".to_owned(), audience);
            LocalConfig::set_option("bk-account-session-domain".to_owned(), String::new());
            invalidate();
            Ok(json!({"current":true,"generation":generation()}))
        }
        Request::Login { generation: expected, body } => {
            if generation() != expected { return Err(CHANGED); }
            let snapshot = crate::bk_service_settings::cached_account()?;
            let previous = LocalConfig::get_option("access_token");
            let (status, data) = exchange(&snapshot, "/api/login", "", &body)?;
            let _guard = crate::bk_remote::ACCOUNT_SESSION_WRITE.lock().unwrap();
            if generation() != expected || LocalConfig::get_option("access_token") != previous
                || !snapshot.same_route(&crate::bk_service_settings::cached_account()?) {
                return Err(CHANGED);
            }
            Ok(json!({"status_code":status,"body":data,"generation":generation(),"audience":snapshot.account_origin()?}))
        }
        Request::CurrentUser => {
            let expected = generation();
            let snapshot = crate::bk_service_settings::cached_account()?;
            let token = LocalConfig::get_option("access_token");
            if !session_matches(&snapshot, &token) { return Err("Sign in again to manage team devices"); }
            let (status, data) = exchange(&snapshot, "/api/currentUser", &token, &json!({}))?;
            let _guard = crate::bk_remote::ACCOUNT_SESSION_WRITE.lock().unwrap();
            if generation() != expected || LocalConfig::get_option("access_token") != token {
                return Err(CHANGED);
            }
            if status == 200 && data.is_object() && data.get("error").is_none() {
                LocalConfig::set_option("user_info".to_owned(), public_user(&data)?.to_string());
            }
            Ok(json!({"status_code":status,"body":data,"generation":expected}))
        }
        Request::BeginLogout { audience, token, generation: expected } => {
            let snapshot = crate::bk_service_settings::cached_account()?;
            if snapshot.account_origin().as_deref() != Ok(audience.as_str()) { return Err(CHANGED); }
            let can_revoke = session_matches(&snapshot, &token);
            if !crate::bk_remote::clear_session_if_current(&token, &audience, expected) {
                return Ok(json!({"local_cleared":false,"server_revocation_confirmed":false}));
            }
            if !can_revoke {
                return Ok(json!({"local_cleared":true,"server_revocation_confirmed":false,
                    "credential_cleanup_failed":crate::bk_remote::credential_cleanup_failed()}));
            }
            let id = uuid::Uuid::new_v4().to_string();
            let results = LOGOUTS.get_or_init(Default::default);
            {
                let mut records = results.lock().unwrap();
                records.retain(|_, (at, _)| at.elapsed() < Duration::from_secs(300));
                if records.len() >= 64 { records.clear(); }
                records.insert(id.clone(), (Instant::now(), None));
            }
            let key = id.clone();
            let launched = std::thread::Builder::new().name("bk-account-logout".to_owned())
                .spawn(move || {
                    let confirmed = exchange(&snapshot, "/api/logout", &token, &json!({}))
                        .map(|(status, body)| status == 204 ||
                            (status == 200 && body.get("revoked").and_then(Value::as_bool) == Some(true)))
                        .unwrap_or(false);
                    if let Some(record) = LOGOUTS.get_or_init(Default::default).lock().unwrap().get_mut(&key) {
                        record.1 = Some(confirmed);
                    }
                });
            if launched.is_err() {
                if let Some(record) = results.lock().unwrap().get_mut(&id) { record.1 = Some(false); }
            }
            Ok(json!({"local_cleared":true,"request_id":id,"server_revocation_confirmed":false,
                "credential_cleanup_failed":crate::bk_remote::credential_cleanup_failed()}))
        }
        Request::LogoutStatus { request_id } => {
            let records = LOGOUTS.get_or_init(Default::default).lock().unwrap();
            let result = records.get(&request_id).and_then(|(_, state)| *state);
            Ok(json!({"pending":result.is_none(),"server_revocation_confirmed":result == Some(true)}))
        }
    }
}

pub fn request(raw: &str) -> String {
    let result = (|| {
        if raw.len() > 32 * 1024 { return Err(FAILED); }
        let request: Request = serde_json::from_str(raw).map_err(|_| FAILED)?;
        // A dedicated thread keeps reqwest's blocking facade outside the bridge runtime.
        std::thread::Builder::new().name("bk-account-auth".to_owned())
            .spawn(move || perform(request)).map_err(|_| FAILED)?
            .join().map_err(|_| FAILED)?
    })();
    match result {
        Ok(data) => json!({"ok":true,"data":data}).to_string(),
        Err(error) => json!({"ok":false,"error":error}).to_string(),
    }
}
