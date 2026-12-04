//! Restricted offline recovery proof. Public challenges never grant authority by
//! themselves; the stopped account service validates its one-use stored challenge.
use hbb_common::{config::{Config, LocalConfig}, sodiumoxide::crypto::sign as sodium_sign};
use serde_derive::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::sync::Mutex;

const INVALID: &str = "Invalid offline recovery challenge";
const MISMATCH: &str = "Offline recovery does not match this device or trusted service";
const CONFIRM: &str = "Confirm the offline recovery service domain first";
const STORAGE: &str = "Offline recovery trust storage is unavailable";
const PURPOSE: &str = "bk-remote-offline-device-rebuild-v2";
const KIND: &str = "new_record_after_unverified_restore";
static CHANGE: Mutex<()> = Mutex::new(());

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Envelope {
    protocol_version: u64,
    challenge_id: String,
    signing_payload: String,
    expires_at: u64,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Payload {
    protocol_version: u64,
    purpose: String,
    audience: String,
    service_domain_id: String,
    identity_server: String,
    identity_server_key: String,
    security_epoch: u64,
    request_id: String,
    device_id: String,
    source_device_id: String,
    owner_user_id: u64,
    owner_name: String,
    owner_identity_hash: String,
    kind: String,
    native_id: String,
    native_uuid: String,
    public_key: String,
    expected_enrollment_generation: u64,
    evidence_hash: String,
    challenge_id: String,
    nonce: String,
    expires_at: u64,
}
#[derive(Clone, Deserialize, Serialize, PartialEq)]
#[serde(deny_unknown_fields)]
struct Pin {
    service_domain_id: String,
    audience: String,
    identity_server: String,
    identity_server_key: String,
}
#[derive(Clone, PartialEq)]
struct Host {
    profile: String,
    namespace: String,
    audience: String,
    identity_server: String,
    identity_server_key: String,
    native_id: String,
    native_uuid: String,
    public_key: String,
}
fn digest(value: &str) -> String { format!("{:x}", Sha256::digest(value.as_bytes())) }
fn scope_for(namespace: &str, application: &str) -> String { digest(&format!("bk-offline-recovery-domain\0{namespace}\0{application}")) }
fn scope(namespace: &str) -> String { scope_for(namespace, hbb_common::config::APP_NAME.read().unwrap().as_str()) }
fn pin_key() -> String { digest("fixed-independent-recovery-service-domain") }
fn hex(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
}
fn identifier(value: &str, prefix: &str) -> bool {
    value.strip_prefix(prefix).is_some_and(hex)
}
fn canonical_bytes(value: &str, min: usize, max: usize) -> bool {
    crate::decode64(value).is_ok_and(|raw| raw.len() >= min && raw.len() <= max && crate::encode64(raw) == value)
}
fn host() -> Result<Host, &'static str> {
    if !crate::bk_profiles::is_current() || crate::bk_profiles::current() == crate::bk_profiles::Profile::Official {
        return Err(MISMATCH);
    }
    let Some((mut secret, public)) = Config::get_existing_key_pair() else { return Err(MISMATCH); };
    secret.fill(0);
    let result = Host {
        profile: crate::bk_profiles::probe_identity(),
        namespace: crate::bk_profiles::current().namespace().to_owned(),
        audience: crate::bk_remote::account_origin().map_err(|_| MISMATCH)?,
        identity_server: Config::get_option("custom-rendezvous-server").trim().to_owned(),
        identity_server_key: Config::get_option("key").trim().to_owned(),
        native_id: Config::get_id(),
        native_uuid: crate::ui_interface::get_uuid(),
        public_key: crate::encode64(public),
    };
    if result.native_id.is_empty() || result.identity_server.is_empty() ||
        !canonical_bytes(&result.identity_server_key, 32, 32) || !canonical_bytes(&result.public_key, 32, 32) ||
        !canonical_bytes(&result.native_uuid, 1, 256) { return Err(MISMATCH); }
    Ok(result)
}
fn load_pin(host: &Host) -> Result<Option<Pin>, &'static str> {
    let raw = crate::bk_account_credentials::read_bytes(&scope(&host.namespace), &pin_key()).map_err(|_| STORAGE)?;
    raw.map(|raw| serde_json::from_slice::<Pin>(&raw).map_err(|_| STORAGE)).transpose()
}
fn trusted_domain(host: &Host) -> Result<Option<String>, &'static str> {
    let state = crate::bk_device_session::status();
    if state.get("state").and_then(Value::as_str) == Some("storage_unavailable") { return Err(STORAGE); }
    if state.get("state").and_then(Value::as_str) == Some("pending_validation") { return Err(MISMATCH); }
    let mut domains = Vec::new();
    if let Some(value) = state.get("service_domain_id").and_then(Value::as_str).filter(|s| !s.is_empty()) {
        domains.push(value.to_owned());
    }
    let local = LocalConfig::get_option("bk-service-domain-id");
    if !local.is_empty() { domains.push(local); }
    if let Some(pin) = load_pin(host)? {
        if pin.audience != host.audience || pin.identity_server != host.identity_server ||
            pin.identity_server_key != host.identity_server_key { return Err(MISMATCH); }
        domains.push(pin.service_domain_id);
    }
    if domains.iter().any(|value| !identifier(value, "bks_") || value != &domains[0]) { return Err(MISMATCH); }
    Ok(domains.into_iter().next())
}
fn validate(challenge: Value, host: &Host, now: u64) -> Result<(Payload, Vec<u8>), &'static str> {
    let original = challenge.as_str().ok_or(INVALID)?;
    if original.len() > 16 * 1024 { return Err(INVALID); }
    // Deserializing typed structs directly rejects duplicate and unknown fields,
    // including duplicates hidden inside the base64-encoded original payload.
    let envelope: Envelope = serde_json::from_str(original).map_err(|_| INVALID)?;
    let raw = crate::decode64(&envelope.signing_payload).map_err(|_| INVALID)?;
    if raw.is_empty() || raw.len() > 8 * 1024 || crate::encode64(&raw) != envelope.signing_payload { return Err(INVALID); }
    let payload: Payload = serde_json::from_slice(&raw).map_err(|_| INVALID)?;
    if envelope.protocol_version != 2 || payload.protocol_version != 2 || payload.purpose != PURPOSE ||
        payload.kind != KIND || payload.expected_enrollment_generation != 0 || payload.security_epoch == 0 ||
        payload.owner_user_id == 0 || payload.owner_name.trim().is_empty() || payload.owner_name.len() > 256 ||
        payload.owner_name.chars().any(char::is_control) || payload.request_id.len() < 8 || payload.request_id.len() > 128 ||
        !payload.request_id.bytes().all(|c| c.is_ascii_alphanumeric() || b"-_".contains(&c)) ||
        !identifier(&payload.service_domain_id, "bks_") || !identifier(&payload.device_id, "bkd_") ||
        (!payload.source_device_id.is_empty() && !identifier(&payload.source_device_id, "bkd_")) ||
        payload.device_id == payload.source_device_id ||
        ![&payload.challenge_id, &payload.nonce, &payload.owner_identity_hash, &payload.evidence_hash].iter().all(|s| hex(s)) ||
        envelope.challenge_id != payload.challenge_id || envelope.expires_at != payload.expires_at ||
        payload.expires_at <= now || payload.expires_at > now.saturating_add(180) {
        return Err(INVALID);
    }
    if payload.audience != host.audience || payload.identity_server != host.identity_server ||
        payload.identity_server_key != host.identity_server_key || payload.native_id != host.native_id ||
        payload.native_uuid != host.native_uuid || payload.public_key != host.public_key {
        return Err(MISMATCH);
    }
    Ok((payload, raw))
}
fn checked(challenge: Value) -> Result<(Host, Payload, Vec<u8>, bool), &'static str> {
    let host = host()?;
    let (payload, raw) = validate(challenge, &host, (hbb_common::get_time() / 1000) as u64)?;
    let trusted = trusted_domain(&host)?;
    if trusted.as_deref().is_some_and(|value| value != payload.service_domain_id) { return Err(MISMATCH); }
    if host != self::host()? { return Err(MISMATCH); }
    Ok((host, payload, raw, trusted.is_none()))
}
pub(crate) fn inspect(challenge: Value) -> Result<Value, &'static str> {
    let _guard = CHANGE.lock().map_err(|_| STORAGE)?;
    let (_, payload, _, requires_confirmation) = checked(challenge)?;
    let mut result = serde_json::to_value(payload).map_err(|_| INVALID)?;
    result["requires_domain_confirmation"] = Value::Bool(requires_confirmation);
    Ok(result)
}
pub(crate) fn pin(challenge: Value) -> Result<Value, &'static str> {
    let _guard = CHANGE.lock().map_err(|_| STORAGE)?;
    let (current, payload, _, missing) = checked(challenge)?;
    let pin = Pin { service_domain_id: payload.service_domain_id, audience: current.audience.clone(),
        identity_server: current.identity_server.clone(), identity_server_key: current.identity_server_key.clone() };
    if missing {
        let raw = serde_json::to_vec(&pin).map_err(|_| STORAGE)?;
        crate::bk_account_credentials::write_bytes(&scope(&current.namespace), &pin_key(), &raw).map_err(|_| STORAGE)?;
        if load_pin(&current)?.as_ref() != Some(&pin) { return Err(STORAGE); }
    }
    if current != host()? { return Err(MISMATCH); }
    let mut result = serde_json::to_value(pin).map_err(|_| STORAGE)?;
    result["pinned"] = Value::Bool(true);
    Ok(result)
}
pub(crate) fn sign(challenge: Value) -> Result<Value, &'static str> {
    let _guard = CHANGE.lock().map_err(|_| STORAGE)?;
    let (current, payload, raw, missing) = checked(challenge)?;
    if missing { return Err(CONFIRM); }
    let Some((mut secret, public)) = Config::get_existing_key_pair() else { return Err(MISMATCH); };
    let key = sodium_sign::SecretKey::from_slice(&secret);
    secret.fill(0);
    let key = key.ok_or(MISMATCH)?;
    if crate::encode64(public) != current.public_key { return Err(MISMATCH); }
    let signature = sodium_sign::sign_detached(&raw, &key);
    if current != host()? || trusted_domain(&current)?.as_deref() != Some(payload.service_domain_id.as_str()) { return Err(MISMATCH); }
    Ok(json!({"protocol_version":2,"service_domain_id":payload.service_domain_id,
        "challenge_id":payload.challenge_id,"signature":crate::encode64(signature.to_bytes())}))
}
// Only the existing explicit trust-environment replacement transaction may call
// this; logout and ordinary reconnect must preserve the accepted domain.
pub(crate) fn clear_pin() -> Result<(), &'static str> {
    let _guard = CHANGE.lock().map_err(|_| STORAGE)?;
    crate::bk_account_credentials::remove(&scope(crate::bk_profiles::current().namespace()), &pin_key()).map_err(|_| STORAGE)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn fixture() -> (Host, Value) {
        let host = Host { profile:"isolated-profile:1".into(), namespace:"isolated-profile".into(), audience:"https://synthetic.invalid".into(),
            identity_server:"synthetic.invalid:21116".into(), identity_server_key:crate::encode64([7u8;32]),
            native_id:"881234567".into(), native_uuid:crate::encode64([3u8;16]), public_key:crate::encode64([9u8;32]) };
        let payload = json!({"protocol_version":2,"purpose":PURPOSE,"audience":host.audience,
            "service_domain_id":format!("bks_{}", "1".repeat(64)),"identity_server":host.identity_server,
            "identity_server_key":host.identity_server_key,"security_epoch":2,"request_id":"independent-rebuild-0001",
            "device_id":format!("bkd_{}", "2".repeat(64)),"source_device_id":format!("bkd_{}", "3".repeat(64)),
            "owner_user_id":7,"owner_name":"核实的测试所有者","owner_identity_hash":"4".repeat(64),"kind":KIND,
            "native_id":host.native_id,"native_uuid":host.native_uuid,"public_key":host.public_key,
            "expected_enrollment_generation":0,"evidence_hash":"5".repeat(64),"challenge_id":"6".repeat(64),
            "nonce":"7".repeat(64),"expires_at":1180});
        (host, payload)
    }
    fn envelope(raw: &[u8]) -> Value {
        Value::String(json!({"protocol_version":2,"challenge_id":"6".repeat(64),"expires_at":1180,
            "signing_payload":crate::encode64(raw)}).to_string())
    }
    #[test]
    fn offline_recovery_pin_survives_round_trip_profile_generations() {
        let (before, _) = fixture();
        let mut returned = before.clone();
        returned.profile = "isolated-profile:3".into();
        assert_ne!(before.profile, returned.profile);
        assert_eq!(scope(&before.namespace), scope(&returned.namespace));
        assert_ne!(scope_for(&before.namespace, "BK Remote Manual"), scope_for(&before.namespace, "RustDeskV2Test-Isolated"));
        returned.namespace = "isolated-manual-profile".into();
        assert_ne!(scope(&before.namespace), scope(&returned.namespace));
    }
    #[test]
    fn offline_recovery_preserves_original_signed_bytes() {
        let (host, payload) = fixture();
        let raw = serde_json::to_vec_pretty(&payload).unwrap();
        let (_, validated) = validate(envelope(&raw), &host, 1000).unwrap();
        assert_eq!(validated, raw);
    }
    #[test]
    fn offline_recovery_rejects_duplicate_and_wrong_typed_fields() {
        let (host, payload) = fixture();
        let raw = payload.to_string().replacen("{", "{\"security_epoch\":2,", 1);
        assert!(validate(envelope(raw.as_bytes()), &host, 1000).is_err());
        let good = envelope(payload.to_string().as_bytes());
        let outer = good.as_str().unwrap().replacen("{", "{\"protocol_version\":2,", 1);
        assert!(validate(Value::String(outer), &host, 1000).is_err());
        for field in ["security_epoch","owner_user_id","expires_at","expected_enrollment_generation"] {
            let mut malformed = payload.clone();
            malformed[field] = Value::String("2".into());
            assert!(validate(envelope(malformed.to_string().as_bytes()), &host, 1000).is_err());
        }
    }
    #[test]
    fn offline_recovery_rejects_identity_or_service_substitution() {
        let (host, payload) = fixture();
        for field in ["audience","identity_server","identity_server_key","native_id","native_uuid","public_key"] {
            let mut substituted = payload.clone();
            substituted[field] = Value::String("untrusted".into());
            assert!(validate(envelope(substituted.to_string().as_bytes()), &host, 1000).is_err());
        }
    }
    #[test]
    fn offline_recovery_rejects_unbounded_or_unapproved_purposes() {
        let (host, payload) = fixture();
        assert!(validate(envelope(payload.to_string().as_bytes()), &host, 1180).is_err());
        assert!(validate(envelope(payload.to_string().as_bytes()), &host, 999).is_err());
        for (field, value) in [("purpose",json!("arbitrary-signing")),("kind",json!("retain_old_number")),
            ("expected_enrollment_generation",json!(1)),("nonce",json!("not-hex")),
            ("source_device_id",payload["device_id"].clone())] {
            let mut substituted = payload.clone(); substituted[field] = value;
            assert!(validate(envelope(substituted.to_string().as_bytes()), &host, 1000).is_err());
        }
        assert!(validate(json!({"challenge":"already-decoded-object"}), &host, 1000).is_err());
    }
}
