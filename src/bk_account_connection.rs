//! Account-origin sessions require fresh authorization and an authenticated native peer.
use crate::bk_account_credentials::{self as credentials, SavedPassword};
use hbb_common::{config::LocalConfig, sodiumoxide::base64, tokio, ResultType};
use serde_derive::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    sync::{
        atomic::{AtomicBool, AtomicU64, Ordering},
        Arc, Mutex, OnceLock, Weak,
    },
    time::{Duration, Instant},
};

const PREFIX: &str = "bk-account-v1:";
const REJECTED: &str = "Account connection must be verified again";
const IDENTITY_CHANGED: &str = "The target device identity changed";
const ROUTE_CHANGED: &str = "The target route changed; reconnect from My Devices";
const SESSION_CHANGED: &str = "The account or server changed";
const TIMEOUT: &str = "Account connection network wait exceeded the limit";
const BUSY: &str = "An account connection to this device is already in progress";
static EPOCH: AtomicU64 = AtomicU64::new(0);
static VAULT_CHANGES: Mutex<()> = Mutex::new(());
static REGISTRY: OnceLock<Mutex<HashMap<String, Weak<Attempt>>>> = OnceLock::new();
static PENDING: OnceLock<Mutex<HashMap<String, Arc<Attempt>>>> = OnceLock::new();
static CANCELED: OnceLock<Mutex<HashMap<String, Instant>>> = OnceLock::new();

fn registry() -> &'static Mutex<HashMap<String, Weak<Attempt>>> {
    REGISTRY.get_or_init(Default::default)
}
fn pending() -> &'static Mutex<HashMap<String, Arc<Attempt>>> {
    PENDING.get_or_init(Default::default)
}
fn canceled() -> &'static Mutex<HashMap<String, Instant>> {
    CANCELED.get_or_init(Default::default)
}
fn digest(value: &[u8]) -> String {
    format!("{:x}", Sha256::digest(value))
}

#[derive(Clone, Deserialize, Serialize, PartialEq, Eq)]
pub struct Resolution {
    pub protocol_version: u32,
    pub service_domain_id: String,
    pub user_id: u64,
    pub device_id: String,
    pub native_id: String,
    pub public_key: String,
    pub enrollment_generation: u64,
    pub authorization_generation: u64,
    pub route_version: u64,
    pub context_id: String,
    pub server_time: i64,
    pub expires_at: i64,
    pub identity_server: String,
}

impl Resolution {
    fn same_target(&self, other: &Self) -> bool {
        self.protocol_version == other.protocol_version
            && self.service_domain_id == other.service_domain_id
            && self.user_id == other.user_id
            && self.device_id == other.device_id
            && self.native_id == other.native_id
            && self.public_key == other.public_key
            && self.enrollment_generation == other.enrollment_generation
            && self.authorization_generation == other.authorization_generation
            && self.route_version == other.route_version
            && self.identity_server == other.identity_server
    }

    fn key(&self) -> Result<Vec<u8>, &'static str> {
        let key = base64::decode(&self.public_key, base64::Variant::Original)
            .map_err(|_| IDENTITY_CHANGED)?;
        if key.len() != 32 {
            return Err(IDENTITY_CHANGED);
        }
        Ok(key)
    }

    fn binding(&self) -> String {
        digest(
            json!([
                self.service_domain_id,
                self.user_id,
                self.device_id,
                self.public_key,
                self.enrollment_generation,
                self.authorization_generation
            ])
            .to_string()
            .as_bytes(),
        )
    }

    fn valid(&self, domain: &str, device: &str, server: &str) -> Result<(), &'static str> {
        if self.protocol_version != 2
            || self.service_domain_id != domain
            || self.device_id != device
            || self.user_id == 0
            || self.enrollment_generation == 0
            || self.authorization_generation == 0
            || self.route_version == 0
            || self.context_id.is_empty()
            || self.context_id.len() > 128
            || self.native_id.is_empty()
            || self.native_id.len() > 64
            || !self
                .native_id
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
            || self.identity_server != server
            || self.expires_at <= self.server_time
            || self.expires_at - self.server_time > 30
        {
            return Err(REJECTED);
        }
        self.key().map(|_| ())
    }
}

#[derive(Default)]
struct WaitBudget {
    route: Duration,
    route_since: Option<Instant>,
    native: Duration,
    native_since: Option<Instant>,
    manual: bool,
}

impl WaitBudget {
    fn native_remaining(&self) -> Result<Duration, &'static str> {
        self.native_remaining_at(Instant::now())
    }
    fn native_remaining_at(&self, now: Instant) -> Result<Duration, &'static str> {
        let active = self
            .native_since
            .map_or(Duration::ZERO, |since| now.saturating_duration_since(since));
        let left = Duration::from_secs(30)
            .checked_sub(self.native + active)
            .ok_or(TIMEOUT)?;
        if left.is_zero() {
            return Err(TIMEOUT);
        }
        Ok(left)
    }
    fn route_remaining(&self) -> Result<Duration, &'static str> {
        let active = self
            .route_since
            .map_or(Duration::ZERO, |since| since.elapsed());
        let left = Duration::from_secs(10)
            .checked_sub(self.route + active)
            .ok_or(TIMEOUT)?;
        if left.is_zero() {
            return Err(TIMEOUT);
        }
        Ok(left)
    }
    fn settle_native(&mut self) {
        self.settle_native_at(Instant::now());
    }
    fn settle_native_at(&mut self, now: Instant) {
        if let Some(since) = self.native_since.take() {
            self.native += now.saturating_duration_since(since);
        }
    }
}

struct State {
    resolution: Option<Resolution>,
    actual_key: Option<Vec<u8>>,
    wait: WaitBudget,
    waiting_on: &'static str,
}

pub struct Attempt {
    request_id: String,
    domain: String,
    device: String,
    scope: String,
    token_hash: String,
    vault_generation: String,
    profile: crate::bk_service_settings::Snapshot,
    epoch: u64,
    created: Instant,
    canceled: AtomicBool,
    authenticated: AtomicBool,
    authorizing: AtomicBool,
    state: Mutex<State>,
}

impl Attempt {
    fn current(&self) -> Result<(), &'static str> {
        if self.canceled.load(Ordering::Acquire)
            || self.epoch != EPOCH.load(Ordering::Acquire)
            || canceled().lock().unwrap().contains_key(&self.request_id)
            || digest(LocalConfig::get_option("access_token").as_bytes()) != self.token_hash
            || LocalConfig::get_option("bk-service-domain-id") != self.domain
            || LocalConfig::get_option("bk-account-session-domain") != self.domain
            || LocalConfig::get_option(&vault_generation_key(&self.scope)) != self.vault_generation
        {
            return Err(SESSION_CHANGED);
        }
        let now = crate::bk_service_settings::cached_account()?;
        if !self.profile.same_route(&now)
            || current_scope(&now)? != self.scope
            || !crate::bk_account_auth::session_matches(
                &now,
                &LocalConfig::get_option("access_token"),
            )
        {
            return Err(SESSION_CHANGED);
        }
        Ok(())
    }

    pub fn native_budget(&self) -> Result<Duration, &'static str> {
        self.current()?;
        self.state.lock().unwrap().wait.native_remaining()
    }

    fn route_budget(&self) -> Result<Duration, &'static str> {
        self.current()?;
        self.state.lock().unwrap().wait.route_remaining()
    }

    fn charge_route(&self, elapsed: Duration) -> Result<(), &'static str> {
        {
            let mut state = self.state.lock().unwrap();
            state.wait.route_since = None;
            state.wait.route += elapsed;
        }
        self.route_budget().map(|_| ())
    }

    pub fn begin_native(&self) -> Result<(), &'static str> {
        self.current()?;
        let mut state = self.state.lock().unwrap();
        state.wait.native_remaining()?;
        state.wait.manual = false;
        state.waiting_on = "";
        state.wait.native_since.get_or_insert_with(Instant::now);
        Ok(())
    }

    pub fn pause_native(&self) -> Result<(), &'static str> {
        self.state.lock().unwrap().wait.settle_native();
        self.native_budget().map(|_| ())
    }

    pub fn wait_for_user(&self) {
        let mut state = self.state.lock().unwrap();
        state.wait.settle_native();
        state.wait.manual = true;
        state.waiting_on = "local_input";
    }

    pub fn wait_for_approval(&self) {
        self.wait_for_user();
        self.state.lock().unwrap().waiting_on = "target_approval";
    }

    pub fn is_authenticating(&self) -> bool {
        !self.authenticated.load(Ordering::Acquire)
    }

    pub fn is_waiting_for_user(&self) -> bool {
        !self.authenticated.load(Ordering::Acquire) && self.state.lock().unwrap().wait.manual
    }

    pub fn pending_network_wait(&self) -> Result<Option<Duration>, &'static str> {
        self.current()?;
        if self.authenticated.load(Ordering::Acquire) {
            return Ok(None);
        }
        let state = self.state.lock().unwrap();
        if state.wait.manual {
            Ok(None)
        } else {
            state.wait.native_remaining().map(Some)
        }
    }

    pub fn ensure_current(&self) -> Result<(), &'static str> {
        self.current()
    }

    pub(crate) fn cancel(&self) {
        self.canceled.store(true, Ordering::Release);
    }

    fn resolution(&self) -> Result<Resolution, &'static str> {
        self.current()?;
        self.state
            .lock()
            .unwrap()
            .resolution
            .clone()
            .ok_or(REJECTED)
    }

    pub fn verify_peer(&self, secured: bool, key: Option<&[u8]>) -> Result<(), &'static str> {
        let expected = self.resolution()?.key()?;
        if validate_native_peer(&expected, secured, key).is_err() {
            self.cancel();
            return Err(IDENTITY_CHANGED);
        }
        let mut state = self.state.lock().unwrap();
        state.actual_key = Some(expected);
        drop(state);
        self.begin_native()
    }

    fn verified(&self) -> Result<Resolution, &'static str> {
        let expected = self.resolution()?;
        if self.state.lock().unwrap().actual_key.as_deref() != Some(expected.key()?.as_slice()) {
            return Err(IDENTITY_CHANGED);
        }
        Ok(expected)
    }

    fn call(&self, path: &str, context: Option<&str>) -> Result<Resolution, &'static str> {
        self.route_budget()?;
        let started = Instant::now();
        let audience = self.profile.account_origin()?;
        self.state.lock().unwrap().wait.route_since = Some(started);
        let mut body =
            json!({"protocol_version":2, "service_domain_id":self.domain, "device_id":self.device});
        if let Some(context) = context {
            body["context_id"] = json!(context);
        }
        let raw = crate::bk_account_transport::request(
            &json!({
                "audience":audience, "token":LocalConfig::get_option("access_token"),
                "method":"POST", "path":path, "body":body.to_string(),
            })
            .to_string(),
        );
        self.charge_route(started.elapsed())?;
        self.current()?;
        let response: Value = serde_json::from_str(&raw).map_err(|_| REJECTED)?;
        if response.get("ok").and_then(Value::as_bool) != Some(true) {
            return Err(REJECTED);
        }
        let data = response.get("data").ok_or(REJECTED)?;
        let status = data
            .get("status_code")
            .and_then(Value::as_u64)
            .ok_or(REJECTED)?;
        if status != 200 {
            return Err(REJECTED);
        }
        let body: Value =
            serde_json::from_str(data.get("body").and_then(Value::as_str).ok_or(REJECTED)?)
                .map_err(|_| REJECTED)?;
        let resolution: Resolution =
            serde_json::from_value(body.get("data").cloned().unwrap_or(body))
                .map_err(|_| REJECTED)?;
        let user: Value = serde_json::from_str(&LocalConfig::get_option("user_info"))
            .map_err(|_| SESSION_CHANGED)?;
        if user.get("id").and_then(Value::as_u64) != Some(resolution.user_id) {
            return Err(SESSION_CHANGED);
        }
        resolution.valid(
            &self.domain,
            &self.device,
            self.profile.option("custom-rendezvous-server"),
        )?;
        if started.elapsed()
            >= Duration::from_secs((resolution.expires_at - resolution.server_time) as u64)
        {
            return Err(REJECTED);
        }
        Ok(resolution)
    }

    fn authorize_blocking(&self) -> Result<(), &'static str> {
        let original = self.verified()?;
        let fresh = self.call("/api/bk/v2/devices/resolve", None)?;
        if !original.same_target(&fresh) {
            if original.binding() != fresh.binding() {
                self.forget_password()?;
                return Err(IDENTITY_CHANGED);
            }
            return Err(ROUTE_CHANGED);
        }
        let authorized = self.call("/api/bk/v2/devices/authorize", Some(&fresh.context_id))?;
        if !fresh.same_target(&authorized) || fresh.context_id != authorized.context_id {
            return Err(REJECTED);
        }
        self.verified()?;
        Ok(())
    }

    pub async fn authorize(self: Arc<Self>) -> ResultType<()> {
        if self
            .authorizing
            .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
            .is_err()
        {
            return Err(hbb_common::anyhow::anyhow!(BUSY));
        }
        struct AuthorizationTurn<'a>(&'a AtomicBool);
        impl Drop for AuthorizationTurn<'_> {
            fn drop(&mut self) {
                self.0.store(false, Ordering::Release);
            }
        }
        let _turn = AuthorizationTurn(&self.authorizing);
        {
            let mut state = self.state.lock().unwrap();
            state.wait.manual = false;
            state.waiting_on = "";
        }
        self.pause_native()
            .map_err(hbb_common::anyhow::Error::msg)?;
        let budget = self
            .route_budget()
            .map_err(hbb_common::anyhow::Error::msg)?;
        let worker = self.clone();
        let result = tokio::time::timeout(
            budget,
            tokio::task::spawn_blocking(move || worker.authorize_blocking()),
        )
        .await;
        match result {
            Ok(Ok(Ok(()))) => self.current().map_err(hbb_common::anyhow::Error::msg),
            _ => {
                self.cancel();
                Err(hbb_common::anyhow::anyhow!(REJECTED))
            }
        }
    }

    pub fn saved_password(&self, salt: &str) -> Result<Option<Vec<u8>>, &'static str> {
        let expected = self.verified()?;
        if LocalConfig::get_option(&self.reauthentication_key()) == "Y" {
            return Ok(None);
        }
        let key = digest(self.device.as_bytes());
        let Some(mut saved) = credentials::read(&self.scope, &key)? else {
            return Ok(None);
        };
        if saved.binding != shortcut_binding(&expected, &self.vault_generation)
            || saved.salt != salt
        {
            saved.password.fill(0);
            credentials::remove(&self.scope, &key)?;
            return Ok(None);
        }
        self.current()?;
        Ok(Some(saved.password))
    }

    pub fn save_password(
        &self,
        salt: &str,
        password: &[u8],
        remember: bool,
    ) -> Result<(), &'static str> {
        let _vault = VAULT_CHANGES.lock().unwrap();
        let expected = self.verified()?;
        let key = digest(self.device.as_bytes());
        if !remember {
            LocalConfig::set_option(self.reauthentication_key(), "Y".to_owned());
            return credentials::remove(&self.scope, &key);
        }
        if password.is_empty() {
            return Ok(());
        }
        if password.len() != 32 || salt.len() > 256 {
            return Err(REJECTED);
        }
        let mut saved = SavedPassword {
            binding: shortcut_binding(&expected, &self.vault_generation),
            salt: salt.to_owned(),
            password: password.to_vec(),
        };
        let result = credentials::write(&self.scope, &key, &saved);
        saved.password.fill(0);
        if self.current().is_err() {
            credentials::remove(&self.scope, &key)?;
            return Err(SESSION_CHANGED);
        }
        if result.is_ok() {
            LocalConfig::set_option(self.reauthentication_key(), String::new());
        }
        result
    }

    pub fn mark_authenticated(&self) -> Result<(), &'static str> {
        self.pause_native()?;
        self.authenticated.store(true, Ordering::Release);
        Ok(())
    }

    pub fn fork_login_method(&self) -> String {
        let denied = format!("{PREFIX}unavailable");
        if !self.authenticated.load(Ordering::Acquire) {
            return denied;
        }
        let Ok(resolution) = self.verified() else {
            return denied;
        };
        let id = uuid::Uuid::new_v4().to_string();
        let fork = Arc::new(Attempt {
            request_id: id.clone(),
            domain: self.domain.clone(),
            device: self.device.clone(),
            scope: self.scope.clone(),
            token_hash: self.token_hash.clone(),
            vault_generation: self.vault_generation.clone(),
            profile: self.profile.clone(),
            epoch: self.epoch,
            created: Instant::now(),
            canceled: AtomicBool::new(false),
            authenticated: AtomicBool::new(false),
            authorizing: AtomicBool::new(false),
            state: Mutex::new(State {
                resolution: Some(resolution),
                actual_key: None,
                wait: WaitBudget::default(),
                waiting_on: "",
            }),
        });
        let mut pending = pending().lock().unwrap();
        pending.retain(|_, old| {
            old.created.elapsed() < Duration::from_secs(30) && !old.canceled.load(Ordering::Acquire)
        });
        if pending.len() >= 128 {
            return denied;
        }
        registry()
            .lock()
            .unwrap()
            .insert(id.clone(), Arc::downgrade(&fork));
        pending.insert(id.clone(), fork);
        format!("{PREFIX}{id}")
    }

    fn reauthentication_key(&self) -> String {
        format!(
            "bk-account-needs-auth:{}:{}",
            self.scope,
            digest(self.device.as_bytes())
        )
    }

    pub fn forget_password(&self) -> Result<(), &'static str> {
        let _vault = VAULT_CHANGES.lock().unwrap();
        LocalConfig::set_option(self.reauthentication_key(), "Y".to_owned());
        credentials::remove(&self.scope, &digest(self.device.as_bytes()))
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    op: String,
    request_id: Option<String>,
    service_domain_id: Option<String>,
    device_id: Option<String>,
}

fn current_scope(profile: &crate::bk_service_settings::Snapshot) -> Result<String, &'static str> {
    scope_for_origin(&profile.account_origin()?)
}

fn scope_for_origin(origin: &str) -> Result<String, &'static str> {
    let user: Value =
        serde_json::from_str(&LocalConfig::get_option("user_info")).map_err(|_| SESSION_CHANGED)?;
    let user_id = user
        .get("id")
        .and_then(Value::as_u64)
        .filter(|id| *id > 0)
        .ok_or(SESSION_CHANGED)?;
    let domain = LocalConfig::get_option("bk-account-session-domain");
    if domain.is_empty() || domain.len() > 128 || origin.is_empty() {
        return Err(SESSION_CHANGED);
    }
    Ok(principal_scope(
        hbb_common::config::APP_NAME.read().unwrap().as_str(),
        origin,
        &domain,
        user_id,
    ))
}

fn principal_scope(namespace: &str, origin: &str, domain: &str, user_id: u64) -> String {
    digest(
        json!([
            "BK Remote account password v2",
            namespace,
            origin,
            domain,
            user_id
        ])
        .to_string()
        .as_bytes(),
    )
}

fn vault_generation_key(scope: &str) -> String {
    format!("bk-account-vault-generation:{scope}")
}

fn shortcut_binding(resolution: &Resolution, generation: &str) -> String {
    digest(
        json!([resolution.binding(), generation])
            .to_string()
            .as_bytes(),
    )
}

fn prepare(request: Request) -> Result<Value, &'static str> {
    let domain = request.service_domain_id.ok_or(REJECTED)?;
    let device = request.device_id.ok_or(REJECTED)?;
    if domain.is_empty()
        || domain.len() > 128
        || device.is_empty()
        || device.len() > 128
        || LocalConfig::get_option("bk-service-domain-id") != domain
    {
        return Err(REJECTED);
    }
    let id = request
        .request_id
        .unwrap_or_else(|| uuid::Uuid::new_v4().to_string());
    uuid::Uuid::parse_str(&id).map_err(|_| REJECTED)?;
    {
        let mut canceled = canceled().lock().unwrap();
        canceled.retain(|_, when| when.elapsed() < Duration::from_secs(60));
        if canceled.contains_key(&id) {
            return Err(REJECTED);
        }
    }
    let attempt = {
        // A login commit must not split the user/vault scope from its token and epoch.
        // Release this lock before registry updates or any network operation.
        let _session = crate::bk_remote::ACCOUNT_SESSION_WRITE
            .lock()
            .map_err(|_| SESSION_CHANGED)?;
        let profile = crate::bk_service_settings::cached_account()?;
        let scope = current_scope(&profile)?;
        let token = LocalConfig::get_option("access_token");
        if token.is_empty() {
            return Err(SESSION_CHANGED);
        }
        Arc::new(Attempt {
            request_id: id.clone(),
            domain,
            device,
            vault_generation: LocalConfig::get_option(&vault_generation_key(&scope)),
            scope,
            token_hash: digest(token.as_bytes()),
            profile,
            epoch: EPOCH.load(Ordering::Acquire),
            created: Instant::now(),
            canceled: AtomicBool::new(false),
            authenticated: AtomicBool::new(false),
            authorizing: AtomicBool::new(false),
            state: Mutex::new(State {
                resolution: None,
                actual_key: None,
                wait: WaitBudget::default(),
                waiting_on: "",
            }),
        })
    };
    {
        pending().lock().unwrap().retain(|_, old| {
            old.created.elapsed() < Duration::from_secs(30) && !old.canceled.load(Ordering::Acquire)
        });
        let mut registry = registry().lock().unwrap();
        registry.retain(|_, value| value.strong_count() > 0);
        if registry.contains_key(&id)
            || registry.values().filter_map(Weak::upgrade).any(|old| {
                !old.canceled.load(Ordering::Acquire)
                    && old.scope == attempt.scope
                    && old.device == attempt.device
            })
        {
            return Err(BUSY);
        }
        registry.insert(id.clone(), Arc::downgrade(&attempt));
    }
    let resolved = attempt.call("/api/bk/v2/devices/resolve", None)?;
    let native_id = resolved.native_id.clone();
    attempt.state.lock().unwrap().resolution = Some(resolved);
    attempt.current()?;
    let mut pending = pending().lock().unwrap();
    pending.retain(|_, old| {
        old.created.elapsed() < Duration::from_secs(30) && !old.canceled.load(Ordering::Acquire)
    });
    pending.insert(id.clone(), attempt);
    Ok(json!({"native_id":native_id, "login_method":format!("{PREFIX}{id}"), "request_id":id}))
}

/// An invalid account marker stays restricted; it must never become a manual session.
pub fn claim(method: &str, native_id: &str) -> Option<Arc<Attempt>> {
    if !method.starts_with("bk-account") {
        return None;
    }
    if let Some(id) = method.strip_prefix(PREFIX) {
        if let Some(attempt) = pending().lock().unwrap().remove(id) {
            if attempt.created.elapsed() < Duration::from_secs(30)
                && attempt
                    .resolution()
                    .is_ok_and(|value| value.native_id == native_id)
            {
                return Some(attempt);
            }
            attempt.cancel();
            return Some(attempt);
        }
    }
    Some(Arc::new(Attempt {
        request_id: String::new(),
        domain: String::new(),
        device: String::new(),
        scope: String::new(),
        token_hash: String::new(),
        vault_generation: String::new(),
        profile: crate::bk_service_settings::Snapshot {
            profile: String::new(),
            options: HashMap::new(),
            socks: None,
        },
        epoch: 0,
        created: Instant::now(),
        canceled: AtomicBool::new(true),
        authenticated: AtomicBool::new(false),
        authorizing: AtomicBool::new(false),
        state: Mutex::new(State {
            resolution: None,
            actual_key: None,
            wait: WaitBudget::default(),
            waiting_on: "",
        }),
    }))
}

pub(crate) fn validate_native_peer(
    expected: &[u8],
    secured: bool,
    actual: Option<&[u8]>,
) -> Result<(), &'static str> {
    if expected.len() != 32 || !secured || actual != Some(expected) {
        return Err(IDENTITY_CHANGED);
    }
    Ok(())
}

/// The second factor is sent through the generic native message path.
pub async fn authorize_message(
    lc: &Arc<std::sync::RwLock<crate::client::LoginConfigHandler>>,
    message: &base::message_proto::Message,
) -> ResultType<()> {
    let account = lc.read().unwrap().bk_account.clone();
    if let Some(account) = account {
        if matches!(
            message.union.as_ref(),
            Some(base::message_proto::message::Union::Auth2fa(_))
                | Some(base::message_proto::message::Union::LoginRequest(_))
        ) {
            account.clone().authorize().await?;
            account
                .begin_native()
                .map_err(hbb_common::anyhow::Error::msg)?;
        }
        account
            .ensure_current()
            .map_err(hbb_common::anyhow::Error::msg)?;
    }
    Ok(())
}

fn close_account_sessions(request_id: Option<&str>) {
    #[cfg(feature = "flutter")]
    for session in crate::flutter::sessions::get_sessions() {
        let account = session.lc.read().unwrap().bk_account.clone();
        if let Some(account) = account {
            if request_id.map_or(true, |id| id == account.request_id) {
                session.close();
            }
        }
    }
}

pub fn clear_current() -> Result<(), &'static str> {
    EPOCH.fetch_add(1, Ordering::AcqRel);
    for attempt in registry()
        .lock()
        .unwrap()
        .values()
        .filter_map(Weak::upgrade)
    {
        attempt.cancel();
    }
    pending().lock().unwrap().clear();
    close_account_sessions(None);
    let origin = LocalConfig::get_option("bk-account-session-origin");
    if origin.is_empty() {
        return Ok(());
    }
    let scope = scope_for_origin(&origin)?;
    let _vault = VAULT_CHANGES.lock().unwrap();
    // Advance consent before deletion; a temporary OS store failure cannot restore old shortcuts.
    LocalConfig::set_option(
        vault_generation_key(&scope),
        uuid::Uuid::new_v4().to_string(),
    );
    credentials::clear(&scope)
}

pub fn request(raw: &str) -> String {
    let result = (|| {
        if raw.len() > 4096 {
            return Err(REJECTED);
        }
        let request: Request = serde_json::from_str(raw).map_err(|_| REJECTED)?;
        match request.op.as_str() {
            "prepare" => prepare(request),
            "status" => {
                let id = request.request_id.ok_or(REJECTED)?;
                uuid::Uuid::parse_str(&id).map_err(|_| REJECTED)?;
                let attempt = registry()
                    .lock()
                    .unwrap()
                    .get(&id)
                    .and_then(Weak::upgrade)
                    .ok_or(REJECTED)?;
                if attempt.current().is_err() {
                    return Ok(json!({"phase":"canceled"}));
                }
                let state = attempt.state.lock().unwrap();
                let phase = if attempt.authenticated.load(Ordering::Acquire) {
                    "authenticated"
                } else if state.wait.manual {
                    state.waiting_on
                } else if state.wait.native_since.is_some() {
                    "native_network"
                } else {
                    "account_authorization"
                };
                Ok(json!({"phase":phase,
                    "remaining_route_ms":state.wait.route_remaining().unwrap_or_default().as_millis(),
                    "remaining_native_ms":state.wait.native_remaining().unwrap_or_default().as_millis()}))
            }
            "cancel" => {
                let id = request.request_id.ok_or(REJECTED)?;
                uuid::Uuid::parse_str(&id).map_err(|_| REJECTED)?;
                {
                    let mut canceled = canceled().lock().unwrap();
                    canceled.retain(|_, when| when.elapsed() < Duration::from_secs(60));
                    if canceled.len() >= 1024 {
                        EPOCH.fetch_add(1, Ordering::AcqRel);
                        canceled.clear();
                    }
                    canceled.insert(id.clone(), Instant::now());
                }
                if let Some(attempt) = registry().lock().unwrap().get(&id).and_then(Weak::upgrade) {
                    attempt.cancel();
                }
                pending().lock().unwrap().remove(&id);
                close_account_sessions(Some(&id));
                Ok(json!({}))
            }
            "clear" => {
                clear_current()?;
                Ok(json!({}))
            }
            _ => Err(REJECTED),
        }
    })();
    match result {
        Ok(value) => json!({"ok":true,"data":value}).to_string(),
        Err(error) => json!({"ok":false,"error":error}).to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn resolution() -> Resolution {
        Resolution {
            protocol_version: 2,
            service_domain_id: "domain".into(),
            user_id: 7,
            device_id: "stable".into(),
            native_id: "123456789".into(),
            public_key: base64::encode([1; 32], base64::Variant::Original),
            enrollment_generation: 1,
            authorization_generation: 1,
            route_version: 1,
            context_id: "context".into(),
            server_time: 100,
            expires_at: 130,
            identity_server: "id.example:21116".into(),
        }
    }

    #[test]
    fn credential_binding_survives_only_route_changes() {
        let original = resolution();
        let mut changed = original.clone();
        changed.native_id = "987654321".into();
        changed.route_version += 1;
        assert_eq!(original.binding(), changed.binding());
        assert!(!original.same_target(&changed));
        for field in 0..5 {
            let mut changed = original.clone();
            match field {
                0 => changed.authorization_generation += 1,
                1 => changed.enrollment_generation += 1,
                2 => changed.public_key = base64::encode([2; 32], base64::Variant::Original),
                3 => changed.user_id += 1,
                _ => changed.service_domain_id = "different".into(),
            }
            assert_ne!(original.binding(), changed.binding());
        }
    }

    #[test]
    fn account_rename_retains_logout_scope_and_other_principals_stay_separate() {
        let old_user = LocalConfig::get_option("user_info");
        let old_domain = LocalConfig::get_option("bk-account-session-domain");
        LocalConfig::set_option("bk-account-session-domain".into(), "fixture-domain".into());
        LocalConfig::set_option(
            "user_info".into(),
            json!({"id":7,"name":"before"}).to_string(),
        );
        let original = scope_for_origin("https://fixture.example.test").unwrap();
        LocalConfig::set_option(
            "user_info".into(),
            json!({"id":7,"name":"after"}).to_string(),
        );
        assert_eq!(
            original,
            scope_for_origin("https://fixture.example.test").unwrap()
        );
        assert_ne!(
            original,
            scope_for_origin("https://different.example.test").unwrap()
        );
        LocalConfig::set_option(
            "user_info".into(),
            json!({"id":8,"name":"before"}).to_string(),
        );
        assert_ne!(
            original,
            scope_for_origin("https://fixture.example.test").unwrap()
        );
        LocalConfig::set_option("user_info".into(), json!({"name":"before"}).to_string());
        assert!(scope_for_origin("https://fixture.example.test").is_err());
        LocalConfig::set_option("user_info".into(), old_user);
        LocalConfig::set_option("bk-account-session-domain".into(), old_domain);
    }

    #[test]
    fn account_shortcuts_never_cross_profile_or_test_namespaces() {
        let original = principal_scope("BK Remote", "https://fixture.invalid", "fixed-domain", 7);
        for namespace in [
            "BK Remote Manual",
            "BK Remote Public",
            "RustDeskV2Test-isolated",
        ] {
            assert_ne!(
                original,
                principal_scope(namespace, "https://fixture.invalid", "fixed-domain", 7)
            );
        }
        assert_eq!(
            original,
            principal_scope("BK Remote", "https://fixture.invalid", "fixed-domain", 7)
        );
    }

    #[test]
    fn logout_generation_invalidates_an_undeleted_shortcut() {
        let target = resolution();
        assert_ne!(
            shortcut_binding(&target, "before"),
            shortcut_binding(&target, "after")
        );
        let mut route = target.clone();
        route.native_id = "987654321".into();
        route.route_version += 1;
        assert_eq!(
            shortcut_binding(&target, "same"),
            shortcut_binding(&route, "same")
        );
    }

    #[test]
    fn resolution_rejects_cross_domain_invalid_identity_and_expired_context() {
        let expected = resolution();
        assert!(expected
            .valid("domain", "stable", "id.example:21116")
            .is_ok());
        for field in 0..5 {
            let mut changed = expected.clone();
            match field {
                0 => changed.service_domain_id = "another".into(),
                1 => changed.public_key = "invalid".into(),
                2 => changed.native_id = "127.0.0.1:21118".into(),
                3 => changed.expires_at = changed.server_time,
                _ => changed.authorization_generation = 0,
            }
            assert!(changed
                .valid("domain", "stable", "id.example:21116")
                .is_err());
        }
    }

    #[test]
    fn human_wait_and_retry_keep_the_original_network_allowance() {
        let start = Instant::now();
        let mut wait = WaitBudget {
            route: Duration::from_secs(2),
            route_since: None,
            native: Duration::from_secs(5),
            native_since: Some(start),
            manual: false,
        };
        wait.settle_native_at(start + Duration::from_secs(3));
        wait.manual = true;
        assert_eq!(
            wait.native_remaining_at(start + Duration::from_secs(300)),
            Ok(Duration::from_secs(22))
        );
        assert_eq!(wait.route_remaining(), Ok(Duration::from_secs(8)));
        wait.manual = false;
        wait.native_since = Some(start + Duration::from_secs(300));
        assert_eq!(
            wait.native_remaining_at(start + Duration::from_secs(301)),
            Ok(Duration::from_secs(21))
        );
        assert!(wait
            .native_remaining_at(start + Duration::from_secs(322))
            .is_err());
        wait.route = Duration::from_secs(10);
        assert!(wait.route_remaining().is_err());
    }

    #[test]
    fn missing_ticket_cannot_downgrade_into_manual_connection() {
        assert!(claim("", "123456789").is_none());
        let rejected = claim("bk-account-v1:missing", "123456789").unwrap();
        assert!(rejected.native_budget().is_err());
        assert!(claim("bk-account-v9:unknown", "123456789")
            .unwrap()
            .native_budget()
            .is_err());
    }
}

#[cfg(all(test, windows))]
#[path = "bk_account_interop_tests.rs"]
mod interop_tests;
