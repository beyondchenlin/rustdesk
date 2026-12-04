//! Current-user Windows Credential Manager; persistence is local to this machine.
use super::UNAVAILABLE;
use std::{ffi::c_void, ptr, sync::Mutex};

const GENERIC: u32 = 1;
const LOCAL_MACHINE: u32 = 2;
const NOT_FOUND: i32 = 1168;
const PREFIX: &str = "BKRemote.Account.v2/";
static STORE_LOCK: Mutex<()> = Mutex::new(());

#[repr(C)]
struct Credential {
    flags: u32,
    kind: u32,
    target: *mut u16,
    comment: *mut u16,
    written: [u32; 2],
    blob_size: u32,
    blob: *mut u8,
    persist: u32,
    attribute_count: u32,
    attributes: *mut c_void,
    alias: *mut u16,
    user: *mut u16,
}

#[link(name = "Advapi32")]
extern "system" {
    fn CredReadW(target: *const u16, kind: u32, flags: u32, out: *mut *mut Credential) -> i32;
    fn CredWriteW(credential: *const Credential, flags: u32) -> i32;
    fn CredDeleteW(target: *const u16, kind: u32, flags: u32) -> i32;
    fn CredEnumerateW(
        filter: *const u16,
        flags: u32,
        count: *mut u32,
        out: *mut *mut *mut Credential,
    ) -> i32;
    fn CredFree(buffer: *mut c_void);
}

struct Allocation(*mut c_void);
impl Drop for Allocation {
    fn drop(&mut self) {
        if !self.0.is_null() {
            unsafe { CredFree(self.0) };
        }
    }
}

fn wide(value: &str) -> Vec<u16> {
    value.encode_utf16().chain(Some(0)).collect()
}
fn target(scope: &str, key: &str) -> Vec<u16> {
    wide(&format!("{PREFIX}{scope}/{key}"))
}

pub fn read(scope: &str, key: &str) -> Result<Option<Vec<u8>>, &'static str> {
    let _guard = STORE_LOCK.lock().unwrap();
    let target = target(scope, key);
    let mut raw = ptr::null_mut();
    if unsafe { CredReadW(target.as_ptr(), GENERIC, 0, &mut raw) } == 0 {
        return if std::io::Error::last_os_error().raw_os_error() == Some(NOT_FOUND) {
            Ok(None)
        } else {
            Err(UNAVAILABLE)
        };
    }
    let _allocation = Allocation(raw.cast());
    if raw.is_null() {
        return Err(UNAVAILABLE);
    }
    let credential = unsafe { &*raw };
    if credential.kind != GENERIC
        || credential.blob_size == 0
        || credential.blob_size > 2560
        || credential.blob.is_null()
    {
        return Err(UNAVAILABLE);
    }
    let bytes =
        unsafe { std::slice::from_raw_parts_mut(credential.blob, credential.blob_size as usize) };
    let result = bytes.to_vec();
    bytes.fill(0);
    Ok(Some(result))
}

pub fn write(scope: &str, key: &str, bytes: &[u8]) -> Result<(), &'static str> {
    let _guard = STORE_LOCK.lock().unwrap();
    if bytes.is_empty() || bytes.len() > 2560 {
        return Err(UNAVAILABLE);
    }
    let mut target = target(scope, key);
    let mut user = wide("BK Remote account shortcut");
    let credential = Credential {
        flags: 0,
        kind: GENERIC,
        target: target.as_mut_ptr(),
        comment: ptr::null_mut(),
        written: [0; 2],
        blob_size: bytes.len() as u32,
        blob: bytes.as_ptr() as *mut u8,
        persist: LOCAL_MACHINE,
        attribute_count: 0,
        attributes: ptr::null_mut(),
        alias: ptr::null_mut(),
        user: user.as_mut_ptr(),
    };
    if unsafe { CredWriteW(&credential, 0) } == 0 {
        return Err(UNAVAILABLE);
    }
    Ok(())
}

pub fn remove(scope: &str, key: &str) -> Result<(), &'static str> {
    let _guard = STORE_LOCK.lock().unwrap();
    delete_target(&target(scope, key))
}

fn delete_target(target: &[u16]) -> Result<(), &'static str> {
    if unsafe { CredDeleteW(target.as_ptr(), GENERIC, 0) } == 0
        && std::io::Error::last_os_error().raw_os_error() != Some(NOT_FOUND)
    {
        return Err(UNAVAILABLE);
    }
    Ok(())
}

pub fn clear(scope: &str) -> Result<(), &'static str> {
    let _guard = STORE_LOCK.lock().unwrap();
    let filter = wide(&format!("{PREFIX}{scope}/*"));
    let mut count = 0;
    let mut rows = ptr::null_mut();
    if unsafe { CredEnumerateW(filter.as_ptr(), 0, &mut count, &mut rows) } == 0 {
        return if std::io::Error::last_os_error().raw_os_error() == Some(NOT_FOUND) {
            Ok(())
        } else {
            Err(UNAVAILABLE)
        };
    }
    let _allocation = Allocation(rows.cast());
    if count > 100_000 || (count != 0 && rows.is_null()) {
        return Err(UNAVAILABLE);
    }
    for index in 0..count {
        let row = unsafe { *rows.add(index as usize) };
        if row.is_null() {
            return Err(UNAVAILABLE);
        }
        let target = unsafe { (*row).target };
        if target.is_null() {
            return Err(UNAVAILABLE);
        }
        if unsafe { CredDeleteW(target, GENERIC, 0) } == 0
            && std::io::Error::last_os_error().raw_os_error() != Some(NOT_FOUND)
        {
            return Err(UNAVAILABLE);
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn account_secret_roundtrip_is_local_and_scope_isolated() {
        let scope = uuid::Uuid::new_v4().simple().to_string().repeat(2);
        let other = uuid::Uuid::new_v4().simple().to_string().repeat(2);
        let key = "1".repeat(64);
        write(&scope, &key, b"synthetic credential").unwrap();
        assert_eq!(
            read(&scope, &key).unwrap(),
            Some(b"synthetic credential".to_vec())
        );
        assert!(read(&other, &key).unwrap().is_none());
        clear(&other).unwrap();
        assert!(read(&scope, &key).unwrap().is_some());
        clear(&scope).unwrap();
        assert!(read(&scope, &key).unwrap().is_none());
    }
}
