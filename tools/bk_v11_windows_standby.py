#!/usr/bin/env python3
"""Read-only Windows candidate standby observer; never starts the product service.

This independent acceptance tool is deliberately outside the frozen product.
Process survival is not account renewal, native connectivity, or permission proof.
"""
import argparse
import base64
import ctypes
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone

VERSION = "1.5.3+75"
BRAND = "BK Remote"
INTERVAL = 15
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
RESOURCE_FUNCTION = r'''
function Get-VerifiedProcessResources($p) {
$result=[ordered]@{cpu_seconds=$null;working_bytes=$null;private_bytes=$null;handles=$null;threads=$null;resources='unknown'}
try{
$g=Get-Process -Id $p.ProcessId -ErrorAction Stop
# CIM creation time has microsecond precision. Match that resolution and the
# actual executable path before attributing resources to this process.
$sameCreated=($g.StartTime.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ss.ffffffZ') -eq $p.CreationDate.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ss.ffffffZ'))
$samePath=($g.Path -and [string]::Equals([IO.Path]::GetFullPath($g.Path),[IO.Path]::GetFullPath($p.ExecutablePath),[StringComparison]::OrdinalIgnoreCase))
if($sameCreated -and $samePath){
$result.cpu_seconds=$g.TotalProcessorTime.TotalSeconds;$result.working_bytes=$g.WorkingSet64
$result.private_bytes=$g.PrivateMemorySize64;$result.handles=$g.HandleCount;$result.threads=$g.Threads.Count
$result.resources='observed'
}
}catch{}
[pscustomobject]$result
}
'''


class Refused(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def stamp():
    return datetime.now(timezone.utc).isoformat()


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path, value):
    path = Path(path)
    pending = path.with_name(path.name + ".new")
    pending.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(pending, path)


def event(directory, kind, **fields):
    with (directory / "events.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"at": stamp(), "kind": kind, **fields}, ensure_ascii=False) + "\n")


def canonical(path):
    return os.path.normcase(os.path.realpath(path))


def relative_file(root, name):
    relative = PureWindowsPath(name)
    require(not relative.is_absolute() and not relative.drive and relative.parts
            and all(part not in (".", "..") and ":" not in part for part in relative.parts),
            "unsafe_bundle_relative_path")
    candidate = root.joinpath(*relative.parts)
    require(os.path.commonpath([canonical(root), canonical(candidate)]) == canonical(root),
            "bundle_path_escapes_installation")
    require(candidate.is_file(), "candidate_payload_file_missing")
    return candidate


def candidate_input(receipt_path, expected_tree):
    require(os.name == "nt", "windows_host_required")
    require(DIGEST.fullmatch(expected_tree) is not None, "source_tree_digest_required")
    receipt_path = Path(receipt_path)
    require(receipt_path.is_absolute() and receipt_path.is_file(), "completed_candidate_receipt_required")
    receipt = read_json(receipt_path)
    run = receipt_path.parent
    require((run / "exit-code.txt").is_file()
            and (run / "exit-code.txt").read_text().strip() == "0", "candidate_build_not_successful")
    require(receipt.get("version") == VERSION and receipt.get("source_tree_sha256") == expected_tree,
            "candidate_version_or_source_mismatch")
    require(DIGEST.fullmatch(receipt.get("source_manifest_sha256", "")) is not None,
            "candidate_source_manifest_required")
    installer = Path(receipt.get("path", ""))
    require(installer.is_absolute() and installer.is_file()
            and sha(installer) == receipt.get("sha256"), "candidate_installer_digest_mismatch")
    bundle_manifest = run / "windows-package/bundle-manifest.json"
    manifest = read_json(bundle_manifest)
    require(manifest.get("source_manifest_sha256") == receipt["source_manifest_sha256"],
            "bundle_source_mismatch")
    files = manifest.get("files", [])
    require(isinstance(files, list) and 2 <= len(files) <= 10000, "invalid_bundle_manifest")
    names = set()
    for item in files:
        name = item.get("path", "")
        require(isinstance(name, str) and name.casefold() not in names
                and DIGEST.fullmatch(item.get("sha256", "")) is not None,
                "invalid_or_duplicate_bundle_entry")
        names.add(name.casefold())
        original = relative_file(run / "windows-package/bundle", name)
        require(sha(original) == item["sha256"] and original.stat().st_size == item.get("bytes"),
                "candidate_bundle_digest_mismatch")
    require("bk remote.exe" in names and "librustdesk.dll" in names, "executable_and_native_library_required")
    return {"receipt_path": str(receipt_path), "receipt_sha256": sha(receipt_path),
            "installer_sha256": receipt["sha256"], "source_tree_sha256": expected_tree,
            "source_manifest_sha256": receipt["source_manifest_sha256"],
            "bundle_manifest_sha256": sha(bundle_manifest), "files": files, "version": VERSION}


def observe(service_name):
    """Collect only whitelisted OS metadata; command lines and private config never leave PowerShell."""
    require(re.fullmatch(r"[A-Za-z0-9 ._-]{1,80}", service_name) is not None, "invalid_service_name")
    script = RESOURCE_FUNCTION + r'''
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false)
$svc=Get-CimInstance Win32_Service -Filter "Name='__SERVICE__'"
if(-not $svc){[pscustomobject]@{service_exists=$false}|ConvertTo-Json -Compress;exit 0}
$exe=$null
if($svc.PathName -match '^"([^\"]+)"'){$exe=$Matches[1]}
elseif($svc.PathName -match '^(.+?\.exe)(?:\s|$)'){$exe=$Matches[1]}
$locations=@()
$keys=@('Registry::HKEY_LOCAL_MACHINE\Software\BK Remote\InstallState\BK Remote',
'Registry::HKEY_LOCAL_MACHINE\Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Uninstall\BK Remote',
'Registry::HKEY_LOCAL_MACHINE\Software\Microsoft\Windows\CurrentVersion\Uninstall\BK Remote')
foreach($key in $keys){try{$v=Get-ItemProperty -LiteralPath $key -Name InstallLocation -ErrorAction Stop
if($v.InstallLocation){$locations+=[string]$v.InstallLocation}}catch{}}
$version=$null;$processes=@();$processQuery='unknown';$boot=$null
if($exe -and (Test-Path -LiteralPath $exe -PathType Leaf)){
$v=(Get-Item -LiteralPath $exe).VersionInfo
$version=[pscustomobject]@{product_name=$v.ProductName;file_description=$v.FileDescription;file_version=$v.FileVersion;product_version=$v.ProductVersion}
try{
$all=Get-CimInstance Win32_Process -Filter "Name='$([IO.Path]::GetFileName($exe).Replace("'","''"))'"
foreach($p in $all){if($p.ExecutablePath -and [string]::Equals([IO.Path]::GetFullPath($p.ExecutablePath),[IO.Path]::GetFullPath($exe),[StringComparison]::OrdinalIgnoreCase)){
$r=Get-VerifiedProcessResources $p
$processes+=[pscustomobject]@{pid=[int]$p.ProcessId;parent_pid=[int]$p.ParentProcessId;path=$p.ExecutablePath;created_at=$p.CreationDate.ToUniversalTime().ToString('o');session_id=[int]$p.SessionId;cpu_seconds=$r.cpu_seconds;working_bytes=$r.working_bytes;private_bytes=$r.private_bytes;handles=$r.handles;threads=$r.threads;resources=$r.resources}
}}
$processQuery='observed'}catch{}
}
try{$boot=(Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime().ToString('o')}catch{}
[pscustomobject]@{service_exists=$true;service_name=$svc.Name;service_state=[string]$svc.State;service_pid=[int]$svc.ProcessId;service_is_system=($svc.StartName -eq 'LocalSystem');executable_path=$exe;install_locations=$locations;version=$version;process_query=$processQuery;processes=$processes;boot_at=$boot}|ConvertTo-Json -Depth 7 -Compress
'''.replace("__SERVICE__", service_name)
    system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    powershell = system_root / "System32/WindowsPowerShell/v1.0/powershell.exe"
    env = dict(os.environ)
    env["PSModulePath"] = str(powershell.parent / "Modules")
    for key in list(env):
        if key.lower() == "psmodulepath" and key != "PSModulePath":
            del env[key]
    result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand",
                             base64.b64encode(script.encode("utf-16le")).decode("ascii")],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                            timeout=40, creationflags=subprocess.CREATE_NO_WINDOW)
    require(result.returncode == 0, "os_observation_unavailable")
    try:
        return json.loads(result.stdout.decode("utf-8-sig"))
    except (ValueError, UnicodeError):
        raise Refused("os_observation_invalid") from None


def installed_state(candidate, service_name, previous=None):
    state = observe(service_name)
    require(state.get("service_exists"), "candidate_receiver_service_not_installed")
    require(state.get("service_state") == "Running", "receiver_service_not_running_no_auto_start")
    require(state.get("service_is_system") is True, "receiver_system_service_identity_not_verified")
    executable = Path(state.get("executable_path") or "")
    require(executable.is_absolute() and executable.name == "BK Remote.exe", "installed_executable_path_invalid")
    root = executable.parent
    require(any(canonical(location) == canonical(root) for location in state.get("install_locations", [])),
            "service_and_installed_directory_mismatch_or_unknown")
    version = state.get("version") or {}
    require(version.get("product_name") == BRAND and version.get("file_description") == BRAND
            and version.get("file_version") == VERSION and version.get("product_version") == VERSION,
            "installed_version_is_not_candidate")
    processes = state.get("processes") or []
    require(state.get("process_query") == "observed"
            and any(p.get("pid") == state.get("service_pid") for p in processes),
            "actual_service_process_path_not_verified")
    require(state.get("boot_at") is not None, "system_boot_identity_unknown")
    identities = sorted((p["pid"], p["created_at"], canonical(p["path"])) for p in processes)
    if previous is not None:
        require(canonical(root) == previous["installation_directory"]
                and identities == [tuple(x) for x in previous["process_identities"]]
                and state["boot_at"] == previous["boot_at"], "running_candidate_or_boot_identity_changed")
    metadata = {}
    for item in candidate["files"]:
        path = relative_file(root, item["path"])
        stat = path.stat()
        entry = [stat.st_size, stat.st_mtime_ns]
        if previous is not None:
            require(entry == previous["file_metadata"].get(item["path"]), "installed_candidate_file_changed")
        # Always hash the executable, native libraries, AOT code and runtime data.
        # All other payload files are hashed at entry and again at final completion.
        if previous is None or path.suffix.lower() in (".exe", ".dll", ".so", ".bin", ".dat"):
            require(sha(path) == item["sha256"] and stat.st_size == item["bytes"],
                    "installed_candidate_digest_mismatch")
        metadata[item["path"]] = entry
    identity = {"installation_directory": canonical(root), "process_identities": identities,
                "boot_at": state["boot_at"], "file_metadata": metadata}
    state.update({"account_refresh": "unknown_not_observed", "native_online": "unknown_not_observed",
                  "screen_permission": "unknown_not_observed", "input_permission": "unknown_not_observed",
                  "file_permission": "unknown_not_observed", "real_maintenance_session": "unknown_not_observed"})
    return state, identity


def process_identity(pid):
    """Read process creation identity without signalling a potentially reused PID."""
    if os.name != "nt":
        return {"state": "unknown"}
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return {"state": "missing" if ctypes.get_last_error() == 87 else "unknown"}
    try:
        code = wintypes.DWORD()
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or not kernel.GetProcessTimes(handle, *(ctypes.byref(x) for x in times)):
            return {"state": "unknown"}
        created = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        return {"state": "running" if code.value == 259 else "exited", "creation_filetime": created,
                "exit_code": None if code.value == 259 else code.value}
    finally:
        kernel.CloseHandle(handle)


def save_status(directory, status):
    status["updated_at"] = stamp()
    write_json(directory / "status.json", status)


def queried_status(status, observed):
    """Never present a stale recorded observing state as an active sampler."""
    result = dict(status)
    expected = status.get("process_identity", {}).get("creation_filetime")
    actual = observed.get("creation_filetime")
    identity_matches = expected is not None and actual == expected
    result["current_sampler_process"] = observed
    if status.get("state") in ("observing", "preflight", "pending_preflight", "launched_pending_worker_preflight"):
        if observed.get("state") == "running" and identity_matches:
            return result
        result["recorded_state"] = status["state"]
        definitely_stopped = (observed.get("state") in ("missing", "exited")
                              or (actual is not None and expected is not None and actual != expected))
        result["state"] = "interrupted" if definitely_stopped else "unknown"
        result["status_reason"] = "sampler_exited_or_process_reused" if definitely_stopped else "sampler_identity_unavailable"
    return result


def worker(directory):
    config = read_json(directory / "request.json")
    status = {"job_id": config["job_id"], "state": "preflight", "pid": os.getpid(),
              "process_identity": process_identity(os.getpid()), "requested_at": config["requested_at"],
              "formal_started_at": None, "ended_at": None, "sample_count": 0, "exit_code": None,
              "planned_end_at": None,
              "formal_acceptance_pass": False, "observation_window_complete": False,
              "tool_sha256": sha(__file__), "source_tree_sha256": config["expected_tree"],
              "duration_seconds": config["duration_seconds"], "interval_seconds": INTERVAL,
              "samples_path": str(directory / "samples.jsonl"), "events_path": str(directory / "events.jsonl"),
              "worker_log_path": str(directory / "worker.log")}
    save_status(directory, status)
    exit_code = 2
    try:
        require(24 * 3600 <= config["duration_seconds"] <= 168 * 3600,
                "formal_window_must_be_24_to_168_hours")
        require(status["tool_sha256"] == config["tool_sha256"], "sampler_source_changed")
        require(status["process_identity"].get("state") == "running", "sampler_creation_identity_unknown")
        candidate = candidate_input(config["receipt"], config["expected_tree"])
        sample, baseline = installed_state(candidate, config["service_name"])
        write_json(directory / "verified-inputs.json", {"candidate": candidate, "installation": baseline})
        if (directory / "stop-request.json").exists():
            raise Refused("stopped_before_formal_start")
        start = time.monotonic()
        wall = time.time()
        previous_mono, previous_wall = start, wall
        started_at = datetime.now(timezone.utc)
        status.update(state="observing", formal_started_at=started_at.isoformat(),
                      planned_end_at=(started_at + timedelta(seconds=config["duration_seconds"])).isoformat())
        event(directory, "formal_observation_started", job_id=config["job_id"])
        while True:
            current_mono, current_wall = time.monotonic(), time.time()
            require(current_mono - previous_mono <= INTERVAL * 3, "observation_gap_exceeded")
            require(abs((current_wall - previous_wall) - (current_mono - previous_mono)) <= 5,
                    "wall_clock_changed")
            if (directory / "stop-request.json").exists():
                status["state"] = "stopped_by_request"
                exit_code = 3
                break
            observed_start = time.monotonic()
            sample, _ = installed_state(candidate, config["service_name"], baseline)
            elapsed = time.monotonic() - start
            sample.update(at=stamp(), elapsed_seconds=elapsed, observer_seconds=time.monotonic() - observed_start)
            with (directory / "samples.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(sample, ensure_ascii=False) + "\n")
            status.update(sample_count=status["sample_count"] + 1, elapsed_seconds=elapsed)
            save_status(directory, status)
            if elapsed >= config["duration_seconds"]:
                # Rehash the entire installed payload before recording a completed OS window.
                _, final_identity = installed_state(candidate, config["service_name"])
                require(final_identity == baseline, "final_candidate_identity_changed")
                require(time.monotonic() - current_mono <= INTERVAL * 3, "final_observation_gap_exceeded")
                status.update(state="observation_window_complete", observation_window_complete=True)
                exit_code = 0
                break
            previous_mono, previous_wall = current_mono, current_wall
            next_tick = current_mono + INTERVAL
            while time.monotonic() < next_tick and not (directory / "stop-request.json").exists():
                time.sleep(min(1, max(0, next_tick - time.monotonic())))
    except Refused as error:
        status.update(state="abnormal" if status["formal_started_at"] else "refused", reason=str(error))
        event(directory, "observation_refused_or_interrupted", reason=str(error))
    except Exception as error:
        # Avoid recording arbitrary exception text, command arguments or environment data.
        status.update(state="abnormal" if status["formal_started_at"] else "refused",
                      reason="observer_unavailable", error_type=type(error).__name__)
        event(directory, "observer_unavailable", error_type=type(error).__name__)
    finally:
        status.update(ended_at=stamp(), exit_code=exit_code)
        save_status(directory, status)
        (directory / "exit-code.txt").write_text(str(exit_code) + "\n", encoding="ascii")
        event(directory, "observer_ended", state=status["state"], exit_code=exit_code)
    return exit_code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("preflight", "start"):
        action = sub.add_parser(name)
        action.add_argument("--candidate-receipt", required=True)
        action.add_argument("--expected-source-tree", required=True)
        action.add_argument("--service-name", default=BRAND)
        action.add_argument("--output", required=True)
        if name == "start":
            action.add_argument("--duration-hours", type=int, default=24)
    for name in ("status", "stop", "_run"):
        sub.add_parser(name).add_argument("--output", required=True)
    args = parser.parse_args()
    directory = Path(args.output)
    require(directory.is_absolute(), "absolute_result_directory_required")
    if args.command == "_run":
        return worker(directory)
    if args.command in ("status", "stop"):
        if (directory / "status.json").is_file():
            status = read_json(directory / "status.json")
        else:
            request = read_json(directory / "request.json")
            launcher = read_json(directory / "launcher.json") if (directory / "launcher.json").is_file() else {}
            status = {"job_id": request["job_id"], "state": "pending_preflight",
                      "pid": launcher.get("worker_pid"), "process_identity": launcher.get("worker_identity", {}),
                      "formal_started_at": None, "formal_acceptance_pass": False}
        if args.command == "stop":
            write_json(directory / "stop-request.json", {"job_id": status["job_id"], "requested_at": stamp()})
            print(json.dumps({"job_id": status["job_id"], "stop_requested": True, "target_service_unchanged": True}))
        else:
            observed = process_identity(status["pid"]) if status.get("pid") else {"state": "not_started"}
            print(json.dumps(queried_status(status, observed), ensure_ascii=False))
        return 0
    directory.mkdir(parents=True, exist_ok=False)
    request = {"job_id": str(uuid.uuid4()), "requested_at": stamp(),
               "receipt": args.candidate_receipt, "expected_tree": args.expected_source_tree,
               "service_name": args.service_name, "tool_sha256": sha(__file__),
               "duration_seconds": getattr(args, "duration_hours", 24) * 3600}
    write_json(directory / "request.json", request)
    try:
        require(24 * 3600 <= request["duration_seconds"] <= 168 * 3600, "formal_window_must_be_24_to_168_hours")
        candidate = candidate_input(request["receipt"], request["expected_tree"])
        state, identity = installed_state(candidate, request["service_name"])
        result = {"job_id": request["job_id"], "state": "preflight_passed", "observed_at": stamp(),
                  "formal_started_at": None, "formal_acceptance_pass": False,
                  "candidate": candidate, "installation": identity, "os_observation": state}
        write_json(directory / "preflight.json", result)
    except Exception as error:
        result = {"job_id": request["job_id"], "state": "refused", "observed_at": stamp(),
                  "formal_started_at": None, "sample_count": 0, "exit_code": 2,
                  "formal_acceptance_pass": False,
                  "reason": str(error) if isinstance(error, Refused) else "preflight_unavailable",
                  "error_type": type(error).__name__}
        write_json(directory / "preflight.json", result)
        write_json(directory / "status.json", result)
        (directory / "exit-code.txt").write_text("2\n", encoding="ascii")
        print(json.dumps(result, ensure_ascii=False))
        return 2
    if args.command == "preflight":
        write_json(directory / "status.json", result)
        print(json.dumps({"job_id": request["job_id"], "state": "preflight_passed", "formal_started_at": None}))
        return 0
    # The child repeats all gates before starting its monotonic observation window.
    with (directory / "worker.log").open("xb") as log:
        child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "_run", "--output", str(directory)],
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                 creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
                                 close_fds=True)
    launcher = {"job_id": request["job_id"], "worker_pid": child.pid,
                "worker_identity": process_identity(child.pid), "launched_at": stamp(),
                "state": "launched_pending_worker_preflight"}
    write_json(directory / "launcher.json", launcher)
    print(json.dumps(launcher))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Refused, FileNotFoundError, FileExistsError, ValueError) as error:
        print(json.dumps({"state": "refused", "reason": str(error) if isinstance(error, Refused)
                          else "invalid_or_unavailable_result_path", "error_type": type(error).__name__}))
        sys.exit(2)
