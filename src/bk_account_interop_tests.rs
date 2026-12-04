//! Explicitly enabled cross-language tests against the isolated Go HTTP fixture.
//! No real account, receiver service, saved password, or production database is used.
use super::*;
use hbb_common::sodiumoxide::crypto::sign;
use std::{collections::HashMap, io::Read, path::PathBuf, time::SystemTime};

fn field<'a>(value: &'a Value, name: &str) -> &'a str {
    value
        .get(name)
        .and_then(Value::as_str)
        .expect("missing fixture field")
}
fn now() -> u64 {
    SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap()
        .as_secs()
}
fn account(fixture: &Value, method: &str, path: &str, body: Option<Value>) -> (u64, Value) {
    let raw = crate::bk_account_transport::request(
        &json!({
            "audience":field(fixture,"origin"),"token":field(fixture,"access_token"),
            "method":method,"path":path,"body":body.map(|body| body.to_string()),
        })
        .to_string(),
    );
    let parsed: Value = serde_json::from_str(&raw).expect("invalid native transport envelope");
    assert!(
        parsed.get("ok").and_then(Value::as_bool) == Some(true),
        "native account transport rejected fixture"
    );
    let data = parsed.get("data").expect("missing native transport data");
    let status = data
        .get("status_code")
        .and_then(Value::as_u64)
        .expect("missing HTTP status");
    let body = serde_json::from_str(field(data, "body")).expect("invalid account JSON");
    (status, body)
}
fn success(fixture: &Value, method: &str, path: &str, body: Option<Value>) -> Value {
    let (status, value) = account(fixture, method, path, body);
    assert!(
        (200..300).contains(&status),
        "account fixture operation failed with status {status}"
    );
    value
}
fn device(fixture: &Value, action: &str, body: Value) -> (u16, Value) {
    assert!(matches!(action, "refresh-challenges" | "refresh"));
    let origin = field(fixture, "origin");
    crate::bk_account_transport::validate_device_route(origin, false)
        .expect("device fixture route rejected");
    let client = crate::bk_account_transport::native_client(origin, &None)
        .expect("device HTTP client unavailable");
    let response = client
        .post(format!("{origin}/api/bk/v2/device-session/{action}"))
        .header("X-BK-Protocol-Version", "2")
        .json(&body)
        .send()
        .expect("device fixture request failed");
    let status = response.status().as_u16();
    let mut bytes = Vec::new();
    response
        .take(16385)
        .read_to_end(&mut bytes)
        .expect("device fixture response unreadable");
    assert!(bytes.len() <= 16384, "device response exceeded limit");
    let value = serde_json::from_slice(&bytes).expect("invalid device JSON");
    bytes.fill(0);
    (status, value)
}
fn refresh_request(credentials: &Value, request_id: &str) -> Value {
    json!({"protocol_version":2,"service_domain_id":credentials["service_domain_id"],
        "device_id":credentials["device_id"],"lease_id":credentials["lease_id"],
        "enrollment_generation":credentials["enrollment_generation"],
        "request_id":request_id,"refresh_token":credentials["refresh_token"]})
}
fn rotate(
    fixture: &Value,
    credentials: &Value,
    request_id: &str,
    secret: &[u8],
    public: &[u8],
) -> Value {
    let mut request = refresh_request(credentials, request_id);
    let (status, challenge) = device(fixture, "refresh-challenges", request.clone());
    assert!(
        status == 201,
        "refresh challenge rejected with status {status}"
    );
    let (id, signature) = crate::bk_device_session::sign_refresh_fixture(
        &challenge,
        field(fixture, "origin"),
        credentials.clone(),
        &request,
        secret,
        public,
        now(),
    )
    .expect("production native challenge validator rejected actual backend challenge");
    request["challenge_id"] = json!(id);
    request["signature"] = json!(signature);
    let (status, result) = device(fixture, "refresh", request);
    assert!(
        status == 200,
        "device rotation rejected with status {status}"
    );
    crate::bk_device_session::validate_renewal_fixture(credentials.clone(), result.clone())
        .expect("production native credential validator rejected actual renewal");
    result
}
struct LocalSessionCleanup;
impl Drop for LocalSessionCleanup {
    fn drop(&mut self) {
        let _ = clear_current();
        for name in [
            "access_token",
            "user_info",
            "bk-account-session-origin",
            "bk-account-session-domain",
            "bk-service-domain-id",
        ] {
            LocalConfig::set_option(name.into(), String::new());
        }
    }
}

#[test]
#[ignore = "requires the isolated real Go HTTP fixture and an explicit environment variable"]
fn bk_v2_real_http_native_interoperability() {
    let root = PathBuf::from(
        std::env::var_os("BK_REMOTE_NATIVE_INTEROP_DIR")
            .expect("explicit isolated fixture directory required"),
    );
    assert!(
        root.is_absolute() && root.join("ready.txt").is_file(),
        "fixture not ready"
    );
    assert!(
        hbb_common::config::APP_NAME
            .read()
            .unwrap()
            .starts_with("RustDeskV2Test"),
        "refusing non-isolated application configuration"
    );
    let mut bytes = std::fs::read(root.join("native-fixture-private.json"))
        .expect("private fixture unavailable");
    let fixture: Value = serde_json::from_slice(&bytes).expect("invalid private fixture");
    bytes.fill(0);
    assert!(
        field(&fixture, "origin") == "http://127.0.0.1:21149",
        "refusing a non-fixture endpoint"
    );
    let mut options = HashMap::new();
    for (option, field_name) in [
        ("api-server", "origin"),
        ("custom-rendezvous-server", "identity_server"),
        ("key", "identity_server_key"),
    ] {
        options.insert(option.to_owned(), field(&fixture, field_name).to_owned());
    }
    // Seed the isolated profile before initialization, as a newly provisioned
    // test profile would be configured. Do not change the trusted identity
    // server/key through the route-edit API after the profile is active.
    hbb_common::config::Config::set_options_checked(options.clone())
        .expect("isolated initial profile settings could not be persisted");
    crate::bk_profiles::initialize_isolated_fixture()
        .expect("isolated profile initialization failed");
    crate::ui_interface::try_set_options(options)
        .expect("isolated outbound options unavailable");
    let settings = crate::bk_service_settings::cached_account()
        .expect("isolated account settings unavailable");
    assert_eq!(settings.account_origin().unwrap(), field(&fixture, "origin"));
    assert_eq!(settings.option("custom-rendezvous-server"), field(&fixture, "identity_server"));
    assert_eq!(settings.option("key"), field(&fixture, "identity_server_key"));
    LocalConfig::set_option(
        "access_token".into(),
        field(&fixture, "access_token").into(),
    );
    LocalConfig::set_option(
        "user_info".into(),
        json!({"id":fixture["user_id"],"name":fixture["username"]}).to_string(),
    );
    LocalConfig::set_option(
        "bk-account-session-origin".into(),
        field(&fixture, "origin").into(),
    );
    LocalConfig::set_option(
        "bk-account-session-domain".into(),
        field(&fixture, "service_domain_id").into(),
    );
    LocalConfig::set_option(
        "bk-service-domain-id".into(),
        field(&fixture, "service_domain_id").into(),
    );
    let _cleanup = LocalSessionCleanup;
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .unwrap();
    assert!(
        runtime.block_on(crate::ipc::connect(200, "")).is_err(),
        "fixture must have no receiving service"
    );
    let capabilities = success(&fixture, "GET", "/api/bk/v2/capabilities", None);
    assert!(
        capabilities["protocol_version"] == 2
            && capabilities["service_domain_id"] == fixture["service_domain_id"]
    );
    assert!(
        capabilities["identity_server"] == fixture["identity_server"]
            && capabilities["identity_server_key"] == fixture["identity_server_key"]
    );

    let request_id = uuid::Uuid::new_v4().to_string();
    let enrollment = json!({"protocol_version":2,"service_domain_id":fixture["service_domain_id"],
        "id":fixture["native_id"],"uuid":fixture["native_uuid"],"pk":fixture["public_key"],
        "request_id":request_id,"operation":"enroll","device_id":"","expected_generation":0,"recovery_approval_id":""});
    let issued = success(
        &fixture,
        "POST",
        "/api/bk/v2/devices/enrollment-tokens",
        Some(enrollment),
    );
    let token_request = json!({"protocol_version":2,"service_domain_id":fixture["service_domain_id"],
        "deployment_token":issued["deployment_token"]});
    let challenge = success(
        &fixture,
        "POST",
        "/api/bk/v2/devices/challenges",
        Some(token_request.clone()),
    );
    let signing_payload = crate::decode64(field(&challenge, "signing_payload"))
        .expect("invalid signing payload encoding");
    let expected = json!({"purpose":"bk-remote-device-enrollment-v2","audience":fixture["origin"],
        "service_domain_id":fixture["service_domain_id"],"user_id":fixture["user_id"],
        "session_hash":digest(field(&fixture,"access_token").as_bytes()),
        "token_hash":digest(field(&issued,"deployment_token").as_bytes()),
        "id":fixture["native_id"],"uuid":fixture["native_uuid"],"pk":fixture["public_key"],
        "device_id":"","operation":"enroll","expected_generation":0,"recovery_approval_id":"",
        "request_id":request_id,"challenge_id":challenge["challenge_id"]});
    crate::bk_remote::validate_v2_enrollment(&signing_payload, &expected, now())
        .expect("production native enrollment validator rejected actual backend challenge");
    let mut secret = crate::decode64(field(&fixture, "private_key"))
        .expect("invalid synthetic private key encoding");
    let public = crate::decode64(field(&fixture, "public_key"))
        .expect("invalid synthetic public key encoding");
    let secret_key =
        sign::SecretKey::from_slice(&secret).expect("invalid synthetic private key size");
    let signature = crate::encode64(sign::sign_detached(&signing_payload, &secret_key).to_bytes());
    let mut proof = token_request;
    proof["challenge_id"] = challenge["challenge_id"].clone();
    proof["signature"] = json!(signature);
    let enrolled = success(&fixture, "POST", "/api/bk/v2/devices/enroll", Some(proof));
    let credentials = enrolled
        .get("credentials")
        .expect("missing device credentials");
    let device_id = field(credentials, "device_id");
    assert!(
        credentials["service_domain_id"] == fixture["service_domain_id"]
            && credentials["public_key"] == fixture["public_key"]
    );
    let access_expiry = credentials["access_expires_at"]
        .as_u64()
        .expect("missing device access expiry");
    // Compare server-issued expiry against the same server's clock. Windows and
    // the actual service host must not be assumed to share sub-second clock reads.
    let clock_probe = success(
        &fixture,
        "POST",
        "/api/bk/v2/devices/resolve",
        Some(json!({
            "protocol_version":2,"service_domain_id":fixture["service_domain_id"],"device_id":device_id
        })),
    );
    let server_time = clock_probe["server_time"]
        .as_u64()
        .expect("missing server clock");
    let client_server_clock_delta = now() as i64 - server_time as i64;
    let remaining_access = access_expiry.checked_sub(server_time).unwrap_or(0);
    assert!(
        remaining_access > 880 && remaining_access <= 900,
        "unexpected server-relative access lifetime: {remaining_access} seconds"
    );
    let rotation_id = uuid::Uuid::new_v4().to_string();
    let rotated = rotate(&fixture, credentials, &rotation_id, &secret, &public);
    assert!(
        rotated["refresh_token"] != credentials["refresh_token"],
        "refresh token did not rotate"
    );
    // Simulate a committed response being lost: repeat the persisted request and
    // old token, with a new challenge and a new proof of the same private key.
    let recovered = rotate(&fixture, credentials, &rotation_id, &secret, &public);
    assert!(
        recovered == rotated,
        "rotation recovery changed the committed result"
    );
    let (status, _) = device(
        &fixture,
        "refresh-challenges",
        refresh_request(credentials, &uuid::Uuid::new_v4().to_string()),
    );
    assert!(
        status >= 400,
        "old refresh token accepted for a different rotation"
    );
    secret.fill(0);

    let list = success(
        &fixture,
        "GET",
        &format!(
            "/api/bk/v2/devices?service_domain_id={}",
            field(&fixture, "service_domain_id")
        ),
        None,
    );
    assert!(
        list.get("data")
            .or_else(|| list.get("devices"))
            .or_else(|| list.get("list"))
            .is_some(),
        "device listing schema unavailable"
    );
    let prepared = prepare(Request {
        op: "prepare".into(),
        request_id: Some(uuid::Uuid::new_v4().to_string()),
        service_domain_id: Some(field(&fixture, "service_domain_id").into()),
        device_id: Some(device_id.into()),
    })
    .expect("pure controller could not resolve a device without its own receiving service");
    let attempt = claim(
        field(&prepared, "login_method"),
        field(&prepared, "native_id"),
    )
    .expect("missing native ticket");
    {
        // Reproduce a mixed principal without touching a real account or vault.
        // Even with the same token/epoch/domain, another user cannot use this scope.
        let _session = crate::bk_remote::ACCOUNT_SESSION_WRITE.lock().unwrap();
        let original_user = LocalConfig::get_option("user_info");
        let mut changed: Value = serde_json::from_str(&original_user).unwrap();
        changed["id"] = json!(fixture["user_id"].as_u64().unwrap() + 1);
        LocalConfig::set_option("user_info".into(), changed.to_string());
        assert!(
            attempt.current().is_err(),
            "mixed account principal accepted an old vault scope"
        );
        LocalConfig::set_option("user_info".into(), original_user);
        attempt
            .current()
            .expect("restored isolated principal rejected");
    }
    let previous_generation = crate::bk_account_auth::generation();
    {
        let _session = crate::bk_remote::ACCOUNT_SESSION_WRITE.lock().unwrap();
        // A later same-token login generation must survive an old failure response.
        crate::bk_account_auth::invalidate();
    }
    assert!(
        !crate::bk_remote::clear_session_if_current(
            field(&fixture, "access_token"),
            field(&fixture, "origin"),
            Some(previous_generation)
        ),
        "a stale generation cleared a later same-token session"
    );
    assert!(
        LocalConfig::get_option("access_token") == field(&fixture, "access_token"),
        "conditional cleanup removed the current fixture session"
    );
    let resolution = attempt.resolution().expect("invalid native resolution");
    assert!(
        resolution.native_id == field(&fixture, "native_id")
            && resolution.public_key == field(&fixture, "public_key")
    );
    assert!(
        attempt.verified().is_err(),
        "HTTP resolution falsely established a native peer identity"
    );
    let authorized = attempt
        .call("/api/bk/v2/devices/authorize", Some(&resolution.context_id))
        .expect("actual backend rejected final native authorization");
    assert!(
        resolution.same_target(&authorized),
        "backend changed identity at authorization"
    );
    assert!(
        attempt
            .call("/api/bk/v2/devices/authorize", Some(&resolution.context_id))
            .is_err(),
        "authorization context replay accepted"
    );
    assert!(
        attempt.verified().is_err(),
        "API authorization falsely established a native peer identity"
    );
    attempt.cancel();

    std::fs::write(root.join("native-results.json"),serde_json::to_vec_pretty(&json!({
        "completed_at_unix":now(),"native_configuration_isolated":true,
        "server_relative_access_remaining_seconds":remaining_access,
        "client_server_clock_delta_seconds":client_server_clock_delta,
        "controller_without_receiving_service":true,"trusted_capabilities":true,
        "native_enrollment_signature_validated":true,"background_refresh_signature_validated":true,
        "lost_rotation_response_recovered_with_fresh_proof":true,"old_refresh_different_request_rejected":true,
        "stable_device_resolve_and_final_authorization":true,"one_use_authorization_context":true,
        "mixed_account_principal_rejected":true,"stale_same_token_logout_rejected":true,
        "http_response_does_not_authenticate_native_peer":true,
        "scope":"Actual isolated HTTP, Go routes and SQLite; production Rust validators and outbound transport. Physical remote control and long-running background hosting are not exercised."
    })).unwrap()).expect("cannot persist non-secret interoperability evidence");
}
