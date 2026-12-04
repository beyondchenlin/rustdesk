use hbb_common::{
    config::{self, Config, LocalConfig},
    sodiumoxide::crypto::sign,
};
use serde_derive::Deserialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::sync::{Mutex, Once};

pub const BRAND: &str = "BK Remote";
const OFFICIAL_CONFIG_KEY: &str = "5Qbwsde3unUcJBtrx9ZkvUmwFNoExHzpryHuPUdqlWM=";
const ENROLLMENT_PURPOSE: &str = "bk-remote-device-enrollment-v1";
static BRAND_INITIALIZED: Once = Once::new();
// All token/user-info writes in this process share this lock with conditional invalidation.
pub(crate) static ACCOUNT_SESSION_WRITE: Mutex<()> = Mutex::new(());
static CREDENTIAL_CLEANUP_FAILED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
pub fn credential_cleanup_failed() -> bool { CREDENTIAL_CLEANUP_FAILED.load(std::sync::atomic::Ordering::Acquire) }

pub fn set_local_option(key: String, value: String) {
    if matches!(key.as_str(), "access_token" | "user_info") {
        let _guard = ACCOUNT_SESSION_WRITE.lock().unwrap();
        if key == "access_token" && LocalConfig::get_option(&key) != value {
            CREDENTIAL_CLEANUP_FAILED.store(crate::bk_account_connection::clear_current().is_err(), std::sync::atomic::Ordering::Release);
            crate::bk_account_auth::invalidate();
            LocalConfig::set_option("bk-account-session-origin".to_owned(), String::new());
        }
        LocalConfig::set_option(key, value);
    } else {
        LocalConfig::set_option(key, value);
    }
}

pub fn connection_access_token(
    profile: crate::bk_profiles::Profile,
    api_server: &str,
    stored_token: String,
) -> String {
    if profile == crate::bk_profiles::Profile::Bk && api_server.trim().is_empty() {
        String::new()
    } else {
        stored_token
    }
}

pub fn set_account_session(token: String, user_info: String) {
    let _guard = ACCOUNT_SESSION_WRITE.lock().unwrap();
    CREDENTIAL_CLEANUP_FAILED.store(crate::bk_account_connection::clear_current().is_err(), std::sync::atomic::Ordering::Release);
    crate::bk_account_auth::invalidate();
    LocalConfig::set_option("bk-account-session-origin".to_owned(), String::new());
    LocalConfig::set_option("access_token".to_owned(), token);
    LocalConfig::set_option("user_info".to_owned(), user_info);
}

pub(crate) fn clear_session_if_current(token: &str, audience: &str, expected_generation: Option<u64>) -> bool {
    let _guard = ACCOUNT_SESSION_WRITE.lock().unwrap();
    if token.is_empty()
        || expected_generation.is_some_and(|expected| expected != crate::bk_account_auth::generation())
        || !crate::bk_profiles::is_current()
        || LocalConfig::get_option("access_token") != token
        || crate::ui_interface::get_api_server().trim_end_matches('/') != audience
    {
        return false;
    }
    CREDENTIAL_CLEANUP_FAILED.store(crate::bk_account_connection::clear_current().is_err(), std::sync::atomic::Ordering::Release);
    crate::bk_account_auth::invalidate();
    // Derive the cache key from this session's own user record. Other accounts and
    // other immutable profile namespaces are never enumerated or removed.
    if let Ok(user) = serde_json::from_str::<Value>(&LocalConfig::get_option("user_info")) {
        if let Some(user_id) = user.get("id").and_then(Value::as_u64).filter(|id| *id > 0) {
            let domain = LocalConfig::get_option("bk-account-session-domain");
            let bound_origin = LocalConfig::get_option("bk-account-session-origin");
            if !domain.is_empty() && !bound_origin.is_empty() {
                let raw = format!("{bound_origin}\0{domain}\0{user_id}");
                let suffix = crate::encode64(raw.as_bytes()).replace('+', "-").replace('/', "_");
                LocalConfig::set_option(format!("bk-remote-device-cache-v2:{suffix}"), String::new());
            }
        }
    }
    config::Ab::remove();
    config::Group::remove();
    LocalConfig::set_option("user_info".to_owned(), String::new());
    LocalConfig::set_option("access_token".to_owned(), String::new());
    LocalConfig::set_option("bk-account-session-origin".to_owned(), String::new());
    LocalConfig::set_option("bk-account-session-domain".to_owned(), String::new());
    true
}

/// Called before accepting a different manual trust environment.
pub(crate) fn reset_for_manual_trust_change() -> Result<(), &'static str> {
    let _guard = ACCOUNT_SESSION_WRITE.lock().unwrap();
    reset_account_locked()
}

pub(crate) fn reset_account_locked() -> Result<(), &'static str> {
    let cleanup = crate::bk_account_connection::clear_current();
    CREDENTIAL_CLEANUP_FAILED.store(cleanup.is_err(), std::sync::atomic::Ordering::Release);
    crate::bk_account_auth::invalidate();
    if let Ok(user) = serde_json::from_str::<Value>(&LocalConfig::get_option("user_info")) {
        if let Some(user_id) = user.get("id").and_then(Value::as_u64).filter(|id| *id > 0) {
            let origin = LocalConfig::get_option("bk-account-session-origin");
            let domain = LocalConfig::get_option("bk-account-session-domain");
            if !origin.is_empty() && !domain.is_empty() {
                let raw = format!("{origin}\0{domain}\0{user_id}");
                let suffix = crate::encode64(raw.as_bytes()).replace('+', "-").replace('/', "_");
                LocalConfig::set_option(format!("bk-remote-device-cache-v2:{suffix}"), String::new());
            }
        }
    }
    config::Ab::remove();
    config::Group::remove();
    for key in ["access_token", "user_info", "bk-account-session-origin",
        "bk-account-session-domain", "bk-service-domain-id", "bk-local-device-display"] {
        LocalConfig::set_option(key.to_owned(), String::new());
    }
    cleanup
}

pub fn initialize_brand() {
    BRAND_INITIALIZED.call_once(|| {
        let mut defaults = config::DEFAULT_SETTINGS.write().unwrap();
        for (key, value) in [
            ("approve-mode", "password"),
            ("enable-keyboard", "Y"),
            ("enable-file-transfer", "Y"),
        ] {
            defaults
                .entry(key.to_owned())
                .or_insert_with(|| value.to_owned());
        }
    });
    crate::bk_profiles::initialize_desktop();
}

/// These are public deployment values, not credentials or a configuration-signing secret.
/// This is called only after the immutable process profile and storage namespace are selected.
pub fn apply_public_server_defaults(profile: crate::bk_profiles::Profile) {
    if profile != crate::bk_profiles::Profile::Bk { return; }
    let mut defaults = config::DEFAULT_SETTINGS.write().unwrap();
    insert_public_server_defaults(&mut defaults, profile, [
        option_env!("BK_REMOTE_ID_SERVER"),
        option_env!("BK_REMOTE_SERVER_KEY"),
        option_env!("BK_REMOTE_API_SERVER"),
    ]);
    let server_pair = ["custom-rendezvous-server", "key"]
        .map(|key| defaults.get(key).cloned().unwrap_or_default());
    let account_default = defaults.get("api-server").cloned().unwrap_or_default();
    drop(defaults);
    if server_pair[0].is_empty()
        || !crate::decode64(&server_pair[1]).map(|key| key.len() == 32).unwrap_or(false)
    {
        return;
    }
    // Bulk-saved empty values otherwise hide the defaults after an upgrade.
    let mut stored = config::Config2::get();
    let pair_matches = public_pair_compatible(&stored.options, &server_pair);
    if !pair_matches {
        // Do not attach the built-in account origin to an unrelated legacy realm.
        let mut defaults=config::DEFAULT_SETTINGS.write().unwrap();
        for name in ["api-server","custom-rendezvous-server","key"] {
            defaults.remove(name);
        }
        return;
    }
    let mut changed = remove_empty_public_server_options(&mut stored.options, &server_pair);
    changed |= migrate_legacy_account_default(&mut stored.options, &server_pair, &account_default);
    if changed {
        config::Config2::set(stored);
    }
}

const PUBLIC_ACCOUNT_MIGRATED: &str = "bk-public-account-default-v1";

fn public_pair_compatible(
    options: &std::collections::HashMap<String, String>,
    pair: &[String; 2],
) -> bool {
    ["custom-rendezvous-server","key"].iter().zip(pair).all(|(name,expected)|
        options.get(*name).map_or(true,|value| value.is_empty() || value == expected))
}

fn migrate_legacy_account_default(
    options: &mut std::collections::HashMap<String, String>,
    pair: &[String; 2],
    api: &str,
) -> bool {
    if options.contains_key(PUBLIC_ACCOUNT_MIGRATED) || api.is_empty() ||
        !public_pair_compatible(options,pair) ||
        validate_configured_account_origin(api).is_err() {
        return false;
    }
    if options.get("api-server").is_some_and(String::is_empty) {
        options.remove("api-server");
    }
    options.insert(PUBLIC_ACCOUNT_MIGRATED.into(),"Y".into());
    true
}

fn remove_empty_public_server_options(
    options: &mut std::collections::HashMap<String, String>,
    server_pair: &[String; 2],
) -> bool {
    let keys = ["custom-rendezvous-server", "key"];
    // A different explicit endpoint or public key must not acquire the other half.
    if !public_pair_compatible(options, server_pair) {
        return false;
    }
    let mut changed = false;
    for key in keys {
        if options.get(key).is_some_and(String::is_empty) {
            options.remove(key);
            changed = true;
        }
    }
    changed
}

fn insert_public_server_defaults(
    defaults: &mut std::collections::HashMap<String, String>,
    profile: crate::bk_profiles::Profile,
    values: [Option<&str>; 3],
) {
    if profile != crate::bk_profiles::Profile::Bk { return; }
    for (key, value) in ["custom-rendezvous-server", "key", "api-server"].into_iter().zip(values) {
        if let Some(value) = value.map(str::trim).filter(|value| !value.is_empty()) {
            defaults.entry(key.to_owned()).or_insert_with(|| value.to_owned());
        }
    }
    defaults.entry("relay-server".to_owned()).or_insert_with(String::new);
}

pub fn verify_custom_config(data: &[u8]) -> Result<Vec<u8>, &'static str> {
    verify_config_with_key(data, option_env!("BK_REMOTE_CONFIG_PUBLIC_KEY"))
}

fn verify_config_with_key(
    data: &[u8],
    additional_key: Option<&str>,
) -> Result<Vec<u8>, &'static str> {
    for key in [Some(OFFICIAL_CONFIG_KEY), additional_key]
        .into_iter()
        .flatten()
    {
        let Ok(bytes) = crate::decode64(key) else {
            continue;
        };
        let Some(public_key) = sign::PublicKey::from_slice(&bytes) else {
            continue;
        };
        if let Ok(verified) = sign::verify(data, &public_key) {
            return Ok(verified);
        }
    }
    Err("Invalid custom client signature")
}

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    Profiles,
    ApplyBkRoutes {
        generation: u64,
        identity_server: String,
        key: String,
        old_api: String,
        old_relay: String,
        api_server: String,
        relay_server: String,
    },
    TestAccountServer { api_server: String },
    ApplyManualConfig {
        generation: u64,
        id_server: String,
        relay_server: String,
        api_server: String,
        key: String,
    },
    InspectOfflineRecovery { challenge: Value },
    PinOfflineRecoveryDomain { challenge: Value },
    SignOfflineRecovery { challenge: Value },
    SwitchProfile {
        target: String,
        generation: u64,
        #[serde(default)]
        recover: bool,
    },
    AbortProfileSwitch { transaction_id: String },
    ProfileReady,
    ClearSession {
        token: String,
        audience: String,
        generation: Option<u64>,
    },
    AccountContext,
    StoreDeviceCache { scope: crate::bk_device_cache::Scope, cache: Value },
    RememberLocalDevice { scope: crate::bk_device_cache::Scope, device_id: String },
    AcceptServiceDomain {
        audience: String,
        service_domain_id: String,
        identity_server: String,
        identity_server_key: String,
    },
    Identity,
    SignEnrollmentV2 {
        deployment_token: String,
        service_domain_id: String,
        user_id: u64,
        device_id: String,
        operation: String,
        expected_generation: u64,
        recovery_approval_id: String,
        request_id: String,
        challenge_id: String,
        signing_payload: String,
    },
    InstallDeviceSession {
        audience: String,
        service_domain_id: String,
        device: Value,
        credentials: Value,
    },
    ClearDeviceSession,
    DeviceSessionStatus,
    SignEnrollment {
        deployment_token: String,
        user_id: u64,
        recover_device_id: String,
        challenge_id: String,
        signing_payload: String,
    },
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct EnrollmentPayload {
    purpose: String,
    audience: String,
    user_id: u64,
    session_hash: String,
    token_hash: String,
    id: String,
    uuid: String,
    pk: String,
    recover_device_id: String,
    challenge_id: String,
    nonce: String,
    expires_at: u64,
}

struct EnrollmentContext<'a> {
    audience: &'a str,
    user_id: u64,
    session: &'a str,
    session_hash_override: Option<&'a str>,
    deployment_token: &'a str,
    id: &'a str,
    uuid: &'a str,
    pk: &'a str,
    recover_device_id: &'a str,
    challenge_id: &'a str,
    now: u64,
}

fn hash_hex(value: &str) -> String {
    format!("{:x}", Sha256::digest(value.as_bytes()))
}

pub fn account_origin() -> Result<String, &'static str> {
    validate_account_origin(
        Config::get_option("api-server"),
        Config::get_option("custom-rendezvous-server"),
    )
}

pub fn validate_account_origin(api: String, rendezvous: String) -> Result<String, &'static str> {
    if api.trim().is_empty() {
        return Err("Configure the account server first");
    }
    // Requests still require an active, current profile and the effective account route.
    validate_account_origin_value(&crate::get_api_server(api, rendezvous))
}

/// Validate a proposed or migrated endpoint without depending on live account state.
/// This function does not authorize account requests or change the selected profile.
pub(crate) fn validate_configured_account_origin(api: &str) -> Result<String, &'static str> {
    let origin = api.trim_end_matches('/');
    let url = url::Url::parse(origin).map_err(|_| "The account server requires a private HTTPS endpoint")?;
    if api.len() > 2048
        || api.bytes().any(|b| b <= 32 || b == 127)
        || !url.has_host()
        || url.path() != "/"
        || crate::normalize_api_server(api.to_owned()).trim_end_matches('/') != origin
    {
        return Err("The account server requires a private HTTPS endpoint");
    }
    validate_account_origin_value(origin)
}

fn validate_account_origin_value(origin: &str) -> Result<String, &'static str> {
    let origin = origin.trim_end_matches('/');
    let url = url::Url::parse(origin).map_err(|_| "Configure the account server first")?;
    let loopback = matches!(
        url.host_str(),
        Some("localhost" | "127.0.0.1" | "[::1]" | "::1")
    );
    if !url.has_host()
        || (url.scheme() != "https" && !(url.scheme() == "http" && loopback))
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
        || crate::is_public(origin)
    {
        return Err("The account server requires a private HTTPS endpoint");
    }
    Ok(origin.to_owned())
}

fn validate_enrollment(
    raw: &[u8],
    context: &EnrollmentContext<'_>,
) -> Result<EnrollmentPayload, &'static str> {
    if raw.len() > 8192
        || context.deployment_token.is_empty()
        || (context.session.is_empty() && context.session_hash_override.is_none())
    {
        return Err("Invalid enrollment challenge");
    }
    let payload: EnrollmentPayload =
        serde_json::from_slice(raw).map_err(|_| "Invalid enrollment challenge")?;
    if payload.purpose != ENROLLMENT_PURPOSE
        || payload.audience != context.audience
        || payload.user_id == 0
        || payload.user_id != context.user_id
        || payload.session_hash
            != context
                .session_hash_override
                .map(str::to_owned)
                .unwrap_or_else(|| hash_hex(context.session))
        || payload.token_hash != hash_hex(context.deployment_token)
        || payload.id != context.id
        || payload.uuid != context.uuid
        || payload.pk != context.pk
        || payload.recover_device_id != context.recover_device_id
        || payload.challenge_id != context.challenge_id
        || payload.challenge_id.len() != 64
        || !payload.challenge_id.bytes().all(|c| c.is_ascii_hexdigit())
        || payload.expires_at <= context.now
        || payload.expires_at.saturating_sub(context.now) > 185
        || crate::decode64(&payload.nonce).map_or(true, |bytes| bytes.len() != 32)
    {
        return Err("Enrollment challenge does not match this device or login");
    }
    Ok(payload)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
#[allow(dead_code)]
struct EnrollmentPayloadV2 {
    purpose: String, audience: String, service_domain_id: String,
    user_id: u64, session_hash: String, token_hash: String,
    id: String, uuid: String, pk: String, device_id: String,
    operation: String, expected_generation: u64, recovery_approval_id: String,
    request_id: String, challenge_id: String, nonce: String, expires_at: u64,
}

pub(crate) fn validate_v2_enrollment(raw: &[u8], expected: &Value, now: u64) -> Result<(), &'static str> {
    if raw.len() > 8192 { return Err("Invalid enrollment challenge"); }
    let _: EnrollmentPayloadV2 = serde_json::from_slice(raw).map_err(|_| "Invalid enrollment challenge")?;
    let payload: Value = serde_json::from_slice(raw).map_err(|_| "Invalid enrollment challenge")?;
    let expected = expected.as_object().ok_or("Invalid enrollment challenge")?;
    let object = payload.as_object().ok_or("Invalid enrollment challenge")?;
    if object.len() != expected.len() + 2
        || expected.iter().any(|(key, value)| object.get(key) != Some(value))
        || !matches!(object.get("operation").and_then(Value::as_str), Some("enroll" | "resume" | "recover" | "new_device"))
        || object.get("user_id").and_then(Value::as_u64).unwrap_or(0) == 0
        || object.get("request_id").and_then(Value::as_str).map_or(true, |id| id.len() < 16 || id.len() > 128)
        || object.get("service_domain_id").and_then(Value::as_str).map_or(true, str::is_empty)
        || object.get("expires_at").and_then(Value::as_u64).map_or(true, |expiry| expiry <= now || expiry.saturating_sub(now) > 185)
        || ["nonce", "challenge_id", "session_hash", "token_hash"].iter().any(|field|
            object.get(*field).and_then(Value::as_str).map_or(true, |value|
                value.len() != 64 || !value.bytes().all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))))
    {
        return Err("Enrollment challenge does not match this device or login");
    }
    Ok(())
}

// This reserved local bridge never persists the request or exposes the private key.
pub fn native_request(request: &str) -> String {
    #[cfg(windows)]
    if request.len() <= 16384
        && matches!(
            serde_json::from_str::<Request>(request),
            Ok(Request::Identity | Request::SignEnrollment { .. } | Request::SignEnrollmentV2 { .. }
                | Request::InstallDeviceSession { .. } | Request::ClearDeviceSession | Request::DeviceSessionStatus
                | Request::InspectOfflineRecovery { .. } | Request::PinOfflineRecoveryDomain { .. }
                | Request::SignOfflineRecovery { .. })
        )
    {
        let session = LocalConfig::get_option("access_token");
        let digest = if session.is_empty() {
            String::new()
        } else {
            hash_hex(&session)
        };
        let response = (|| -> hbb_common::ResultType<String> {
            let runtime = hbb_common::tokio::runtime::Builder::new_current_thread()
                .enable_all()
                .build()?;
            runtime.block_on(crate::ipc::bk_enrollment_request(request, &digest))
        })();
        return response.unwrap_or_else(|_| {
            json!({"ok":false,
            "error":"The native service identity is unavailable; start the service and try again"})
            .to_string()
        });
    }
    native_request_local(request, None)
}

#[cfg(windows)]
pub fn native_request_for_host(request: &str, session_hash: &str) -> String {
    if request.len() > 16384
        || !matches!(
            serde_json::from_str::<Request>(request),
            Ok(Request::Identity | Request::SignEnrollment { .. } | Request::SignEnrollmentV2 { .. }
                | Request::InstallDeviceSession { .. } | Request::ClearDeviceSession | Request::DeviceSessionStatus
                | Request::InspectOfflineRecovery { .. } | Request::PinOfflineRecoveryDomain { .. }
                | Request::SignOfflineRecovery { .. })
        )
        || (!session_hash.is_empty()
            && (session_hash.len() != 64
                || !session_hash
                    .bytes()
                    .all(|x| x.is_ascii_digit() || (b'a'..=b'f').contains(&x))))
    {
        return json!({"ok":false,"error":"Invalid enrollment request"}).to_string();
    }
    if session_hash.is_empty()
        && matches!(
            serde_json::from_str::<Request>(request),
            Ok(Request::SignEnrollment { .. } | Request::SignEnrollmentV2 { .. } | Request::InstallDeviceSession { .. })
        )
    {
        return json!({"ok":false,"error":"Sign in again to manage team devices"}).to_string();
    }
    native_request_local(
        request,
        if session_hash.is_empty() {
            None
        } else {
            Some(session_hash)
        },
    )
}

fn native_request_local(request: &str, session_hash: Option<&str>) -> String {
    let result = (|| -> Result<Value, &'static str> {
        if request.len() > 16384 {
            return Err("Invalid enrollment request");
        }
        let request: Request =
            serde_json::from_str(request).map_err(|_| "Invalid enrollment request")?;
        match &request {
            Request::Profiles => return Ok(crate::bk_profiles::status()),
            Request::ApplyBkRoutes { generation, identity_server, key, old_api, old_relay, api_server, relay_server } =>
                return crate::bk_profiles::apply_bk_routes(*generation,identity_server,key,old_api,old_relay,api_server,relay_server),
            Request::TestAccountServer { api_server } => return crate::bk_profiles::test_account_server(api_server),
            Request::ApplyManualConfig { generation, id_server, relay_server, api_server, key } =>
                return crate::bk_profiles::apply_manual_config(*generation, id_server, relay_server, api_server, key),
            Request::InspectOfflineRecovery { challenge } => return crate::bk_offline_recovery::inspect(challenge.clone()),
            Request::PinOfflineRecoveryDomain { challenge } => return crate::bk_offline_recovery::pin(challenge.clone()),
            Request::SignOfflineRecovery { challenge } => return crate::bk_offline_recovery::sign(challenge.clone()),
            Request::SwitchProfile {
                target,
                generation,
                recover,
            } => return crate::bk_profiles::request_switch(target, *generation, *recover),
            Request::AbortProfileSwitch { transaction_id } => return crate::bk_profiles::abort_mobile_switch(transaction_id),
            Request::ProfileReady => return crate::bk_profiles::confirm_mobile_startup(),
            Request::ClearSession { token, audience, generation } => {
                return Ok(json!({"cleared": clear_session_if_current(token, audience, *generation)}));
            }
            Request::InstallDeviceSession { audience, service_domain_id, device, credentials } => {
                if account_origin().as_deref() != Ok(audience.as_str())
                    || credentials.get("service_domain_id").and_then(Value::as_str) != Some(service_domain_id)
                    || device.get("id") != credentials.get("device_id")
                {
                    return Err("The device session does not match this profile");
                }
                return crate::bk_device_session::install(audience, credentials.clone());
            }
            Request::ClearDeviceSession => return crate::bk_device_session::clear(),
            Request::DeviceSessionStatus => return Ok(crate::bk_device_session::status()),
            Request::StoreDeviceCache { .. } | Request::RememberLocalDevice { .. } => {},
            Request::AccountContext => {
                let _guard = ACCOUNT_SESSION_WRITE.lock().map_err(|_| "The account or server changed")?;
                let snapshot = crate::bk_service_settings::cached_account()?;
                let audience = snapshot.account_origin()?;
                let domain = LocalConfig::get_option("bk-service-domain-id");
                let local_device = serde_json::from_str::<Value>(&LocalConfig::get_option("bk-local-device-display"))
                    .ok().filter(|value| value.get("service_domain_id").and_then(Value::as_str) == Some(domain.as_str()))
                    .and_then(|value| value.get("device_id").and_then(Value::as_str).map(str::to_owned))
                    .unwrap_or_default();
                return Ok(json!({
                    "audience": audience,
                    "identity_server": snapshot.option("custom-rendezvous-server"),
                    "identity_server_key": snapshot.option("key"),
                    "service_domain_id": domain,
                    "local_device_id": local_device,
                    "session_generation": crate::bk_account_auth::generation(),
                    "account_user_id": serde_json::from_str::<Value>(&LocalConfig::get_option("user_info"))
                        .ok().and_then(|value| value.get("id").and_then(Value::as_u64)).unwrap_or(0),
                }));
            }
            Request::AcceptServiceDomain {
                audience,
                service_domain_id,
                identity_server,
                identity_server_key,
            } => {
                let snapshot = crate::bk_service_settings::cached_account()?;
                if snapshot.account_origin().as_deref() != Ok(audience.as_str())
                    || snapshot.option("custom-rendezvous-server") != identity_server
                    || snapshot.option("key") != identity_server_key
                    || crate::decode64(identity_server_key).map_or(true, |key| key.len() != 32)
                    || service_domain_id.is_empty()
                    || service_domain_id.len() > 128
                    || !service_domain_id.bytes().all(|c| c.is_ascii_alphanumeric() || b"-_".contains(&c))
                {
                    return Err("The trusted service domain does not match this profile");
                }
                let pinned = LocalConfig::get_option("bk-service-domain-id");
                if !pinned.is_empty() && pinned != *service_domain_id {
                    return Err("The trusted service domain changed; verify the server configuration");
                }
                LocalConfig::set_option("bk-service-domain-id".to_owned(), service_domain_id.clone());
                if crate::bk_account_auth::session_matches(&snapshot, &LocalConfig::get_option("access_token")) {
                    LocalConfig::set_option("bk-account-session-domain".to_owned(), service_domain_id.clone());
                }
                return Ok(json!({"service_domain_id": service_domain_id}));
            }
            _ => {}
        }
        // These controller-only operations do not read the receiving identity.
        let request = match request {
            Request::StoreDeviceCache { scope, cache } => return crate::bk_device_cache::store(scope, cache),
            Request::RememberLocalDevice { scope, device_id } => return crate::bk_device_cache::remember_device(scope, &device_id),
            other => other,
        };
        if !crate::bk_profiles::is_current() {
            return Err("Restart is required to activate the server profile");
        }
        let audience = account_origin()?;
        let id = Config::get_id();
        if id.is_empty() {
            return Err("Wait for the device identity to be ready");
        }
        let public = if let Some(public) = Config::get_cached_pk() {
            public
        } else if let Some((mut secret, public)) = Config::get_existing_key_pair() {
            secret.fill(0);
            public
        } else {
            return Err("Wait for the device identity to be ready");
        };
        let pk = crate::encode64(&public);
        let uuid = crate::ui_interface::get_uuid();
        match request {
            Request::Profiles
            | Request::ApplyBkRoutes { .. }
            | Request::TestAccountServer { .. }
            | Request::ApplyManualConfig { .. }
            | Request::InspectOfflineRecovery { .. }
            | Request::PinOfflineRecoveryDomain { .. }
            | Request::SignOfflineRecovery { .. }
            | Request::SwitchProfile { .. }
            | Request::AbortProfileSwitch { .. }
            | Request::ProfileReady
            | Request::ClearSession { .. }
            | Request::AccountContext
            | Request::StoreDeviceCache { .. }
            | Request::RememberLocalDevice { .. }
            | Request::AcceptServiceDomain { .. }
            | Request::InstallDeviceSession { .. }
            | Request::ClearDeviceSession
            | Request::DeviceSessionStatus => Err("Invalid server profile request"),
            Request::Identity => Ok(json!({
                "id": id, "uuid": uuid, "pk": pk, "audience": audience
            })),
            Request::SignEnrollmentV2 {
                deployment_token, service_domain_id, user_id, device_id, operation,
                expected_generation, recovery_approval_id, request_id, challenge_id, signing_payload,
            } => {
                let raw = crate::decode64(signing_payload).map_err(|_| "Invalid enrollment challenge")?;
                let session = LocalConfig::get_option("access_token");
                if deployment_token.is_empty() || (session.is_empty() && session_hash.is_none()) {
                    return Err("Sign in again to manage team devices");
                }
                let expected = json!({
                    "purpose": "bk-remote-device-enrollment-v2", "audience": audience,
                    "service_domain_id": service_domain_id, "user_id": user_id,
                    "session_hash": session_hash.map(str::to_owned).unwrap_or_else(|| hash_hex(&session)),
                    "token_hash": hash_hex(&deployment_token), "id": id, "uuid": uuid, "pk": pk,
                    "device_id": device_id, "operation": operation,
                    "expected_generation": expected_generation, "recovery_approval_id": recovery_approval_id,
                    "request_id": request_id, "challenge_id": challenge_id,
                });
                validate_v2_enrollment(&raw, &expected, (hbb_common::get_time() / 1000) as u64)?;
                let Some((mut secret, current_public)) = Config::get_existing_key_pair() else {
                    return Err("The local device identity is invalid");
                };
                let secret_key = sign::SecretKey::from_slice(&secret);
                secret.fill(0);
                let secret_key = secret_key.ok_or("The local device identity is invalid")?;
                if current_public != public { return Err("The local device identity changed"); }
                let signature = sign::sign_detached(&raw, &secret_key);
                Ok(json!({"signature": crate::encode64(signature.to_bytes())}))
            }
            Request::SignEnrollment {
                deployment_token,
                user_id,
                recover_device_id,
                challenge_id,
                signing_payload,
            } => {
                let raw =
                    crate::decode64(signing_payload).map_err(|_| "Invalid enrollment challenge")?;
                let session = LocalConfig::get_option("access_token");
                let context = EnrollmentContext {
                    audience: &audience,
                    user_id,
                    session: &session,
                    session_hash_override: session_hash,
                    deployment_token: &deployment_token,
                    id: &id,
                    uuid: &uuid,
                    pk: &pk,
                    recover_device_id: &recover_device_id,
                    challenge_id: &challenge_id,
                    now: (hbb_common::get_time() / 1000) as u64,
                };
                validate_enrollment(&raw, &context)?;
                let Some((mut secret, current_public)) = Config::get_existing_key_pair() else {
                    return Err("The local device identity is invalid");
                };
                let secret_key = sign::SecretKey::from_slice(&secret);
                secret.fill(0);
                let secret_key = secret_key.ok_or("The local device identity is invalid")?;
                if current_public != public {
                    return Err("The local device identity changed");
                }
                let signature = sign::sign_detached(&raw, &secret_key);
                Ok(json!({"signature": crate::encode64(signature.to_bytes())}))
            }
        }
    })();
    match result {
        Ok(value) => json!({"ok": true, "data": value}).to_string(),
        Err(message) => json!({"ok": false, "error": message}).to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bk_connection_token_selection_requires_an_account_api() {
        let saved_token = "saved-account-token";
        for api in ["", " \t\r\n"] {
            assert!(connection_access_token(crate::bk_profiles::Profile::Bk, api, saved_token.to_owned()).is_empty());
        }
        assert_eq!(connection_access_token(crate::bk_profiles::Profile::Bk, "https://accounts.example.test", saved_token.to_owned()), saved_token);
    }

    #[test]
    fn configured_bk_and_other_profiles_keep_connection_tokens() {
        use crate::bk_profiles::Profile;
        for (profile, api) in [
            (Profile::Bk, "https://accounts.example.test"),
            (Profile::Official, ""),
            (Profile::Official, " \t\r\n"),
            (Profile::Manual, ""),
            (Profile::Manual, " \t\r\n"),
        ] {
            assert_eq!(connection_access_token(profile, api, "saved-account-token".to_owned()), "saved-account-token");
        }
    }

    #[test]
    fn public_defaults_are_bk_only_and_preserve_existing_values() {
        use crate::bk_profiles::Profile;
        let values = [Some("id.example.test"), Some("public-key"), Some("https://api.example.test")];
        for profile in [Profile::Official, Profile::Manual] {
            let mut defaults = std::collections::HashMap::new();
            insert_public_server_defaults(&mut defaults, profile, values);
            assert!(defaults.is_empty());
        }
        let mut defaults = std::collections::HashMap::new();
        defaults.insert("custom-rendezvous-server".to_owned(), "existing.example.test".to_owned());
        insert_public_server_defaults(&mut defaults, Profile::Bk, values);
        assert_eq!(defaults["custom-rendezvous-server"], "existing.example.test");
        assert_eq!(defaults["key"], "public-key");
        assert_eq!(defaults["api-server"], "https://api.example.test");
        assert_eq!(defaults["relay-server"], "");
        let mut empty = std::collections::HashMap::new();
        insert_public_server_defaults(&mut empty, Profile::Bk, [None, Some(" "), None]);
        assert!(!empty.contains_key("custom-rendezvous-server"));
        assert!(!empty.contains_key("key"));
        assert!(!empty.contains_key("api-server"));
    }

    #[test]
    fn saved_empty_server_fields_adopt_the_complete_public_defaults() {
        let pair = ["id.example.test".to_owned(), crate::encode64([7u8; 32])];
        for stored_server in ["", pair[0].as_str()] {
            let mut options = std::collections::HashMap::from([
                ("custom-rendezvous-server".to_owned(), stored_server.to_owned()),
                ("key".to_owned(), String::new()),
                ("api-server".to_owned(), String::new()),
                ("approve-mode".to_owned(), "click".to_owned()),
            ]);
            assert!(remove_empty_public_server_options(&mut options, &pair));
            let mut effective = std::collections::HashMap::from([
                ("custom-rendezvous-server".to_owned(), pair[0].clone()),
                ("key".to_owned(), pair[1].clone()),
            ]);
            effective.extend(options);
            assert_eq!(effective["custom-rendezvous-server"], pair[0]);
            assert_eq!(effective["key"], pair[1]);
            assert_eq!(effective["api-server"], "");
            assert_eq!(effective["approve-mode"], "click");
        }
    }

    #[test]
    fn configured_account_origin_is_validated_without_live_account_state() {
        for allowed in [
            "https://accounts.example.test",
            "https://accounts.example.test:8443",
            "http://localhost:21114",
        ] {
            assert!(validate_configured_account_origin(allowed).is_ok(), "{allowed}");
        }
        for rejected in [
            "",
            "http://accounts.example.test",
            "https://accounts.example.test/_admin/",
            "https://accounts.example.test/?q=1",
            "https://accounts.example.test/#fragment",
            "https://user:password@accounts.example.test",
            "https://admin.rustdesk.com",
            "https://admin.rustdesk.com.",
        ] {
            assert!(validate_configured_account_origin(rejected).is_err(), "{rejected}");
        }
        let pair = ["id.example.test".to_owned(), crate::encode64([7u8; 32])];
        let mut options = std::collections::HashMap::new();
        assert!(!migrate_legacy_account_default(
            &mut options, &pair, "https://admin.rustdesk.com"
        ));
        assert!(!options.contains_key(PUBLIC_ACCOUNT_MIGRATED));
    }

    #[test]
    fn legacy_account_default_is_adopted_once_without_overwriting_explicit_choices() {
        let pair=["id.example.test".to_owned(),crate::encode64([7u8;32])];
        let api="https://accounts.example.test";
        let mut old=std::collections::HashMap::from([("api-server".to_owned(),String::new())]);
        assert!(migrate_legacy_account_default(&mut old,&pair,api));
        assert!(!old.contains_key("api-server"));
        old.insert("api-server".into(),String::new());
        assert!(!migrate_legacy_account_default(&mut old,&pair,api));
        assert_eq!(old["api-server"],"");
        let mut custom=std::collections::HashMap::from([("api-server".to_owned(),"https://other.example.test".to_owned())]);
        assert!(migrate_legacy_account_default(&mut custom,&pair,api));
        assert_eq!(custom["api-server"],"https://other.example.test");
        let mut foreign=std::collections::HashMap::from([("custom-rendezvous-server".to_owned(),"foreign.example.test".to_owned())]);
        assert!(!migrate_legacy_account_default(&mut foreign,&pair,api));
        assert!(!foreign.contains_key(PUBLIC_ACCOUNT_MIGRATED));
    }

    #[test]
    fn explicit_server_values_never_acquire_another_public_default_pair() {
        let pair = ["id.example.test".to_owned(), crate::encode64([7u8; 32])];
        let other_key = crate::encode64([8u8; 32]);
        for (server, key) in [
            ("other.example.test", ""),
            ("", other_key.as_str()),
            (pair[0].as_str(), pair[1].as_str()),
        ] {
            let mut options = std::collections::HashMap::from([
                ("custom-rendezvous-server".to_owned(), server.to_owned()),
                ("key".to_owned(), key.to_owned()),
            ]);
            let original = options.clone();
            assert!(!remove_empty_public_server_options(&mut options, &pair));
            assert_eq!(options, original);
        }
    }

    fn context() -> EnrollmentContext<'static> {
        EnrollmentContext {
            audience: "https://accounts.example.test",
            user_id: 7,
            session: "test-session",
            session_hash_override: None,
            deployment_token: "test-deployment-token",
            id: "123456789",
            uuid: "dGVzdC11dWlk",
            pk: "test-public-key",
            recover_device_id: "",
            challenge_id: "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
            now: 1_800_000_000,
        }
    }

    fn payload(context: &EnrollmentContext<'_>) -> Value {
        json!({
            "purpose": ENROLLMENT_PURPOSE,
            "audience": context.audience,
            "user_id": context.user_id,
            "session_hash": hash_hex(context.session),
            "token_hash": hash_hex(context.deployment_token),
            "id": context.id,
            "uuid": context.uuid,
            "pk": context.pk,
            "recover_device_id": context.recover_device_id,
            "challenge_id": context.challenge_id,
            "nonce": crate::encode64([9u8; 32]),
            "expires_at": context.now + 180,
        })
    }

    #[test]
    fn enrollment_challenge_binds_device_account_and_deployment() {
        let context = context();
        let value = payload(&context);
        assert!(validate_enrollment(value.to_string().as_bytes(), &context).is_ok());
        for field in [
            "purpose",
            "audience",
            "session_hash",
            "token_hash",
            "id",
            "uuid",
            "pk",
            "recover_device_id",
            "challenge_id",
            "nonce",
        ] {
            let mut changed = value.clone();
            changed[field] = json!("wrong");
            assert!(validate_enrollment(changed.to_string().as_bytes(), &context).is_err());
        }
        let mut changed = value.clone();
        changed["user_id"] = json!(8);
        assert!(validate_enrollment(changed.to_string().as_bytes(), &context).is_err());
        for expiry in [context.now, context.now - 1, context.now + 186] {
            let mut changed = value.clone();
            changed["expires_at"] = json!(expiry);
            assert!(validate_enrollment(changed.to_string().as_bytes(), &context).is_err());
        }
    }

    #[test]
    fn enrollment_challenge_rejects_duplicate_or_unknown_fields() {
        let context = context();
        let valid = payload(&context).to_string();
        let duplicate = valid.replacen('{', "{\"purpose\":\"other\",", 1);
        assert!(validate_enrollment(duplicate.as_bytes(), &context).is_err());
        let unknown = valid.replacen('{', "{\"extra\":true,", 1);
        assert!(validate_enrollment(unknown.as_bytes(), &context).is_err());
    }


    #[test]
    fn v2_enrollment_uses_actual_hex_challenges_and_binds_generations() {
        let now = 1_800_000_000u64;
        let expected = json!({
            "purpose":"bk-remote-device-enrollment-v2", "audience":"https://accounts.example.test",
            "service_domain_id":"service-domain", "user_id":7,
            "session_hash":hash_hex("session"), "token_hash":hash_hex("deployment"),
            "id":"123456789", "uuid":"native-uuid", "pk":crate::encode64([7u8;32]),
            "device_id":"stable-device", "operation":"resume", "expected_generation":4,
            "recovery_approval_id":"", "request_id":"0123456789abcdef0123456789abcdef",
            "challenge_id":"ab".repeat(32),
        });
        let mut payload = expected.clone();
        payload["nonce"] = json!("cd".repeat(32));
        payload["expires_at"] = json!(now + 180);
        assert!(validate_v2_enrollment(payload.to_string().as_bytes(), &expected, now).is_ok());
        for field in ["service_domain_id","device_id","session_hash","token_hash","id","pk","challenge_id","operation","request_id"] {
            let mut changed = payload.clone();
            changed[field] = json!("other");
            assert!(validate_v2_enrollment(changed.to_string().as_bytes(), &expected, now).is_err());
        }
        let mut changed = payload.clone();
        changed["expected_generation"] = json!(3);
        assert!(validate_v2_enrollment(changed.to_string().as_bytes(), &expected, now).is_err());
        changed = payload.clone();
        changed["nonce"] = json!(crate::encode64([9u8;32]));
        assert!(validate_v2_enrollment(changed.to_string().as_bytes(), &expected, now).is_err());
        for expiry in [now, now + 186] {
            changed = payload.clone();
            changed["expires_at"] = json!(expiry);
            assert!(validate_v2_enrollment(changed.to_string().as_bytes(), &expected, now).is_err());
        }
        let duplicate = payload.to_string().replacen('{', "{\"operation\":\"enroll\",", 1);
        assert!(validate_v2_enrollment(duplicate.as_bytes(), &expected, now).is_err());
    }

    #[test]
    fn custom_config_requires_trusted_key_and_rejects_tampering() {
        crate::common::init_sodium();
        let (public, secret) = sign::gen_keypair();
        let signed = sign::sign(b"{\"app-name\":\"BK Remote\"}", &secret);
        let key = crate::encode64(public.0);
        assert!(verify_config_with_key(&signed, Some(&key)).is_ok());
        assert!(verify_config_with_key(&signed, None).is_err());
        let mut tampered = signed.clone();
        let last = tampered.len() - 1;
        tampered[last] ^= 1;
        assert!(verify_config_with_key(&tampered, Some(&key)).is_err());
        assert!(verify_config_with_key(&signed, Some("invalid")).is_err());
    }
}
