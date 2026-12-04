use super::UNAVAILABLE;
use jni::{
    objects::{GlobalRef, JClass, JObject, JString, JValue},
    JNIEnv, JavaVM,
};
use serde_json::{json, Value};
use std::sync::Mutex;

static STORE: Mutex<Option<(JavaVM, GlobalRef)>> = Mutex::new(None);

#[no_mangle]
pub extern "system" fn Java_ffi_FFI_setAccountCredentialStore(
    env: JNIEnv,
    _: JClass,
    store: JObject,
) {
    let initialized = env
        .get_java_vm()
        .and_then(|vm| env.new_global_ref(store).map(|object| (vm, object)));
    if let Ok(value) = initialized {
        *STORE.lock().unwrap() = Some(value);
    }
}

fn call(request: Value) -> Result<Value, &'static str> {
    let store = STORE.lock().unwrap();
    let (vm, object) = store.as_ref().ok_or(UNAVAILABLE)?;
    let mut env = vm
        .attach_current_thread_as_daemon()
        .map_err(|_| UNAVAILABLE)?;
    let result = env.with_local_frame(4, |env| -> jni::errors::Result<String> {
        let request = env.new_string(request.to_string())?;
        let value = env
            .call_method(
                object,
                "request",
                "(Ljava/lang/String;)Ljava/lang/String;",
                &[JValue::Object(&JObject::from(request))],
            )?
            .l()?;
        let value = JString::from(value);
        let text = env.get_string(&value)?;
        Ok(text.into())
    });
    if result.is_err() && env.exception_check().unwrap_or(false) {
        let _ = env.exception_clear();
    }
    let result: Value =
        serde_json::from_str(&result.map_err(|_| UNAVAILABLE)?).map_err(|_| UNAVAILABLE)?;
    if result.get("ok").and_then(Value::as_bool) != Some(true) {
        return Err(UNAVAILABLE);
    }
    Ok(result)
}

pub fn read(scope: &str, key: &str) -> Result<Option<Vec<u8>>, &'static str> {
    let response = call(json!({"op":"read", "scope":scope, "key":key}))?;
    match response.get("value").and_then(Value::as_str) {
        None => Ok(None),
        Some(value) => hbb_common::sodiumoxide::base64::decode(
            value,
            hbb_common::sodiumoxide::base64::Variant::Original,
        )
        .map(Some)
        .map_err(|_| UNAVAILABLE),
    }
}

pub fn write(scope: &str, key: &str, bytes: &[u8]) -> Result<(), &'static str> {
    call(json!({"op":"write", "scope":scope, "key":key,
        "value":hbb_common::sodiumoxide::base64::encode(bytes, hbb_common::sodiumoxide::base64::Variant::Original)})).map(|_| ())
}

pub fn remove(scope: &str, key: &str) -> Result<(), &'static str> {
    call(json!({"op":"remove", "scope":scope, "key":key})).map(|_| ())
}

pub fn clear(scope: &str) -> Result<(), &'static str> {
    call(json!({"op":"clear", "scope":scope})).map(|_| ())
}
