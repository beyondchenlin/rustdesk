//! Limited device credentials belong to the receiving native process, never the UI login.
use hbb_common::{
    config::{self, Config},
    sodiumoxide::crypto::sign,
};
use serde_derive::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    io::Read,
    sync::{
        atomic::{AtomicBool, Ordering},
        Condvar, Mutex, OnceLock,
    },
    time::{Duration, Instant},
};

const INVALID: &str = "Invalid background device session";
const CHANGED: &str = "The device identity or service domain changed";
const STORE: &str = "Background device secure storage is unavailable";
const NETWORK: &str = "The background device request failed";
const ACCESS_EXPIRED: &str = "The device access credential expired";
const ACTIVE: &str = "active-v2";
const CANDIDATE: &str = "candidate-v2";
static PERSISTENCE: Mutex<()> = Mutex::new(());
static STARTED: AtomicBool = AtomicBool::new(false);
static WAKE: OnceLock<(Mutex<bool>, Condvar)> = OnceLock::new();
static OBSERVED: Mutex<Observation> = Mutex::new(Observation::empty());

#[cfg(windows)]
struct OsLock(winapi::shared::ntdef::HANDLE);
#[cfg(windows)]
impl OsLock {
    fn acquire(kind: &str, wait_ms: u32) -> Result<Option<Self>, &'static str> {
        use winapi::um::{
            handleapi::CloseHandle,
            synchapi::{CreateMutexW, WaitForSingleObject},
        };
        let name: Vec<u16> = format!("Global\\BKRemoteDeviceV2_{}_{}\0", kind, scope())
            .encode_utf16()
            .collect();
        let handle = unsafe { CreateMutexW(std::ptr::null_mut(), 0, name.as_ptr()) };
        if handle.is_null() {
            return Err(STORE);
        }
        let result = unsafe { WaitForSingleObject(handle, wait_ms) };
        if result == 0 || result == 0x80 {
            return Ok(Some(Self(handle)));
        }
        unsafe {
            CloseHandle(handle);
        }
        if result == 0x102 {
            Ok(None)
        } else {
            Err(STORE)
        }
    }
}
#[cfg(windows)]
impl Drop for OsLock {
    fn drop(&mut self) {
        unsafe {
            winapi::um::synchapi::ReleaseMutex(self.0);
            winapi::um::handleapi::CloseHandle(self.0);
        }
    }
}

struct PersistenceLock {
    _local: std::sync::MutexGuard<'static, ()>,
    #[cfg(windows)]
    _machine: OsLock,
}
fn persistence_lock() -> Result<PersistenceLock, &'static str> {
    let local = PERSISTENCE.lock().map_err(|_| STORE)?;
    #[cfg(windows)]
    let machine = OsLock::acquire("state", 5000)?.ok_or(STORE)?;
    Ok(PersistenceLock {
        _local: local,
        #[cfg(windows)]
        _machine: machine,
    })
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Credentials {
    service_domain_id: String,
    device_id: String,
    lease_id: String,
    native_id: String,
    native_uuid: String,
    public_key: String,
    enrollment_generation: u64,
    route_version: u64,
    access_token: String,
    access_expires_at: u64,
    refresh_token: String,
    refresh_expires_at: u64,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct RouteAttempt {
    request_id: String,
    native_id: String,
    expected_route_version: u64,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Session {
    version: u8,
    revision: String,
    audience: String,
    identity_server: String,
    identity_server_key: String,
    credentials: Credentials,
    refresh_request_id: Option<String>,
    #[serde(default)]
    refresh_started_at: u64,
    route_attempt: Option<RouteAttempt>,
    blocked: bool,
}

struct Observation {
    phase: &'static str,
    error: &'static str,
    lease: String,
    accepted_at: u64,
    accepted_instant: Option<Instant>,
    refreshed_at: u64,
}

impl Observation {
    const fn empty() -> Self {
        Self {
            phase: "not_enrolled",
            error: "",
            lease: String::new(),
            accepted_at: 0,
            accepted_instant: None,
            refreshed_at: 0,
        }
    }
}

#[derive(Clone, Copy)]
struct Failure {
    code: &'static str,
    terminal: bool,
}
impl From<&'static str> for Failure {
    fn from(code: &'static str) -> Self {
        Self {
            code,
            terminal: false,
        }
    }
}
type WorkResult<T> = Result<T, Failure>;

fn now() -> u64 {
    (hbb_common::get_time().max(0) / 1000) as u64
}
fn digest(value: &str) -> String {
    format!("{:x}", Sha256::digest(value.as_bytes()))
}
fn is_hex_256(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}
fn scope() -> String {
    digest(&format!(
        "BK Remote background device session v2\0{}\0{}",
        crate::bk_profiles::current().namespace(),
        config::APP_NAME.read().unwrap().as_str()
    ))
}
fn load(slot: &str) -> Result<Option<Session>, &'static str> {
    let Some(mut bytes) = crate::bk_account_credentials::read_bytes(&scope(), &digest(slot))?
    else {
        return Ok(None);
    };
    let parsed = serde_json::from_slice::<Session>(&bytes).map_err(|_| STORE);
    bytes.fill(0);
    let value = parsed?;
    if value.version != 2 || value.revision.is_empty() {
        return Err(STORE);
    }
    Ok(Some(value))
}
fn save(slot: &str, value: &Session) -> Result<(), &'static str> {
    let mut bytes = serde_json::to_vec(value).map_err(|_| STORE)?;
    let result = crate::bk_account_credentials::write_bytes(&scope(), &digest(slot), &bytes);
    bytes.fill(0);
    result
}
fn same_revision(slot: &str, expected: &str) -> Result<bool, &'static str> {
    Ok(load(slot)?.is_some_and(|state| state.revision == expected))
}
fn replace(slot: &str, expected: &str, value: &Session) -> Result<(), &'static str> {
    let _guard = persistence_lock()?;
    if !same_revision(slot, expected)? {
        return Err(CHANGED);
    }
    save(slot, value)
}
fn erase_if_current(slot: &str, expected: &str) -> Result<(), &'static str> {
    let _guard = persistence_lock()?;
    if same_revision(slot, expected)? {
        crate::bk_account_credentials::remove(&scope(), &digest(slot))?;
    }
    Ok(())
}

fn native_identity() -> Result<(String, String, String), &'static str> {
    let id = Config::get_id_or(String::new());
    let uuid = crate::ui_interface::get_uuid();
    let public = if let Some(public) = Config::get_cached_pk() {
        public
    } else if let Some((mut secret, public)) = Config::get_existing_key_pair() {
        secret.fill(0);
        public
    } else {
        return Err(CHANGED);
    };
    if id.is_empty() || uuid.is_empty() || public.len() != 32 {
        return Err(CHANGED);
    }
    Ok((id, uuid, crate::encode64(&public)))
}

fn validate_credentials(value: &Credentials) -> Result<(), &'static str> {
    for text in [
        &value.service_domain_id,
        &value.device_id,
        &value.lease_id,
        &value.native_id,
        &value.native_uuid,
        &value.public_key,
        &value.access_token,
        &value.refresh_token,
    ] {
        if text.is_empty() || text.len() > 512 || text.bytes().any(|b| b <= 32 || b == 127) {
            return Err(INVALID);
        }
    }
    if value.enrollment_generation == 0
        || value.route_version == 0
        || value.access_expires_at == 0
        || value.refresh_expires_at <= value.access_expires_at
        || crate::decode64(&value.public_key).map_or(true, |key| key.len() != 32)
    {
        return Err(INVALID);
    }
    Ok(())
}

fn binding_is_current(state: &Session) -> bool {
    let Ok((_, native_uuid, public_key)) = native_identity() else {
        return false;
    };
    crate::bk_profiles::is_current()
        && crate::bk_profiles::current() != crate::bk_profiles::Profile::Official
        && crate::bk_remote::account_origin().as_deref() == Ok(state.audience.as_str())
        && Config::get_option("custom-rendezvous-server") == state.identity_server
        && Config::get_option("key") == state.identity_server_key
        && native_uuid == state.credentials.native_uuid
        && public_key == state.credentials.public_key
}

/// Installation stages a candidate. Only the background's successful online
/// check promotes it; a bad replacement cannot overwrite an active credential.
pub(crate) fn install(audience: &str, credentials: Value) -> Result<Value, &'static str> {
    let credentials: Credentials = serde_json::from_value(credentials).map_err(|_| INVALID)?;
    validate_credentials(&credentials)?;
    let (id, native_uuid, public_key) = native_identity()?;
    if id != credentials.native_id
        || native_uuid != credentials.native_uuid
        || public_key != credentials.public_key
        || crate::bk_remote::account_origin().as_deref() != Ok(audience)
        || !crate::bk_profiles::is_current()
        || crate::bk_profiles::current() == crate::bk_profiles::Profile::Official
    {
        return Err(CHANGED);
    }
    let state = Session {
        version: 2,
        revision: uuid::Uuid::new_v4().to_string(),
        audience: audience.into(),
        identity_server: Config::get_option("custom-rendezvous-server"),
        identity_server_key: Config::get_option("key"),
        credentials,
        refresh_request_id: None,
        refresh_started_at: 0,
        route_attempt: None,
        blocked: false,
    };
    if state.identity_server.is_empty()
        || crate::decode64(&state.identity_server_key).map_or(true, |key| key.len() != 32)
    {
        return Err(CHANGED);
    }
    {
        let _guard = persistence_lock()?;
        for slot in [ACTIVE, CANDIDATE] {
            if let Some(previous) = load(slot)? {
                if previous.credentials.service_domain_id != state.credentials.service_domain_id {
                    return Err(
                        "Clear the previous device enrollment before changing its service domain",
                    );
                }
                if previous.credentials.lease_id == state.credentials.lease_id
                    && previous.credentials.enrollment_generation
                        == state.credentials.enrollment_generation
                    && !previous.blocked
                {
                    return Ok(
                        json!({"state": if slot == ACTIVE { "already_installed" } else { "pending_validation" }, "device_id": state.credentials.device_id}),
                    );
                }
            }
        }
        save(CANDIDATE, &state)?;
    }
    wake();
    Ok(
        json!({"state":"pending_validation", "device_id":state.credentials.device_id,
        "service_running":STARTED.load(Ordering::Acquire) && receiver_ready() && background_host_ready()}),
    )
}

pub(crate) fn clear() -> Result<Value, &'static str> {
    let _guard = persistence_lock()?;
    crate::bk_account_credentials::remove(&scope(), &digest(CANDIDATE))?;
    crate::bk_account_credentials::remove(&scope(), &digest(ACTIVE))?;
    if let Ok(mut observed) = OBSERVED.lock() {
        *observed = Observation::empty();
    }
    wake();
    Ok(json!({"state":"not_enrolled"}))
}

pub(crate) fn status() -> Value {
    let state = load(ACTIVE);
    let candidate = load(CANDIDATE);
    if state.is_err() || candidate.is_err() {
        return json!({"state":"storage_unavailable"});
    }
    let state = state.ok().flatten();
    let pending = candidate.ok().flatten().is_some();
    let Ok(observed) = OBSERVED.lock() else {
        return json!({"state":"unknown"});
    };
    let enabled = receiver_ready();
    let observation_matches = state
        .as_ref()
        .is_some_and(|s| s.credentials.lease_id == observed.lease);
    let eligible = background_host_ready();
    let phase = if !enabled {
        "service_stopped"
    } else if !eligible {
        "foreground_only"
    } else if pending {
        "pending_validation"
    } else if state.as_ref().is_some_and(|s| s.blocked) {
        "authorization_required"
    } else if state.is_none() {
        "not_enrolled"
    } else if !STARTED.load(Ordering::Acquire) {
        "service_not_running"
    } else if !observation_matches {
        "unknown"
    } else {
        observed.phase
    };
    json!({"state":phase, "device_id":state.as_ref().map(|s| &s.credentials.device_id),
        "service_domain_id":state.as_ref().map(|s| &s.credentials.service_domain_id),
        "enrollment_generation":state.as_ref().map(|s| s.credentials.enrollment_generation),
        "last_accepted_at":if observation_matches { observed.accepted_at } else { 0 }, "last_refreshed_at":if observation_matches { observed.refreshed_at } else { 0 },
        "account_heartbeat_fresh": observation_matches && accepted_within(&observed, Duration::from_secs(180)),
        "error":observed.error, "service_running":STARTED.load(Ordering::Acquire) && enabled && eligible})
}

fn accepted_within(observed: &Observation, duration: Duration) -> bool {
    observed
        .accepted_instant
        .is_some_and(|instant| instant.elapsed() < duration)
}

fn background_host_ready() -> bool {
    #[cfg(windows)]
    {
        crate::is_server()
            && crate::platform::is_installed()
            && crate::platform::windows::is_root()
            && crate::platform::windows::is_service_running(crate::bk_remote::BRAND)
    }
    #[cfg(target_os = "android")]
    {
        permissions().get("service_alive").and_then(Value::as_bool) == Some(true)
    }
    #[cfg(not(any(windows, target_os = "android")))]
    {
        false
    }
}

fn permissions() -> Value {
    #[cfg(target_os = "android")]
    {
        if let Ok(raw) = scrap::android::call_main_service_get_by_name("bk_device_permissions") {
            if let Ok(value) = serde_json::from_str::<Value>(&raw) {
                if value.is_object() {
                    return value;
                }
            }
        }
        return json!({"service_alive":false,"screen_permission":"unknown","input_permission":"unknown","file_permission":"unknown"});
    }
    #[cfg(not(target_os = "android"))]
    json!({"service_alive":true,"screen_permission":"unknown","input_permission":"unknown","file_permission":"unknown"})
}

fn receiver_ready() -> bool {
    !config::option2bool("stop-service", &Config::get_option("stop-service"))
        && permissions().get("service_alive").and_then(Value::as_bool) == Some(true)
}

pub(crate) fn wake() {
    let (flag, condition) = WAKE.get_or_init(|| (Mutex::new(false), Condvar::new()));
    if let Ok(mut pending) = flag.lock() {
        *pending = true;
        condition.notify_one();
    }
}

pub(crate) fn start() {
    #[cfg(any(target_os = "windows", target_os = "android"))]
    {
        if STARTED
            .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
            .is_err()
        {
            return;
        }
        if std::thread::Builder::new()
            .name("bk-device-session".into())
            .spawn(worker)
            .is_err()
        {
            STARTED.store(false, Ordering::Release);
        }
    }
}

fn observe(phase: &'static str, error: &'static str, lease: &str, accepted: u64, refreshed: bool) {
    if let Ok(mut value) = OBSERVED.lock() {
        if !lease.is_empty() && value.lease != lease {
            value.accepted_at = 0;
            value.accepted_instant = None;
            value.refreshed_at = 0;
            value.lease = lease.into();
        }
        value.phase = phase;
        value.error = error;
        if accepted > 0 {
            value.accepted_at = accepted;
            value.accepted_instant = Some(Instant::now());
        }
        if refreshed {
            value.refreshed_at = now();
        }
    }
}

fn worker() {
    let mut failures = 0u32;
    #[cfg(windows)]
    let mut owner = None;
    loop {
        // A foreground receiver must never reserve the machine-wide background
        // owner. The real system service can start after the portable process.
        if !background_host_ready() {
            #[cfg(windows)]
            {
                owner = None;
            }
            observe("foreground_only", "", "", 0, false);
            if !wait_for_work(15) {
                break;
            }
            continue;
        }
        #[cfg(windows)]
        if owner.is_none() {
            match OsLock::acquire("worker", 0) {
                Ok(Some(lock)) => owner = Some(lock),
                result => {
                    observe(
                        "waiting_for_device_owner",
                        if result.is_err() { STORE } else { "" },
                        "",
                        0,
                        false,
                    );
                    if !wait_for_work(15) {
                        break;
                    }
                    continue;
                }
            }
        }
        let result = tick();
        failures = if result.is_err() {
            failures.saturating_add(1).min(4)
        } else {
            0
        };
        let recovery_pending = [ACTIVE, CANDIDATE].iter().any(|slot| {
            load(slot).ok().flatten().is_some_and(|state| {
                state.refresh_request_id.is_some()
                    && now().saturating_sub(state.refresh_started_at) < 300
            })
        });
        let seconds = if failures == 0 {
            60
        } else if recovery_pending {
            20 + u64::from(hbb_common::rand::random::<u8>() % 11)
        } else {
            (60u64 << failures).min(600) + u64::from(hbb_common::rand::random::<u8>() % 11)
        };
        if !wait_for_work(seconds) {
            break;
        }
    }
    STARTED.store(false, Ordering::Release);
}

fn wait_for_work(seconds: u64) -> bool {
    let (flag, condition) = WAKE.get_or_init(|| (Mutex::new(false), Condvar::new()));
    let Ok(mut pending) = flag.lock() else {
        return false;
    };
    if !*pending {
        match condition.wait_timeout(pending, Duration::from_secs(seconds)) {
            Ok((guard, _)) => pending = guard,
            Err(_) => return false,
        }
    }
    *pending = false;
    true
}

fn tick() -> Result<(), &'static str> {
    if !crate::bk_profiles::is_current() || !receiver_ready() {
        observe("service_stopped", "", "", 0, false);
        return Ok(());
    }
    if !background_host_ready() {
        observe("foreground_only", "", "", 0, false);
        return Ok(());
    }
    let mut candidate_error = None;
    if let Some(candidate) = load(CANDIDATE)? {
        match service_session(CANDIDATE, candidate.clone(), true) {
            Ok(verified) => {
                let _guard = persistence_lock()?;
                if same_revision(CANDIDATE, &verified.revision)?
                    && binding_is_current(&verified)
                    && receiver_ready()
                    && background_host_ready()
                {
                    save(ACTIVE, &verified)?;
                    crate::bk_account_credentials::remove(&scope(), &digest(CANDIDATE))?;
                }
            }
            Err(failure) => {
                if failure.terminal {
                    if let Some(current) = load(CANDIDATE)? {
                        if current.credentials.lease_id == candidate.credentials.lease_id {
                            erase_if_current(CANDIDATE, &current.revision)?;
                        }
                    }
                }
                observe("pending_validation", failure.code, "", 0, false);
                candidate_error = Some(failure.code);
            }
        }
    }
    let Some(state) = load(ACTIVE)? else {
        return candidate_error.map_or(Ok(()), Err);
    };
    if state.blocked {
        observe(
            "authorization_required",
            "Background device authorization is required",
            &state.credentials.lease_id,
            0,
            false,
        );
        return Ok(());
    }
    match service_session(ACTIVE, state.clone(), false) {
        Ok(_) => Ok(()),
        Err(failure) => {
            if failure.terminal {
                let mut blocked = load(ACTIVE)?.ok_or(CHANGED)?;
                if blocked.credentials.lease_id == state.credentials.lease_id {
                    let expected = blocked.revision.clone();
                    blocked.blocked = true;
                    blocked.revision = uuid::Uuid::new_v4().to_string();
                    replace(ACTIVE, &expected, &blocked)?;
                }
            }
            observe(
                if failure.terminal {
                    "authorization_required"
                } else {
                    "unknown"
                },
                failure.code,
                &state.credentials.lease_id,
                0,
                false,
            );
            Err(failure.code)
        }
    }
}

fn service_session(slot: &str, mut state: Session, candidate: bool) -> WorkResult<Session> {
    if !binding_is_current(&state) || !receiver_ready() || !background_host_ready() {
        return Err(CHANGED.into());
    }
    if state.refresh_request_id.is_some()
        || state.credentials.access_expires_at <= now().saturating_add(120)
    {
        state = refresh(slot, state)?;
    }
    match use_access(slot, state, candidate) {
        Err(failure) if failure.code == ACCESS_EXPIRED => {
            // Server time is authoritative. A still locally valid access token
            // may already have expired there; renew once, never retry it blindly.
            let current = load(slot)?.ok_or(CHANGED)?;
            let renewed = refresh(slot, current)?;
            use_access(slot, renewed, candidate)
        }
        result => result,
    }
}

fn use_access(slot: &str, mut state: Session, candidate: bool) -> WorkResult<Session> {
    let current_id = native_identity()?.0;
    if current_id != state.credentials.native_id || state.route_attempt.is_some() {
        state = update_route(slot, state, &current_id)?;
    }
    let already_fresh = OBSERVED
        .lock()
        .map(|v| {
            v.lease == state.credentials.lease_id && accepted_within(&v, Duration::from_secs(60))
        })
        .unwrap_or(false);
    if !candidate && already_fresh {
        return Ok(state);
    }
    let permission = permissions();
    let response = post(
        slot,
        &state,
        "presence",
        true,
        json!({
            "protocol_version":2,"service_domain_id":state.credentials.service_domain_id,"device_id":state.credentials.device_id,
            "lease_id":state.credentials.lease_id,"enrollment_generation":state.credentials.enrollment_generation,
            "hostname":"","os":std::env::consts::OS,"username":"","version":crate::VERSION,
            "screen_permission":permission.get("screen_permission").and_then(Value::as_str).unwrap_or("unknown"),
            "input_permission":permission.get("input_permission").and_then(Value::as_str).unwrap_or("unknown"),
            "file_permission":permission.get("file_permission").and_then(Value::as_str).unwrap_or("unknown")
        }),
    )?;
    if response.get("device_id").and_then(Value::as_str)
        != Some(state.credentials.device_id.as_str())
        || response
            .get("accepted_at")
            .and_then(Value::as_u64)
            .is_none()
    {
        return Err(INVALID.into());
    }
    // Freshness is measured with local receipt time; remote wall-clock skew must not extend it.
    observe("active", "", &state.credentials.lease_id, now(), false);
    Ok(state)
}

fn post(slot: &str, state: &Session, action: &str, bearer: bool, body: Value) -> WorkResult<Value> {
    if !matches!(
        action,
        "presence" | "refresh-challenges" | "refresh" | "route-challenges" | "route"
    ) {
        return Err(INVALID.into());
    }
    if !binding_is_current(state)
        || !receiver_ready()
        || !background_host_ready()
        || !same_revision(slot, &state.revision)?
    {
        return Err(CHANGED.into());
    }
    let proxy = Config::get_socks();
    crate::bk_account_transport::validate_device_route(&state.audience, proxy.is_some())?;
    let client = crate::bk_account_transport::native_client(&state.audience, &proxy)?;
    let mut request = client
        .post(format!(
            "{}/api/bk/v2/device-session/{action}",
            state.audience
        ))
        .header("X-BK-Protocol-Version", "2")
        .json(&body);
    if bearer {
        request = request.bearer_auth(&state.credentials.access_token);
    }
    let response = request.send().map_err(|_| Failure::from(NETWORK))?;
    let code = response.status().as_u16();
    if response.content_length().is_some_and(|size| size > 16384) {
        return Err(INVALID.into());
    }
    let mut bytes = Vec::new();
    response
        .take(16385)
        .read_to_end(&mut bytes)
        .map_err(|_| Failure::from(NETWORK))?;
    if bytes.len() > 16384 {
        return Err(INVALID.into());
    }
    let parsed = serde_json::from_slice::<Value>(&bytes).map_err(|_| Failure::from(INVALID));
    bytes.fill(0);
    if !binding_is_current(state)
        || !receiver_ready()
        || !background_host_ready()
        || Config::get_socks() != proxy
        || !same_revision(slot, &state.revision)?
    {
        return Err(CHANGED.into());
    }
    if !(200..300).contains(&code) {
        let error = parsed
            .as_ref()
            .ok()
            .and_then(|value| value.get("error_code"))
            .and_then(Value::as_str)
            .unwrap_or("");
        return Err(classify_failure(action, code, error));
    }
    parsed
}

fn classify_failure(action: &str, status: u16, error: &str) -> Failure {
    let refresh = matches!(action, "refresh" | "refresh-challenges");
    match error {
        "native_registration_pending" | "registry_unavailable" | "domain_unavailable" => {
            Failure::from("Waiting for trusted native registration")
        }
        "request_expired" if !refresh => Failure::from(ACCESS_EXPIRED),
        "request_expired" | "access_denied" => Failure {
            code: "Background device authorization is required",
            terminal: true,
        },
        "identity_mismatch" => Failure {
            code: CHANGED,
            terminal: true,
        },
        "version_conflict" => Failure {
            code: "The device route changed; explicit verification is required",
            terminal: true,
        },
        _ => Failure {
            code: if matches!(status, 400 | 401 | 403 | 404 | 410 | 426) {
                "Background device authorization is required"
            } else {
                NETWORK
            },
            terminal: matches!(status, 400 | 401 | 403 | 404 | 410 | 426),
        },
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
#[allow(dead_code)]
struct RefreshChallengePayload {
    purpose: String,
    audience: String,
    service_domain_id: String,
    device_id: String,
    lease_id: String,
    enrollment_generation: u64,
    request_id: String,
    refresh_token_hash: String,
    request_hash: String,
    challenge_id: String,
    nonce: String,
    expires_at: u64,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
#[allow(dead_code)]
struct RouteChallengePayload {
    purpose: String,
    audience: String,
    service_domain_id: String,
    device_id: String,
    lease_id: String,
    enrollment_generation: u64,
    request_id: String,
    expected_route_version: u64,
    native_id: String,
    public_key: String,
    request_hash: String,
    challenge_id: String,
    nonce: String,
    expires_at: u64,
}

fn validated_challenge(
    challenge: &Value,
    state: &Session,
    expected: &Value,
    purpose: &str,
    current_time: u64,
) -> Result<(String, Vec<u8>), &'static str> {
    let challenge_id = challenge
        .get("challenge_id")
        .and_then(Value::as_str)
        .ok_or(INVALID)?;
    let encoded = challenge
        .get("signing_payload")
        .and_then(Value::as_str)
        .ok_or(INVALID)?;
    if !is_hex_256(challenge_id) || encoded.len() > 12000 {
        return Err(INVALID);
    }
    let raw = crate::decode64(encoded).map_err(|_| INVALID)?;
    match purpose {
        "bk-remote-device-refresh-v2" => {
            let _: RefreshChallengePayload = serde_json::from_slice(&raw).map_err(|_| INVALID)?;
        }
        "bk-remote-device-route-v2" => {
            let _: RouteChallengePayload = serde_json::from_slice(&raw).map_err(|_| INVALID)?;
        }
        _ => return Err(INVALID),
    }
    let payload: Value = serde_json::from_slice(&raw).map_err(|_| INVALID)?;
    if raw.len() > 8192
        || payload.get("purpose").and_then(Value::as_str) != Some(purpose)
        || payload.get("audience").and_then(Value::as_str) != Some(state.audience.as_str())
        || payload.get("challenge_id").and_then(Value::as_str) != Some(challenge_id)
        || payload.get("expires_at") != challenge.get("expires_at")
        || payload
            .get("expires_at")
            .and_then(Value::as_u64)
            .map_or(true, |expires| {
                expires <= current_time || expires.saturating_sub(current_time) > 185
            })
        || payload
            .get("nonce")
            .and_then(Value::as_str)
            .map_or(true, |nonce| !is_hex_256(nonce))
        || payload
            .get("request_hash")
            .and_then(Value::as_str)
            .map_or(true, |hash| !is_hex_256(hash))
    {
        return Err(INVALID);
    }
    for (name, value) in expected.as_object().ok_or(INVALID)? {
        if name == "protocol_version" || name == "refresh_token" {
            continue;
        }
        if payload.get(name) != Some(value) {
            return Err(INVALID);
        }
    }
    if let Some(token) = expected.get("refresh_token").and_then(Value::as_str) {
        if payload.get("refresh_token_hash").and_then(Value::as_str) != Some(digest(token).as_str())
        {
            return Err(INVALID);
        }
    }
    if purpose == "bk-remote-device-route-v2"
        && payload.get("public_key").and_then(Value::as_str)
            != Some(state.credentials.public_key.as_str())
    {
        return Err(INVALID);
    }
    let common = [
        "purpose",
        "audience",
        "service_domain_id",
        "device_id",
        "lease_id",
        "enrollment_generation",
        "request_id",
        "request_hash",
        "challenge_id",
        "nonce",
        "expires_at",
    ];
    let extra: &[&str] = match purpose {
        "bk-remote-device-refresh-v2" => &["refresh_token_hash"],
        "bk-remote-device-route-v2" => &["expected_route_version", "native_id", "public_key"],
        _ => return Err(INVALID),
    };
    let fields = payload.as_object().ok_or(INVALID)?;
    if fields.len() != common.len() + extra.len()
        || fields
            .keys()
            .any(|key| !common.contains(&key.as_str()) && !extra.contains(&key.as_str()))
    {
        return Err(INVALID);
    }
    Ok((challenge_id.to_owned(), raw))
}

fn signing_payload(
    challenge: &Value,
    state: &Session,
    expected: &Value,
    purpose: &str,
) -> Result<(String, String), &'static str> {
    let (challenge_id, raw) = validated_challenge(challenge, state, expected, purpose, now())?;
    if !binding_is_current(state) || !receiver_ready() || !background_host_ready() {
        return Err(CHANGED);
    }
    let Some((mut secret, public)) = Config::get_existing_key_pair() else {
        return Err(CHANGED);
    };
    let result = sign_proof(
        challenge_id,
        raw,
        &state.credentials.public_key,
        &secret,
        &public,
    );
    secret.fill(0);
    result
}

fn sign_proof(
    challenge_id: String,
    raw: Vec<u8>,
    expected_public: &str,
    secret: &[u8],
    public: &[u8],
) -> Result<(String, String), &'static str> {
    let secret_key = sign::SecretKey::from_slice(&secret);
    let secret_key = secret_key.ok_or(CHANGED)?;
    if crate::encode64(public) != expected_public {
        return Err(CHANGED);
    }
    Ok((
        challenge_id,
        crate::encode64(sign::sign_detached(&raw, &secret_key).to_bytes()),
    ))
}

fn remember_refresh_submission(state: &mut Session, current_time: u64) {
    // Challenge fetches may have failed for hours before the first real commit.
    // Recovery timing starts at the latest possible submission, not ID creation.
    state.refresh_started_at = current_time;
    state.revision = uuid::Uuid::new_v4().to_string();
}

fn refresh(slot: &str, mut state: Session) -> WorkResult<Session> {
    if state.refresh_request_id.is_none() {
        let expected = state.revision.clone();
        state.refresh_request_id = Some(uuid::Uuid::new_v4().to_string());
        state.refresh_started_at = now();
        state.revision = uuid::Uuid::new_v4().to_string();
        replace(slot, &expected, &state)?;
    }
    let mut request = json!({"protocol_version":2,"service_domain_id":state.credentials.service_domain_id,
        "device_id":state.credentials.device_id,"lease_id":state.credentials.lease_id,
        "enrollment_generation":state.credentials.enrollment_generation,"request_id":state.refresh_request_id,
        "refresh_token":state.credentials.refresh_token});
    let challenge = post(slot, &state, "refresh-challenges", false, request.clone())?;
    let (challenge_id, signature) =
        signing_payload(&challenge, &state, &request, "bk-remote-device-refresh-v2")?;
    request["challenge_id"] = json!(challenge_id);
    request["signature"] = json!(signature);
    let expected = state.revision.clone();
    remember_refresh_submission(&mut state, now());
    replace(slot, &expected, &state)?;
    let response = post(slot, &state, "refresh", false, request)?;
    let credentials: Credentials =
        serde_json::from_value(response).map_err(|_| Failure::from(INVALID))?;
    validate_credentials(&credentials)?;
    validate_refresh_continuity(&state.credentials, &credentials)?;
    let expected = state.revision.clone();
    // A lost route response is recovered by the same idempotent route request,
    // or by a fresh authenticated renewal proving that exact change committed.
    if state.route_attempt.as_ref().is_some_and(|attempt| {
        credentials.native_id == attempt.native_id
            && credentials.route_version > attempt.expected_route_version
    }) {
        state.route_attempt = None;
    }
    state.credentials = credentials;
    state.refresh_request_id = None;
    state.refresh_started_at = 0;
    state.revision = uuid::Uuid::new_v4().to_string();
    replace(slot, &expected, &state)?;
    observe("active", "", &state.credentials.lease_id, 0, true);
    Ok(state)
}

#[cfg(test)]
pub(crate) fn sign_refresh_fixture(
    challenge: &Value,
    audience: &str,
    credentials: Value,
    request: &Value,
    secret: &[u8],
    public: &[u8],
    current_time: u64,
) -> Result<(String, String), &'static str> {
    let credentials: Credentials = serde_json::from_value(credentials).map_err(|_| INVALID)?;
    validate_credentials(&credentials)?;
    let state = Session {
        version: 2,
        revision: "fixture".into(),
        audience: audience.into(),
        identity_server: String::new(),
        identity_server_key: String::new(),
        credentials,
        refresh_request_id: None,
        refresh_started_at: 0,
        route_attempt: None,
        blocked: false,
    };
    let (id, raw) = validated_challenge(
        challenge,
        &state,
        request,
        "bk-remote-device-refresh-v2",
        current_time,
    )?;
    sign_proof(id, raw, &state.credentials.public_key, secret, public)
}

#[cfg(test)]
pub(crate) fn validate_renewal_fixture(
    previous: Value,
    current: Value,
) -> Result<(), &'static str> {
    let previous: Credentials = serde_json::from_value(previous).map_err(|_| INVALID)?;
    let current: Credentials = serde_json::from_value(current).map_err(|_| INVALID)?;
    validate_credentials(&previous)?;
    validate_credentials(&current)?;
    validate_refresh_continuity(&previous, &current)
}

fn validate_refresh_continuity(
    previous: &Credentials,
    current: &Credentials,
) -> Result<(), &'static str> {
    if current.service_domain_id != previous.service_domain_id
        || current.device_id != previous.device_id
        || current.lease_id != previous.lease_id
        || current.native_uuid != previous.native_uuid
        || current.public_key != previous.public_key
        || current.enrollment_generation != previous.enrollment_generation
        || current.route_version < previous.route_version
        || (current.route_version == previous.route_version
            && current.native_id != previous.native_id)
    {
        return Err(CHANGED);
    }
    Ok(())
}

fn update_route(slot: &str, mut state: Session, native_id: &str) -> WorkResult<Session> {
    if state.route_attempt.is_none() {
        let expected = state.revision.clone();
        state.route_attempt = Some(RouteAttempt {
            request_id: uuid::Uuid::new_v4().to_string(),
            native_id: native_id.into(),
            expected_route_version: state.credentials.route_version,
        });
        state.revision = uuid::Uuid::new_v4().to_string();
        replace(slot, &expected, &state)?;
    }
    let attempt = state.route_attempt.as_ref().ok_or(INVALID)?;
    if attempt.native_id != native_id {
        return Err(Failure {
            code: CHANGED,
            terminal: true,
        });
    }
    let mut request = json!({"protocol_version":2,"service_domain_id":state.credentials.service_domain_id,
        "device_id":state.credentials.device_id,"lease_id":state.credentials.lease_id,
        "enrollment_generation":state.credentials.enrollment_generation,"request_id":attempt.request_id,
        "expected_route_version":attempt.expected_route_version,"native_id":attempt.native_id});
    let challenge = post(slot, &state, "route-challenges", true, request.clone())?;
    let (challenge_id, signature) =
        signing_payload(&challenge, &state, &request, "bk-remote-device-route-v2")?;
    request["challenge_id"] = json!(challenge_id);
    request["signature"] = json!(signature);
    let response = post(slot, &state, "route", true, request)?;
    if response.get("device_id").and_then(Value::as_str)
        != Some(state.credentials.device_id.as_str())
        || response.get("native_id").and_then(Value::as_str) != Some(native_id)
        || response
            .get("enrollment_generation")
            .and_then(Value::as_u64)
            != Some(state.credentials.enrollment_generation)
    {
        return Err(INVALID.into());
    }
    let version = response
        .get("route_version")
        .and_then(Value::as_u64)
        .ok_or(INVALID)?;
    if version <= attempt.expected_route_version || native_identity()?.0 != native_id {
        return Err(CHANGED.into());
    }
    let expected = state.revision.clone();
    state.credentials.native_id = native_id.into();
    state.credentials.route_version = version;
    state.route_attempt = None;
    state.revision = uuid::Uuid::new_v4().to_string();
    replace(slot, &expected, &state)?;
    Ok(state)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn credentials() -> Credentials {
        Credentials {
            service_domain_id: "test-domain".into(),
            device_id: "stable-device".into(),
            lease_id: "limited-lease".into(),
            native_id: "910101".into(),
            native_uuid: "test-instance".into(),
            public_key: crate::encode64([7u8; 32]),
            enrollment_generation: 3,
            route_version: 4,
            access_token: "synthetic-access".into(),
            access_expires_at: 900,
            refresh_token: "synthetic-refresh".into(),
            refresh_expires_at: 2_592_000,
        }
    }
    #[test]
    fn device_session_rejects_unbounded_or_ambiguous_credentials() {
        let valid = credentials();
        assert!(validate_credentials(&valid).is_ok());
        let mut invalid = valid.clone();
        invalid.access_token = "token\nheader".into();
        assert!(validate_credentials(&invalid).is_err());
        invalid = valid.clone();
        invalid.public_key = crate::encode64([0u8; 31]);
        assert!(validate_credentials(&invalid).is_err());
        invalid = valid.clone();
        invalid.enrollment_generation = 0;
        assert!(validate_credentials(&invalid).is_err());
        invalid = valid;
        invalid.refresh_expires_at = invalid.access_expires_at;
        assert!(validate_credentials(&invalid).is_err());
    }
    #[test]
    fn refreshed_credentials_cannot_change_identity_or_roll_back_route() {
        let original = credentials();
        let mut renewed = original.clone();
        renewed.access_token = "new-synthetic-access".into();
        renewed.refresh_token = "new-synthetic-refresh".into();
        renewed.route_version += 1;
        renewed.native_id = "910202".into();
        assert!(validate_refresh_continuity(&original, &renewed).is_ok());
        for field in [
            "service_domain_id",
            "device_id",
            "lease_id",
            "native_uuid",
            "public_key",
        ] {
            let mut changed = serde_json::to_value(&renewed).unwrap();
            changed[field] = json!("different");
            assert!(validate_refresh_continuity(
                &original,
                &serde_json::from_value(changed).unwrap()
            )
            .is_err());
        }
        renewed.enrollment_generation += 1;
        assert!(validate_refresh_continuity(&original, &renewed).is_err());
        renewed.enrollment_generation = original.enrollment_generation;
        renewed.route_version = original.route_version - 1;
        assert!(validate_refresh_continuity(&original, &renewed).is_err());
        renewed.route_version = original.route_version;
        assert!(validate_refresh_continuity(&original, &renewed).is_err());
    }
    #[test]
    fn expiry_and_pending_registration_have_distinct_recovery_rules() {
        assert!(!classify_failure("route-challenges", 409, "native_registration_pending").terminal);
        assert_eq!(
            classify_failure("presence", 409, "request_expired").code,
            ACCESS_EXPIRED
        );
        assert_eq!(
            classify_failure("route", 409, "request_expired").code,
            ACCESS_EXPIRED
        );
        assert!(classify_failure("refresh", 409, "request_expired").terminal);
        assert!(classify_failure("refresh-challenges", 403, "access_denied").terminal);
        assert!(classify_failure("route-challenges", 403, "identity_mismatch").terminal);
        assert!(classify_failure("route", 409, "version_conflict").terminal);
        assert!(!classify_failure("refresh", 503, "domain_unavailable").terminal);
        assert!(!classify_failure("presence", 429, "rate_limited").terminal);
    }
    #[test]
    fn renewal_proof_is_bound_to_exact_device_and_rotation_context() {
        let state = Session {
            version: 2,
            revision: "fixture-revision".into(),
            audience: "https://account.example.test".into(),
            identity_server: "identity.example.test".into(),
            identity_server_key: crate::encode64([9u8; 32]),
            credentials: credentials(),
            refresh_request_id: Some("fixture-request-id".into()),
            refresh_started_at: 1000,
            route_attempt: None,
            blocked: false,
        };
        let expected = json!({"protocol_version":2,"service_domain_id":state.credentials.service_domain_id,
            "device_id":state.credentials.device_id,"lease_id":state.credentials.lease_id,
            "enrollment_generation":state.credentials.enrollment_generation,"request_id":"fixture-request-id",
            "refresh_token":state.credentials.refresh_token});
        let payload = json!({"purpose":"bk-remote-device-refresh-v2","audience":state.audience,
            "service_domain_id":state.credentials.service_domain_id,"device_id":state.credentials.device_id,
            "lease_id":state.credentials.lease_id,"enrollment_generation":state.credentials.enrollment_generation,
            "request_id":"fixture-request-id","refresh_token_hash":digest(&state.credentials.refresh_token),
            "request_hash":digest("synthetic-request"),"challenge_id":"a".repeat(64),"nonce":"b".repeat(64),"expires_at":1180});
        let challenge = |payload: &Value| json!({"challenge_id":"a".repeat(64),"expires_at":1180,"signing_payload":crate::encode64(serde_json::to_vec(payload).unwrap())});
        let valid = challenge(&payload);
        let proof = validated_challenge(
            &valid,
            &state,
            &expected,
            "bk-remote-device-refresh-v2",
            1000,
        )
        .unwrap();
        assert_eq!(proof.1, serde_json::to_vec(&payload).unwrap());
        for name in [
            "audience",
            "service_domain_id",
            "device_id",
            "lease_id",
            "request_id",
            "refresh_token_hash",
            "purpose",
            "challenge_id",
        ] {
            let mut changed = payload.clone();
            changed[name] = json!("different");
            assert!(validated_challenge(
                &challenge(&changed),
                &state,
                &expected,
                "bk-remote-device-refresh-v2",
                1000
            )
            .is_err());
        }
        let mut changed = payload.clone();
        changed["enrollment_generation"] = json!(4);
        assert!(validated_challenge(
            &challenge(&changed),
            &state,
            &expected,
            "bk-remote-device-refresh-v2",
            1000
        )
        .is_err());
        changed = payload.clone();
        changed["extra_authority"] = json!("unexpected");
        assert!(validated_challenge(
            &challenge(&changed),
            &state,
            &expected,
            "bk-remote-device-refresh-v2",
            1000
        )
        .is_err());
        for nonce in [crate::encode64([8u8; 32]), "B".repeat(64), "b".repeat(62)] {
            let mut changed = payload.clone();
            changed["nonce"] = json!(nonce);
            assert!(validated_challenge(
                &challenge(&changed),
                &state,
                &expected,
                "bk-remote-device-refresh-v2",
                1000
            )
            .is_err());
        }
        let original = serde_json::to_string(&payload).unwrap();
        let duplicate = format!("{{\"request_id\":\"different\",{}", &original[1..]);
        let mut duplicate_challenge = valid.clone();
        duplicate_challenge["signing_payload"] = json!(crate::encode64(duplicate.as_bytes()));
        assert!(validated_challenge(
            &duplicate_challenge,
            &state,
            &expected,
            "bk-remote-device-refresh-v2",
            1000
        )
        .is_err());
        assert!(validated_challenge(
            &valid,
            &state,
            &expected,
            "bk-remote-device-refresh-v2",
            1180
        )
        .is_err());
        assert!(validated_challenge(
            &valid,
            &state,
            &expected,
            "bk-remote-device-refresh-v2",
            900
        )
        .is_err());
    }
    #[test]
    fn recovery_retry_clock_starts_when_a_rotation_can_actually_commit() {
        let mut state = Session {
            version: 2,
            revision: "before-network-recovery".into(),
            audience: "https://account.example.test".into(),
            identity_server: String::new(),
            identity_server_key: String::new(),
            credentials: credentials(),
            refresh_request_id: Some("same-persisted-request".into()),
            refresh_started_at: 100,
            route_attempt: None,
            blocked: false,
        };
        let token = state.credentials.refresh_token.clone();
        // Challenge retrieval was unavailable for more than five minutes. The
        // first possible server commit now needs the full recovery opportunity.
        remember_refresh_submission(&mut state, 1000);
        assert_eq!(state.refresh_started_at, 1000);
        assert_eq!(
            state.refresh_request_id.as_deref(),
            Some("same-persisted-request")
        );
        assert_eq!(state.credentials.refresh_token, token);
        assert_ne!(state.revision, "before-network-recovery");
        remember_refresh_submission(&mut state, 1030);
        assert_eq!(
            state.refresh_request_id.as_deref(),
            Some("same-persisted-request")
        );
        assert_eq!(state.credentials.refresh_token, token);
    }
    #[test]
    fn wall_clock_rollback_cannot_keep_an_old_heartbeat_fresh() {
        let mut observed = Observation::empty();
        observed.accepted_at = now() + 86_400;
        observed.accepted_instant = Some(Instant::now() - Duration::from_secs(181));
        assert!(!accepted_within(&observed, Duration::from_secs(180)));
        assert!(!accepted_within(&observed, Duration::from_secs(60)));
        observed.accepted_instant = Some(Instant::now());
        assert!(accepted_within(&observed, Duration::from_secs(60)));
    }
}
