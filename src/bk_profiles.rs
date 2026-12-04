//! Process-scoped server profiles. Never reload the upstream lazy configuration in place.
//! Only the non-secret selection record is shared. Each profile owns its native configuration,
//! keys, account tokens, peer credentials, address books and local UI cache.
use hbb_common::config::{self, Config};
use serde_derive::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    path::{Path, PathBuf},
    sync::OnceLock,
};

#[cfg(windows)]
#[path = "bk_profiles_windows.rs"]
mod windows;

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum Profile {
    Bk,
    Official,
    Manual,
}

impl Profile {
    pub fn id(self) -> &'static str {
        match self {
            Self::Bk => "bk",
            Self::Official => "official",
            Self::Manual => "manual",
        }
    }
    pub fn namespace(self) -> &'static str {
        // Preserve existing BK data in place. Never import the upstream RustDesk namespace.
        match self {
            Self::Bk => "BK Remote",
            Self::Official => "BK Remote Public",
            Self::Manual => "BK Remote Manual",
        }
    }
    fn parse(value: &str) -> Result<Self, &'static str> {
        match value {
            "bk" => Ok(Self::Bk),
            "official" => Ok(Self::Official),
            "manual" => Ok(Self::Manual),
            _ => Err("Invalid server profile"),
        }
    }
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum Phase {
    Stable,
    Testing,
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct Selection {
    version: u8,
    active: Profile,
    previous: Option<Profile>,
    generation: u64,
    phase: Phase,
    attempted: bool,
    result: String,
    #[serde(default)]
    receiver_stopped: Option<bool>,
    #[serde(default)]
    service_was_running: Option<bool>,
    #[serde(default)]
    transaction_id: Option<String>,
}

impl Default for Selection {
    fn default() -> Self {
        Self {
            version: 1,
            active: Profile::Bk,
            previous: None,
            generation: 0,
            phase: Phase::Stable,
            attempted: false,
            result: "unchanged".into(),
            receiver_stopped: None,
            service_was_running: None,
            transaction_id: None,
        }
    }
}

impl Selection {
    fn decode(raw: &str) -> Result<Self, &'static str> {
        if raw.len() > 2048 {
            return Err("Server profile selection is invalid");
        }
        let value: Self =
            serde_json::from_str(raw).map_err(|_| "Server profile selection is invalid")?;
        if value.version != 1
            || (value.phase == Phase::Testing && value.previous.is_none())
            || !matches!(
                value.result.as_str(),
                "unchanged" | "pending" | "completed" | "rolled_back"
            )
            || (value.phase == Phase::Stable && value.attempted)
        {
            return Err("Server profile selection is invalid");
        }
        Ok(value)
    }
    fn begin(&self, target: Profile) -> Result<Self, &'static str> {
        if self.phase != Phase::Stable {
            return Err("A server profile switch requires recovery");
        }
        Ok(Self {
            version: 1,
            active: target,
            previous: Some(self.active),
            generation: self
                .generation
                .checked_add(1)
                .ok_or("Server profile generation is exhausted")?,
            phase: Phase::Testing,
            attempted: false,
            result: "pending".into(),
            receiver_stopped: self.receiver_stopped,
            service_was_running: self.service_was_running,
            transaction_id: Some(uuid::Uuid::new_v4().to_string()),
        })
    }
    fn restore_after_failure(&self, original: &Self) -> Result<Self, &'static str> {
        let mut restored = original.clone();
        restored.generation = self.generation.checked_add(1)
            .ok_or("Server profile generation is exhausted")?;
        restored.result = if original.phase == Phase::Stable { "rolled_back" } else { "pending" }.into();
        Ok(restored)
    }
    fn abort_from(&self, original: &Self, transaction_id: &str) -> Result<Self, &'static str> {
        if transaction_id.is_empty() || self.transaction_id.as_deref() != Some(transaction_id)
            || self.phase != Phase::Testing || self.attempted
            || self.previous != Some(original.active)
            || original.generation.checked_add(1) != Some(self.generation) {
            return Err("The server profile transaction changed; abort was refused");
        }
        Ok(original.committed())
    }
    fn committed(&self) -> Self {
        let mut value = self.clone();
        value.phase = Phase::Stable;
        value.attempted = false;
        value.transaction_id = None;
        value.result = "completed".into();
        value
    }
    fn rolled_back(&self) -> Result<Self, &'static str> {
        Ok(Self {
            version: 1,
            active: self
                .previous
                .ok_or("No previous server profile is available")?,
            previous: None,
            generation: self
                .generation
                .checked_add(1)
                .ok_or("Server profile generation is exhausted")?,
            phase: Phase::Stable,
            attempted: false,
            result: "rolled_back".into(),
            receiver_stopped: self.receiver_stopped,
            service_was_running: self.service_was_running,
            transaction_id: None,
        })
    }
}

struct Runtime {
    selection: Selection,
    base: Option<PathBuf>,
    error: Option<&'static str>,
}
static RUNTIME: OnceLock<Runtime> = OnceLock::new();
static PROFILE_INIT: std::sync::Mutex<()> = std::sync::Mutex::new(());
#[cfg(test)]
static ISOLATED_FIXTURE: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

#[cfg(test)]
pub(crate) fn initialize_isolated_fixture() -> Result<(), &'static str> {
    initialize_isolated_profile(Profile::Bk)
}
#[cfg(test)]
pub(crate) fn initialize_isolated_manual_fixture() -> Result<(), &'static str> {
    initialize_isolated_profile(Profile::Manual)?;
    crate::bk_manual_trust::initialize();
    Ok(())
}
#[cfg(test)]
fn initialize_isolated_profile(profile: Profile) -> Result<(), &'static str> {
    let _guard = PROFILE_INIT.lock().map_err(|_| "Fixture profile lock failed")?;
    if !config::APP_NAME.read().map_err(|_| "Fixture namespace is unavailable")?.starts_with("RustDeskV2Test") {
        return Err("An isolated test application namespace is required");
    }
    if RUNTIME.get().is_some() {
        return if ISOLATED_FIXTURE.load(std::sync::atomic::Ordering::Acquire) && current() == profile { Ok(()) }
            else { Err("A real profile is already initialized") };
    }
    RUNTIME.set(Runtime { selection: Selection { active: profile, ..Default::default() }, base: None, error: None })
        .map_err(|_| "The fixture profile is already initialized")?;
    ISOLATED_FIXTURE.store(true, std::sync::atomic::Ordering::Release);
    Ok(())
}

fn set_runtime(selection: Selection, base: Option<PathBuf>, error: Option<&'static str>) {
    let namespace = selection.active.namespace().to_owned();
    let app_dir = base
        .as_ref()
        .map(|root| profile_dir(root, selection.active));
    if RUNTIME
        .set(Runtime {
            selection,
            base,
            error,
        })
        .is_ok()
    {
        *config::APP_NAME.write().unwrap() = namespace;
        if let Some(path) = app_dir {
            *config::APP_DIR.write().unwrap() = path.to_string_lossy().into_owned();
        }
        if error.is_none() {
            crate::bk_remote::apply_public_server_defaults(current());
            apply_receiver_intent();
            crate::bk_manual_trust::initialize();
        }
        if error.is_none() && current() != Profile::Bk && Config::get_id_or(String::new()).is_empty() {
            // Upstream desktop IDs derive from the MAC address. A fresh independent profile
            // must not replace another profile's device mapping on the same rendezvous server.
            use hbb_common::rand::{self, Rng};
            let range = if current() == Profile::Official {
                1_000_000_000_u32..1_500_000_000_u32
            } else {
                1_500_000_000_u32..2_000_000_000_u32
            };
            Config::set_id(&rand::thread_rng().gen_range(range).to_string());
        }
        #[cfg(windows)]
        windows::start_generation_watch();
    }
}

fn apply_receiver_intent() {
    let Some(selection) = RUNTIME.get().map(|runtime| &runtime.selection) else { return };
    let Some(stopped) = selection.receiver_stopped else { return };
    let generation = selection.generation.to_string();
    // Apply the captured intent once per switch, never on every ordinary restart.
    if Config::get_option("bk-receiver-intent-generation") != generation {
        Config::set_option("stop-service".into(), if stopped { "Y" } else { "" }.into());
        Config::set_option("bk-receiver-intent-generation".into(), generation);
    }
}

fn profile_dir(base: &Path, profile: Profile) -> PathBuf {
    // BK's existing directory is retained; the other two profiles start empty.
    match profile {
        Profile::Bk => base.to_owned(),
        _ => base.join("bk-profiles").join(profile.id()),
    }
}

pub fn initialize_desktop() {
    let _guard = PROFILE_INIT.lock().unwrap();
    #[cfg(windows)]
    if RUNTIME.get().is_none() {
        match windows::read_selection() {
            Ok(selection) => set_runtime(selection, None, None),
            Err(error) => set_runtime(Selection::default(), None, Some(error)),
        }
    }
    #[cfg(not(any(windows, target_os = "android", target_os = "ios")))]
    if RUNTIME.get().is_none() {
        set_runtime(Selection::default(), None, None);
    }
}

#[cfg(any(target_os = "android", target_os = "ios"))]
fn read_mobile_selection(base: &Path) -> Result<Selection, &'static str> {
    match std::fs::read_to_string(base.join("bk-profile-selection.json")) {
        Ok(raw) => Selection::decode(&raw),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(Selection::default()),
        Err(_) => Err("Cannot read the server profile selection"),
    }
}

#[cfg(any(target_os = "android", target_os = "ios"))]
fn write_mobile_selection(base: &Path, value: &Selection) -> Result<(), &'static str> {
    use std::io::Write;
    std::fs::create_dir_all(base).map_err(|_| "Cannot create the server profile directory")?;
    let path = base.join("bk-profile-selection.json");
    let pending = base.join(format!(".bk-profile-{}.tmp", uuid::Uuid::new_v4()));
    let bytes =
        serde_json::to_vec(value).map_err(|_| "Cannot encode the server profile selection")?;
    let result = (|| {
        let mut file = std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&pending)
            .map_err(|_| "Cannot save the server profile selection")?;
        file.write_all(&bytes)
            .and_then(|_| file.sync_all())
            .map_err(|_| "Cannot save the server profile selection")?;
        std::fs::rename(&pending, &path)
            .map_err(|_| "Cannot replace the server profile selection")?;
        if let Ok(directory) = std::fs::File::open(base) {
            let _ = directory.sync_all();
        }
        Ok(())
    })();
    if result.is_err() {
        let _ = std::fs::remove_file(&pending);
    }
    result
}

#[cfg(any(target_os = "android", target_os = "ios"))]
pub fn initialize_mobile(app_dir: &str) {
    let _guard = PROFILE_INIT.lock().unwrap();
    if RUNTIME.get().is_some() {
        return;
    }
    let base = PathBuf::from(app_dir);
    if !base.is_absolute() {
        set_runtime(
            Selection::default(),
            Some(base),
            Some("Invalid server profile directory"),
        );
        return;
    }
    let selected = (|| {
        let mut selection = read_mobile_selection(&base)?;
        if selection.phase == Phase::Testing {
            if selection.attempted {
                // A previous new-process startup never reached the readiness acknowledgement.
                selection = selection.rolled_back()?;
            } else {
                selection.attempted = true;
            }
            write_mobile_selection(&base, &selection)?;
        }
        if std::fs::create_dir_all(profile_dir(&base, selection.active)).is_err() {
            if selection.phase == Phase::Testing {
                selection = selection.rolled_back()?;
                write_mobile_selection(&base, &selection)?;
            } else {
                return Err("Cannot open the server profile directory");
            }
        }
        Ok(selection)
    })();
    match selected {
        Ok(selection) => set_runtime(selection, Some(base), None),
        Err(error) => set_runtime(Selection::default(), Some(base), Some(error)),
    }
}

fn stored_selection() -> Result<Selection, &'static str> {
    #[cfg(test)]
    if ISOLATED_FIXTURE.load(std::sync::atomic::Ordering::Acquire) {
        return RUNTIME.get().map(|runtime| runtime.selection.clone()).ok_or("Fixture profile is not initialized");
    }
    #[cfg(windows)]
    {
        return windows::read_selection();
    }
    #[cfg(any(target_os = "android", target_os = "ios"))]
    {
        let base = RUNTIME
            .get()
            .and_then(|x| x.base.as_ref())
            .ok_or("Server profile is not initialized")?;
        return read_mobile_selection(base);
    }
    #[cfg(not(any(windows, target_os = "android", target_os = "ios")))]
    {
        Ok(RUNTIME
            .get()
            .map(|x| x.selection.clone())
            .unwrap_or_default())
    }
}

pub fn current() -> Profile {
    RUNTIME
        .get()
        .map(|x| x.selection.active)
        .unwrap_or(Profile::Bk)
}

pub fn is_current() -> bool {
    let Some(runtime) = RUNTIME.get() else {
        return false;
    };
    if runtime.error.is_some() || !crate::bk_manual_trust::is_current() {
        return false;
    }
    stored_selection()
        .map(|value| {
            value.active == runtime.selection.active
                && value.generation == runtime.selection.generation
                && value.phase == Phase::Stable
        })
        .unwrap_or(false)
}

pub fn uuid() -> Vec<u8> {
    let original = hbb_common::get_uuid();
    if original.is_empty() || current() == Profile::Bk {
        return original;
    }
    let scoped = scoped_uuid(&original, current());
    if current() == Profile::Manual { crate::bk_manual_trust::scoped_uuid(&scoped) } else { scoped }
}

fn scoped_uuid(original: &[u8], profile: Profile) -> Vec<u8> {
    let mut digest = Sha256::new();
    digest.update(b"bk-remote-profile-identity-v1\0");
    digest.update(profile.id().as_bytes());
    digest.update([0]);
    digest.update(original);
    digest.finalize().to_vec()
}

pub fn ready() -> bool {
    if !is_current() {
        return false;
    }
    match current() {
        Profile::Official => true,
        Profile::Manual => !Config::get_option("custom-rendezvous-server")
            .trim()
            .is_empty(),
        Profile::Bk => {
            !Config::get_option("custom-rendezvous-server")
                .trim()
                .is_empty()
                && crate::decode64(Config::get_option("key"))
                    .map(|x| x.len() == 32)
                    .unwrap_or(false)
        }
    }
}

pub fn rendezvous_servers() -> Vec<String> {
    if ready() {
        Config::get_rendezvous_servers()
    } else {
        Vec::new()
    }
}
pub fn rendezvous_server() -> String {
    if ready() {
        Config::get_rendezvous_server()
    } else {
        String::new()
    }
}

pub fn probe_identity() -> String {
    let generation = RUNTIME.get().map(|x| x.selection.generation).unwrap_or(0);
    format!("{}:{}", current().namespace(), generation)
}

pub fn status() -> Value {
    let stored = stored_selection();
    let runtime = RUNTIME.get();
    let error = runtime
        .and_then(|x| x.error)
        .or_else(|| stored.as_ref().err().copied());
    let selection = stored.as_ref().ok();
    json!({
        "profile": current().id(), "namespace": current().namespace(),
        "stored_profile": selection.map(|x| x.active.id()),
        "generation": selection.map(|x| x.generation),
        "phase": selection.map(|x| if x.phase == Phase::Stable { "stable" } else { "testing" }),
        "result": selection.map(|x| x.result.as_str()),
        "ready": ready(), "error": error,
        "can_switch": cfg!(any(windows, target_os = "android")),
        "rollback_available": selection.map(|x| x.previous.is_some()).unwrap_or(false),
        "rendezvous": Config::get_option("custom-rendezvous-server"),
        "api": Config::get_option("api-server"),
        "relay": Config::get_option("relay-server"),
        "public_key": Config::get_option("key"),
        "defaults": if current()==Profile::Bk {
            let d=config::DEFAULT_SETTINGS.read().unwrap();
            json!({"rendezvous":d.get("custom-rendezvous-server"),"api":d.get("api-server"),"relay":d.get("relay-server"),"key":d.get("key")})
        } else { Value::Null },
        "key_configured": !Config::get_option("key").is_empty(),
        "restart_required": !is_current(),
    })
}

use std::collections::HashMap;
static ROUTE_MUTATION: std::sync::Mutex<()> = std::sync::Mutex::new(());

fn effective_settings(options: &HashMap<String,String>) -> HashMap<String,String> {
    let mut next=config::DEFAULT_SETTINGS.read().unwrap().clone();
    next.extend(options.clone());
    next.extend(config::OVERWRITE_SETTINGS.read().unwrap().clone());
    next
}
fn field<'a>(map: &'a HashMap<String,String>, name: &str) -> &'a str {
    map.get(name).map(String::as_str).unwrap_or("")
}
fn route_difference(old: &HashMap<String,String>, next: &HashMap<String,String>) -> (bool,bool) {
    (field(old,"api-server")!=field(next,"api-server"), field(old,"relay-server")!=field(next,"relay-server"))
}
pub(crate) fn route_changes(options: &HashMap<String,String>) -> bool {
    if current()==Profile::Official { return false; }
    let (api,relay)=route_difference(&Config::get_options(),&effective_settings(options));
    api || relay
}
pub(crate) fn account_route_changes(options: &HashMap<String,String>) -> bool {
    current()!=Profile::Official && route_difference(&Config::get_options(),&effective_settings(options)).0
}
fn validate_routes(api: &str, relay: &str) -> Result<(), &'static str> {
    if [api,relay].iter().any(|value| value.len()>2048 || value.bytes().any(|b|b<=32 || b==127)) {
        return Err("The server route configuration is invalid");
    }
    if !api.is_empty() {
        crate::bk_remote::validate_configured_account_origin(api)?;
    }
    if !relay.is_empty() {
        let parsed=url::Url::parse(&format!("tcp://{relay}")).map_err(|_|"The server route configuration is invalid")?;
        if !parsed.has_host() || !parsed.username().is_empty() || parsed.password().is_some() ||
            !matches!(parsed.path(),""|"/") || parsed.query().is_some() || parsed.fragment().is_some() ||
            relay.contains('/') || relay.contains('\\') || relay.contains('@') {
            return Err("The server route configuration is invalid");
        }
    }
    Ok(())
}
pub(crate) fn apply_route_options(options: HashMap<String,String>) -> hbb_common::ResultType<()> {
    let _mutation=ROUTE_MUTATION.lock().map_err(|_|hbb_common::anyhow::anyhow!("Server profile transaction is unavailable"))?;
    apply_route_options_locked(options)
}
fn apply_route_options_locked(options: HashMap<String,String>) -> hbb_common::ResultType<()> {
    let old=Config::get_options();
    let next=effective_settings(&options);
    if ["custom-rendezvous-server","key"].iter().any(|name|field(&old,name)!=field(&next,name)) {
        hbb_common::bail!("The identity server and public key require a separate server profile");
    }
    validate_routes(field(&next,"api-server"),field(&next,"relay-server"))
        .map_err(hbb_common::anyhow::Error::msg)?;
    let (api_changed,_)=route_difference(&old,&next);
    if api_changed {
        let _session=crate::bk_remote::ACCOUNT_SESSION_WRITE.lock().map_err(|_|hbb_common::anyhow::anyhow!("The account or server changed"))?;
        crate::bk_remote::reset_account_locked().map_err(hbb_common::anyhow::Error::msg)?;
        crate::bk_device_session::clear().map_err(hbb_common::anyhow::Error::msg)?;
        crate::bk_offline_recovery::clear_pin().map_err(hbb_common::anyhow::Error::msg)?;
        Config::set_options_checked(options)?;
    } else {
        Config::set_options_checked(options)?;
    }
    crate::bk_device_session::wake();
    Ok(())
}

#[derive(Deserialize,Serialize)]
#[serde(deny_unknown_fields)]
struct BkRouteEdit {
    generation:u64, id:String, key:String, old_api:String, old_relay:String,
    api:String, relay:String,
}
fn apply_bk_routes_local(edit:&BkRouteEdit) -> Result<(), &'static str> {
    let _mutation=ROUTE_MUTATION.lock().map_err(|_|"Server profile transaction is unavailable")?;
    let stored=stored_selection()?;
    if !is_current() || current()!=Profile::Bk || stored.generation!=edit.generation {
        return Err("Server profile selection changed; refresh and try again");
    }
    let mut options=Config::get_options();
    if !ready() || field(&options,"custom-rendezvous-server")!=edit.id ||
        field(&options,"key")!=edit.key || field(&options,"api-server")!=edit.old_api ||
        field(&options,"relay-server")!=edit.old_relay {
        return Err("Server profile selection changed; refresh and try again");
    }
    validate_routes(&edit.api,&edit.relay)?;
    if edit.api==edit.old_api && edit.relay==edit.old_relay {return Ok(());}
    for (name,value) in [("api-server",&edit.api),("relay-server",&edit.relay)] {
        options.insert(name.into(),value.clone());
    }
    apply_route_options_locked(options).map_err(|_|"The server route configuration was not confirmed; reopen settings to recover")
}
#[cfg(windows)]
pub(crate) fn apply_bk_routes_from_ipc(raw:&str)->Result<(), &'static str> {
    if raw.len()>16384 {return Err("The server route configuration is invalid");}
    let edit:BkRouteEdit=serde_json::from_str(raw).map_err(|_|"The server route configuration is invalid")?;
    apply_bk_routes_local(&edit)
}
pub(crate) fn apply_bk_routes(generation:u64,id:&str,key:&str,old_api:&str,old_relay:&str,api:&str,relay:&str) -> Result<Value,&'static str> {
    let _transaction=PROFILE_INIT.lock().map_err(|_|"Server profile transaction is unavailable")?;
    let stored=stored_selection()?;
    if !is_current() || current()!=Profile::Bk || stored.generation!=generation {
        return Err("Server profile selection changed; refresh and try again");
    }
    let edit=BkRouteEdit {generation,id:id.into(),key:key.into(),old_api:old_api.into(),old_relay:old_relay.into(),
        api:api.trim().trim_end_matches('/').into(),relay:relay.trim().into()};
    validate_routes(&edit.api,&edit.relay)?;
    #[cfg(windows)]
    {
        // Invalidate the controller's old account before any host mutation.
        // The authenticated host then compares and changes only the two routes,
        // rather than accepting a potentially stale full settings map.
        if edit.api!=edit.old_api { crate::bk_remote::reset_for_manual_trust_change()?; }
        let raw=serde_json::to_string(&edit).map_err(|_|"The server route configuration is invalid")?;
        let updated=crate::ipc::bk_route_edit(&raw).map_err(|_|"The server route configuration was not confirmed; reopen settings to recover")?;
        if !updated {
            if crate::ui_interface::is_installed() {
                return Err("The native service identity is unavailable; start the service and try again");
            }
            apply_bk_routes_local(&edit)?;
        }
        crate::ui_interface::refresh_options();
        let token=hbb_common::config::LocalConfig::get_option("access_token");
        if edit.api!=edit.old_api && !token.is_empty() &&
            !crate::bk_service_settings::cached_account().map(|s|crate::bk_account_auth::session_matches(&s,&token)).unwrap_or(false) {
            crate::bk_remote::reset_for_manual_trust_change()?;
        }
    }
    #[cfg(not(windows))]
    apply_bk_routes_local(&edit)?;
    if Config::get_option("api-server")!=edit.api || Config::get_option("relay-server")!=edit.relay ||
        Config::get_option("custom-rendezvous-server")!=edit.id || Config::get_option("key")!=edit.key {
        return Err("The server route configuration was not confirmed; reopen settings to recover");
    }
    Ok(status())
}

pub(crate) fn test_account_server(api:&str) -> Result<Value,&'static str> {
    if !is_current() || current()==Profile::Official { return Err("Server profile selection changed; refresh and try again"); }
    let api=api.trim().trim_end_matches('/').to_owned();
    if api.is_empty() { return Err("Configure the account server first"); }
    validate_routes(&api,"")?;
    let proxy=Config::get_socks();
    std::thread::spawn(move || -> Result<Value,&'static str> {
        use std::io::Read;
        crate::bk_account_transport::validate_device_route(&api,proxy.is_some())?;
        let client=crate::bk_account_transport::native_client(&api,&proxy)?;
        let response=client.get(format!("{api}/api/admin/login-options"))
            .timeout(std::time::Duration::from_secs(8)).send().map_err(|_|"The account request failed")?;
        if !response.status().is_success() { return Err("The account request failed"); }
        let mut body=Vec::new();
        response.take(65537).read_to_end(&mut body).map_err(|_|"Invalid account server response")?;
        if body.len()>65536 { return Err("Invalid account server response"); }
        let data:Value=serde_json::from_slice(&body).map_err(|_|"Invalid account server response")?;
        if data.get("code").and_then(Value::as_i64)!=Some(0) ||
            data.pointer("/data/register").and_then(Value::as_bool).is_none() {
            return Err("Invalid account server response");
        }
        Ok(json!({"reachable":true}))
    }).join().map_err(|_|"The account request failed")?
}

pub(crate) fn apply_manual_config(
    generation: u64, id_server: &str, relay_server: &str, api_server: &str, key: &str,
) -> Result<Value, &'static str> {
    let _transaction = PROFILE_INIT.lock().map_err(|_| "Server profile transaction is unavailable")?;
    let runtime = RUNTIME.get().ok_or("Server profile is not initialized")?;
    let stored = stored_selection()?;
    if runtime.error.is_some() || current() != Profile::Manual || stored.active != Profile::Manual
        || stored.phase != Phase::Stable || stored.generation != generation
        || runtime.selection.generation != generation {
        return Err("Server profile selection changed; refresh and try again");
    }
    let fields = [("custom-rendezvous-server", id_server), ("relay-server", relay_server),
        ("api-server", api_server), ("key", key)];
    if id_server.trim().is_empty() || fields.iter().any(|(_, value)|
        value.len() > 2048 || value.bytes().any(|byte| byte < 32 || byte == 127)) {
        return Err("The manual server configuration is invalid");
    }
    if !key.trim().is_empty() && crate::decode64(key.trim()).map_or(true, |value| value.len() != 32) {
        return Err("The manual server key is invalid");
    }
    validate_routes(api_server.trim().trim_end_matches('/'),relay_server.trim())?;
    if !crate::bk_manual_trust::is_current() && !crate::bk_manual_trust::needs_recovery() {
        if fields.iter().all(|(name, value)| Config::get_option(name) == value.trim()) {
            return Ok(status());
        }
        return Err("Restart is required before changing the manual trust environment again");
    }
    #[cfg(not(any(target_os = "android", target_os = "ios")))]
    let mut options = crate::ipc::get_options();
    #[cfg(any(target_os = "android", target_os = "ios"))]
    let mut options = Config::get_options();
    for (name, value) in fields {
        if value.trim().is_empty() { options.remove(name); }
        else { options.insert(name.into(), value.trim().into()); }
    }
    crate::ui_interface::try_set_options(options)
        .map_err(|_| "The manual server configuration was not confirmed; reopen settings to recover")?;
    Ok(status())
}

pub fn request_switch(
    target: &str,
    expected_generation: u64,
    recover: bool,
) -> Result<Value, &'static str> {
    #[cfg(target_os = "android")]
    let _transaction = PROFILE_INIT.lock().map_err(|_| "Server profile transaction is unavailable")?;
    let target = Profile::parse(target)?;
    let stored = stored_selection()?;
    if stored.generation != expected_generation {
        return Err("Server profile selection changed; refresh and try again");
    }
    if !recover && stored.phase == Phase::Stable && stored.active == target
        && crate::bk_manual_trust::is_current() {
        return Ok(json!({"restart":"none"}));
    }
    #[cfg(windows)]
    {
        return windows::request_switch(target, expected_generation, recover);
    }
    #[cfg(target_os = "android")]
    {
        let runtime = RUNTIME.get().ok_or("Server profile is not initialized")?;
        let base = runtime
            .base
            .as_ref()
            .ok_or("Server profile is not initialized")?;
        let mut pending = if recover {
            let mut recovery = stored.rolled_back()?;
            recovery.phase = Phase::Testing;
            recovery.previous = Some(stored.active);
            recovery.result = "pending".into();
            recovery.transaction_id = Some(uuid::Uuid::new_v4().to_string());
            recovery
        } else {
            stored.begin(target)?
        };
        pending.receiver_stopped = Some(crate::bk_manual_trust::receiver_intent(&Config::get_options())?);
        std::fs::create_dir_all(profile_dir(base, pending.active))
            .map_err(|_| "Cannot create the server profile directory")?;
        write_mobile_selection(base, &pending)?;
        return Ok(json!({"restart":"android", "transaction_id":pending.transaction_id}));
    }
    #[cfg(not(any(windows, target_os = "android")))]
    {
        let _ = (target, recover);
        Err("Server profile switching is unavailable on this platform")
    }
}

pub fn abort_mobile_switch(transaction_id: &str) -> Result<Value, &'static str> {
    #[cfg(target_os = "android")]
    {
        let _transaction = PROFILE_INIT.lock().map_err(|_| "Server profile transaction is unavailable")?;
        let runtime = RUNTIME.get().ok_or("Server profile is not initialized")?;
        let base = runtime
            .base
            .as_ref()
            .ok_or("Server profile is not initialized")?;
        // Only this process's immediate unconsumed transaction can be aborted.
        // A delayed UI response must never roll back a newer selection.
        let pending = read_mobile_selection(base)?;
        let restored = pending.abort_from(&runtime.selection, transaction_id)?;
        write_mobile_selection(base, &restored)?;
        return Ok(json!({"restored":true}));
    }
    #[cfg(not(target_os = "android"))]
    {
        let _ = transaction_id;
        Err("No mobile server profile switch is pending")
    }
}

pub fn confirm_mobile_startup() -> Result<Value, &'static str> {
    #[cfg(any(target_os = "android", target_os = "ios"))]
    {
        let _transaction = PROFILE_INIT.lock().map_err(|_| "Server profile transaction is unavailable")?;
        let runtime = RUNTIME.get().ok_or("Server profile is not initialized")?;
        if let Some(error) = runtime.error {
            return Err(error);
        }
        let base = runtime
            .base
            .as_ref()
            .ok_or("Server profile is not initialized")?;
        let stored = read_mobile_selection(base)?;
        if stored.active != runtime.selection.active
            || stored.generation != runtime.selection.generation
        {
            return Err("Restart is required to activate the server profile");
        }
        if stored.phase == Phase::Testing {
            // Force the fixed upstream lazy caches to load before acknowledging a new process.
            let _ = Config::get_options();
            let _ = config::LocalConfig::get_option("access_token");
            write_mobile_selection(base, &stored.committed())?;
        }
    }
    Ok(json!({"ready":true}))
}

pub fn dispatch_control_args() -> bool {
    #[cfg(windows)]
    {
        return windows::dispatch_control_args();
    }
    #[cfg(not(windows))]
    {
        false
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn route_only_changes_and_strict_origin_validation() {
        let old=HashMap::from([("custom-rendezvous-server".into(),"id.example.test:21116".into()),("key".into(),"public-fixture".into()),("api-server".into(),"https://accounts.example.test".into())]);
        let mut next=old.clone(); next.insert("api-server".into(),"https://new.example.test".into());
        assert_eq!(route_difference(&old,&next),(true,false));
        next=old.clone();next.insert("relay-server".into(),"relay.example.test:21117".into());
        assert_eq!(route_difference(&old,&next),(false,true));
        assert!(validate_routes("https://accounts.example.test","relay.example.test:21117").is_ok());
        assert!(validate_routes("","").is_ok());
        for invalid in ["http://accounts.example.test","https://accounts.example.test/_admin/","https://user:pass@accounts.example.test","https://accounts.example.test/?q=1","https://accounts.example.test/#x","https://rustdesk.com","https://admin.rustdesk.com","https://","https://accounts.example.test/ bad"] {
            assert!(validate_routes(invalid,"").is_err(),"{invalid}");
        }
        assert!(validate_routes("","https://relay.example.test").is_err());
    }
    #[test]
    fn profile_names_paths_and_device_identifiers_are_disjoint_and_stable() {
        let root = PathBuf::from("/private/bk");
        assert_eq!(profile_dir(&root, Profile::Bk), root);
        assert_ne!(
            profile_dir(&root, Profile::Manual),
            profile_dir(&root, Profile::Official)
        );
        assert_ne!(Profile::Bk.namespace(), Profile::Official.namespace());
        assert_ne!(
            scoped_uuid(b"machine", Profile::Official),
            scoped_uuid(b"machine", Profile::Manual)
        );
        assert_eq!(
            scoped_uuid(b"machine", Profile::Official),
            scoped_uuid(b"machine", Profile::Official)
        );
    }
    #[test]
    fn transaction_rolls_back_without_reusing_a_generation() {
        let old = Selection::default();
        let pending = old.begin(Profile::Official).unwrap();
        assert_eq!(pending.phase, Phase::Testing);
        assert!(pending.begin(Profile::Manual).is_err());
        let failed = pending.rolled_back().unwrap();
        assert_eq!(failed.active, old.active);
        assert_eq!(failed.phase, Phase::Stable);
        assert!(failed.generation > pending.generation);
        assert_eq!(pending.committed().active, Profile::Official);
        assert_eq!(pending.committed().generation, pending.generation);
    }
    #[test]
    fn delayed_mobile_abort_cannot_restore_a_newer_or_started_transaction() {
        let original = Selection::default();
        let pending = original.begin(Profile::Official).unwrap();
        let transaction_id = pending.transaction_id.as_deref().unwrap();
        assert_eq!(pending.abort_from(&original, transaction_id).unwrap(), original.committed());
        let retry = original.begin(Profile::Manual).unwrap();
        assert!(retry.abort_from(&original, transaction_id).is_err());
        let mut started = pending.clone();
        started.attempted = true;
        assert!(started.abort_from(&original, transaction_id).is_err());
        assert!(pending.committed().abort_from(&original, transaction_id).is_err());
        let next = pending.committed().begin(Profile::Manual).unwrap();
        assert!(next.abort_from(&original, transaction_id).is_err());
        assert!(pending.begin(Profile::Manual).is_err());
    }
    #[test]
    fn failed_recovery_never_promotes_an_interrupted_candidate() {
        let initial = Selection::default();
        let interrupted = initial.begin(Profile::Official).unwrap();
        let mut recovery = interrupted.rolled_back().unwrap();
        recovery.phase = Phase::Testing;
        recovery.previous = Some(interrupted.active);
        let restored = recovery.restore_after_failure(&interrupted).unwrap();
        assert_eq!(restored.active, Profile::Official);
        assert_eq!(restored.phase, Phase::Testing);
        assert_eq!(restored.previous, Some(Profile::Bk));
        assert!(restored.generation > recovery.generation);
        // The same failure handler also preserves a previously stable profile.
        let stable = interrupted.committed();
        let candidate = stable.begin(Profile::Manual).unwrap();
        let restored = candidate.restore_after_failure(&stable).unwrap();
        assert_eq!(restored.phase, Phase::Stable);
        assert_eq!(restored.active, Profile::Official);
        assert_eq!(restored.previous, stable.previous);
    }
    #[test]
    fn switching_and_recovery_preserve_both_receiver_intents() {
        for stopped in [true, false] {
            let original = Selection { receiver_stopped: Some(stopped), service_was_running: Some(!stopped), ..Default::default() };
            let pending = original.begin(Profile::Official).unwrap();
            assert_eq!(pending.receiver_stopped, Some(stopped));
            assert_eq!(pending.committed().receiver_stopped, Some(stopped));
            assert_eq!(pending.rolled_back().unwrap().receiver_stopped, Some(stopped));
            assert_eq!(pending.restore_after_failure(&original).unwrap().receiver_stopped, Some(stopped));
            assert_eq!(pending.service_was_running, Some(!stopped));
            assert_eq!(pending.rolled_back().unwrap().service_was_running, Some(!stopped));
            assert_eq!(pending.restore_after_failure(&original).unwrap().service_was_running, Some(!stopped));
        }
        let mut legacy = serde_json::to_value(Selection::default()).unwrap();
        legacy.as_object_mut().unwrap().remove("receiver_stopped");
        legacy.as_object_mut().unwrap().remove("service_was_running");
        legacy.as_object_mut().unwrap().remove("transaction_id");
        let decoded = Selection::decode(&legacy.to_string()).unwrap();
        assert_eq!(decoded.receiver_stopped, None);
        assert_eq!(decoded.service_was_running, None);
    }
    #[test]
    fn malformed_unknown_and_incomplete_selection_records_fail_closed() {
        assert!(Selection::decode("{}").is_err());
        let mut value = serde_json::to_value(Selection::default()).unwrap();
        value["active"] = json!("untrusted");
        assert!(Selection::decode(&value.to_string()).is_err());
        value["active"] = json!("bk");
        value["phase"] = json!("testing");
        assert!(Selection::decode(&value.to_string()).is_err());
        value["phase"] = json!("stable");
        value["unexpected"] = json!("field");
        assert!(Selection::decode(&value.to_string()).is_err());
    }
}
