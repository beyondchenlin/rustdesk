//! Same-mode manual server edits are explicit trust-environment transitions.
use hbb_common::{
    config::{Config, LocalConfig},
    ResultType,
};
use std::{
    collections::HashMap,
    sync::{Mutex, OnceLock},
};

const GENERATION: &str = "bk-manual-identity-generation";
const PENDING: &str = "bk-manual-trust-transition";
const RECEIVER: &str = "bk-manual-receiver-stopped";
const TRUST_FIELDS: [&str; 2] = ["custom-rendezvous-server", "key"];
static MUTATION: Mutex<()> = Mutex::new(());
static INITIAL: OnceLock<String> = OnceLock::new();

pub(crate) fn initialize() {
    let _ = INITIAL.set(Config::get_option(GENERATION));
    Config::bind_peer_trust_environment();
}

pub(crate) fn is_current() -> bool {
    if crate::bk_profiles::current() != crate::bk_profiles::Profile::Manual {
        return true;
    }
    Config::get_option(PENDING).is_empty()
        && INITIAL
            .get()
            .is_some_and(|value| value == &Config::get_option(GENERATION))
}

fn differs(old: &HashMap<String, String>, next: &HashMap<String, String>) -> bool {
    TRUST_FIELDS.iter().any(|key| {
        old.get(*key).map(|s| s.trim()).unwrap_or_default()
            != next.get(*key).map(|s| s.trim()).unwrap_or_default()
    })
}

pub(crate) fn needs_recovery() -> bool {
    !Config::get_option(PENDING).is_empty()
}

pub(crate) fn changes(options: &HashMap<String, String>) -> bool {
    cfg!(any(windows, target_os = "android"))
        && crate::bk_profiles::current() == crate::bk_profiles::Profile::Manual
        && (!Config::get_option(PENDING).is_empty() || differs(&Config::get_options(), options))
}

pub(crate) fn preserve_private_options(options: &mut HashMap<String, String>) {
    let current = Config::get_options();
    for key in [GENERATION, PENDING, RECEIVER] {
        if let Some(value) = current.get(key) {
            options.insert(key.into(), value.clone());
        } else {
            options.remove(key);
        }
    }
}

pub(crate) fn receiver_intent(options: &HashMap<String, String>) -> Result<bool, &'static str> {
    if options.get(PENDING).is_some_and(|value| !value.is_empty()) {
        return match options.get(RECEIVER).map(String::as_str) {
            Some("stopped") => Ok(true),
            Some("receiving") => Ok(false),
            _ => Err("The interrupted manual trust transition needs recovery"),
        };
    }
    Ok(hbb_common::config::option2bool(
        "stop-service",
        options
            .get("stop-service")
            .map(String::as_str)
            .unwrap_or_default(),
    ))
}

pub(crate) fn isolate_local_peer_views() {
    LocalConfig::set_remote_id("");
    LocalConfig::set_fav(Vec::new());
}

pub(crate) fn apply_options(mut options: HashMap<String, String>) -> ResultType<()> {
    let _guard = MUTATION
        .lock()
        .map_err(|_| hbb_common::anyhow::anyhow!("The manual trust transition is unavailable"))?;
    if !changes(&options) {
        preserve_private_options(&mut options);
        Config::set_options(options);
        return Ok(());
    }
    let old = Config::get_options();
    let stopped = receiver_intent(&old).map_err(hbb_common::anyhow::Error::msg)?;
    // These helpers run while the old origin, native identity and storage scope
    // are still selected. No old credential is transferred into the new realm.
    crate::bk_remote::reset_for_manual_trust_change().map_err(hbb_common::anyhow::Error::msg)?;
    crate::bk_device_session::clear().map_err(hbb_common::anyhow::Error::msg)?;
    crate::bk_offline_recovery::clear_pin().map_err(hbb_common::anyhow::Error::msg)?;
    let generation = uuid::Uuid::new_v4().to_string();
    let mut quarantine = old;
    quarantine.insert(PENDING.into(), generation.clone());
    quarantine.insert(
        RECEIVER.into(),
        if stopped { "stopped" } else { "receiving" }.into(),
    );
    quarantine.insert("stop-service".into(), "Y".into());
    Config::set_options_checked(quarantine.clone())?;
    // Failure after this point deliberately remains quarantined. Retrying the
    // explicit save creates a new identity; it never revives an older grant.
    Config::rotate_identity_for_trust_change()?;
    options.remove(PENDING);
    options.remove(RECEIVER);
    options.insert(GENERATION.into(), generation);
    if stopped {
        options.insert("stop-service".into(), "Y".into());
    } else {
        options.remove("stop-service");
    }
    if let Err(error) = Config::set_options_checked(options) {
        let _ = Config::set_options_checked(quarantine);
        return Err(error);
    }
    isolate_local_peer_views();
    Config::reset_online();
    crate::bk_device_session::wake();
    // INITIAL and the native peer directory stay bound to this process's old
    // realm. The existing confirmed profile restart is the commit boundary.
    Ok(())
}

pub(crate) fn scoped_uuid(original: &[u8]) -> Vec<u8> {
    use sha2::{Digest, Sha256};
    let generation = Config::get_option(GENERATION);
    if generation.is_empty() {
        return original.to_vec();
    }
    let mut digest = Sha256::new();
    digest.update(b"bk-manual-trust-identity-v2\0");
    digest.update(generation.as_bytes());
    digest.update([0]);
    digest.update(original);
    digest.finalize().to_vec()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    #[ignore = "requires a dedicated isolated native test process"]
    fn isolated_manual_trust_rotation_preserves_settings_and_freezes_old_process() {
        use hbb_common::config::{self, PeerConfig};
        assert!(config::APP_NAME
            .read()
            .unwrap()
            .starts_with("RustDeskV2Test"));
        Config::set_options(HashMap::from([
            (
                "custom-rendezvous-server".into(),
                "old.identity.fixture.invalid".into(),
            ),
            (
                "api-server".into(),
                "https://old.account.fixture.invalid".into(),
            ),
            ("key".into(), crate::encode64(&[7u8; 32])),
            ("stop-service".into(), "Y".into()),
            ("enable-keyboard".into(), "N".into()),
        ]));
        crate::bk_profiles::initialize_isolated_manual_fixture().unwrap();
        Config::set_permanent_password("synthetic-maintenance-password");
        let password = Config::get_local_permanent_password_storage_and_salt();
        let (mut secret, old_public) = Config::get_key_pair();
        secret.fill(0);
        let old_uuid = crate::bk_profiles::uuid();
        let peer = PeerConfig {
            password: vec![19; 32],
            ..Default::default()
        };
        peer.store("synthetic-peer-321");
        let mut next = Config::get_options();
        next.insert(
            "custom-rendezvous-server".into(),
            "new.identity.fixture.invalid".into(),
        );
        apply_options(next).unwrap();
        assert!(!is_current());
        assert!(!crate::bk_profiles::is_current());
        assert!(Config::get_bool_option("stop-service"));
        assert_eq!(Config::get_option("enable-keyboard"), "N");
        assert_eq!(
            Config::get_local_permanent_password_storage_and_salt(),
            password
        );
        assert_ne!(Config::get_cached_pk().unwrap(), old_public);
        assert_ne!(crate::bk_profiles::uuid(), old_uuid);
        assert!(Config::get_option(PENDING).is_empty());
        assert!(!Config::get_option(GENERATION).is_empty());
        // A late write remains bound to the old peer directory in this process.
        assert_eq!(
            PeerConfig::load("synthetic-peer-321").password,
            vec![19; 32]
        );
        let new_directory = Config::path(
            std::path::Path::new("peers-by-trust").join(Config::get_option(GENERATION)),
        );
        assert!(!new_directory.join("synthetic-peer-321.toml").exists());
        assert!(LocalConfig::get_fav().is_empty());
        assert!(LocalConfig::get_remote_id().is_empty());
    }

    #[test]
    fn quarantine_preserves_user_receiver_intent_and_refuses_unknown_recovery() {
        let mut options = HashMap::from([
            ("stop-service".into(), "Y".into()),
            (PENDING.into(), "pending-fixture".into()),
            (RECEIVER.into(), "receiving".into()),
        ]);
        assert_eq!(receiver_intent(&options), Ok(false));
        options.insert(RECEIVER.into(), "stopped".into());
        assert_eq!(receiver_intent(&options), Ok(true));
        options.remove(RECEIVER);
        assert!(receiver_intent(&options).is_err());
    }

    #[test]
    fn relay_and_account_changes_keep_the_native_realm_but_identity_changes_do_not() {
        let old = HashMap::from([
            (
                "custom-rendezvous-server".into(),
                "id.fixture.invalid".into(),
            ),
            (
                "api-server".into(),
                "https://account.fixture.invalid".into(),
            ),
            ("key".into(), "public-key-fixture".into()),
        ]);
        let mut next = old.clone();
        next.insert("relay-server".into(), "relay-b.fixture.invalid".into());
        assert!(!differs(&old, &next));
        next.insert("api-server".into(),"https://new.account.fixture.invalid".into());
        assert!(!differs(&old,&next));
        for key in TRUST_FIELDS {
            let mut next = old.clone();
            next.insert(key.into(), "new-trust-value".into());
            assert!(differs(&old, &next));
        }
    }
}
