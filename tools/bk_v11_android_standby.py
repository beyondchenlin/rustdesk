#!/usr/bin/env python3
"""Read-only Android standby observation; never starts the target or grants access."""
import argparse
import ctypes
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
import uuid

PACKAGE = "com.bkremote.client"
VERSION = "1.5.3"
VERSION_CODE = 2075
CERT = "b2d06798be164a0bec891e423d5cc6a6e964ddb8f29246bc9fbafb38043c6835"
SOURCE_TREE = "d19d6137d1144b9f9984c38bcd07550a08571d13d820f5ea115037cdb2a613de"
UNKNOWN = {
    "account_refresh": "unknown", "native_online": "unknown",
    "screen_permission": "unknown", "input_permission": "unknown",
    "file_permission": "unknown", "real_session": "unknown",
}
HEX = re.compile(r"^[0-9a-f]{64}$")
REMOTE_APK = re.compile(r"^/data/app/[A-Za-z0-9_./+=~-]+\.apk$")
SERIAL = re.compile(r"^[A-Za-z0-9._:-]{1,200}$")


class Refusal(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def pairs(values):
    result = {}
    for key, value in values:
        if key in result:
            raise Refusal("duplicate_json_field")
        result[key] = value
    return result


def read_json(path, limit=65536):
    if Path(path).stat().st_size > limit:
        raise Refusal("json_input_too_large")
    with open(path, encoding="utf-8") as stream:
        return json.load(stream, object_pairs_hook=pairs)


def save(path, value):
    path = Path(path)
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    with tmp.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)


def append(path, value):
    with Path(path).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n")
        stream.flush()


def absolute_file(value):
    path = Path(value)
    if not path.is_absolute() or not path.is_file():
        raise Refusal("absolute_existing_input_required")
    return path.resolve()


def run(command, label, optional=False, timeout=12):
    child_env = os.environ.copy()
    for key in ("JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS", "CLASSPATH"):
        child_env.pop(key, None)
    try:
        result = subprocess.run(
            [str(x) for x in command], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding="utf-8", errors="replace", timeout=timeout,
            env=child_env, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        if optional:
            return None
        raise Refusal(label + "_unavailable") from None
    if result.returncode or len(result.stdout) > 2 * 1024 * 1024:
        if optional:
            return None
        raise Refusal(label + "_failed")
    return result.stdout


def adb(cfg, *args, optional=False, timeout=12):
    # Requiring an existing local bridge avoids requesting daemon startup.
    try:
        with socket.create_connection(("127.0.0.1", cfg["adb_port"]), timeout=1):
            pass
    except OSError:
        if optional:
            return None
        raise Refusal("adb_server_not_running")
    command = [cfg["adb"], "-H", "127.0.0.1", "-P", str(cfg["adb_port"])]
    if cfg.get("serial"):
        command += ["-s", cfg["serial"]]
    return run(command + list(args), "adb_probe", optional, timeout)


def device(cfg):
    rows = []
    for line in adb(cfg, "devices").splitlines():
        match = re.fullmatch(r"(\S+)\s+(device|unauthorized|offline|recovery|sideload)", line.strip())
        if match:
            rows.append(match.groups())
    if not rows:
        raise Refusal("no_android_device")
    selected = [row for row in rows if row[0] == cfg.get("serial")] if cfg.get("serial") else rows
    if len(selected) != 1:
        raise Refusal("explicit_unique_device_required")
    serial, state = selected[0]
    if state != "device":
        raise Refusal("android_device_" + state)
    if not SERIAL.fullmatch(serial):
        raise Refusal("invalid_device_serial")
    cfg["serial"] = serial
    if serial.startswith("emulator-") or adb(cfg, "shell", "getprop", "ro.kernel.qemu").strip() == "1":
        raise Refusal("physical_android_device_required")
    return {
        "serial": serial,
        "model": adb(cfg, "shell", "getprop", "ro.product.model").strip()[:160],
        "android_release": adb(cfg, "shell", "getprop", "ro.build.version.release").strip()[:80],
        "sdk": adb(cfg, "shell", "getprop", "ro.build.version.sdk").strip()[:8],
        "device_kind_check": "authorized_adb_device_without_emulator_flag",
    }


def manifest(cfg):
    path = absolute_file(cfg["artifacts"])
    value = read_json(path)
    required = {"schema_version", "client_source_tree_sha256", "package_name",
                "version_name", "version_code", "signing_certificate_sha256", "apks"}
    if not isinstance(value, dict) or set(value) != required:
        raise Refusal("invalid_artifact_manifest_fields")
    if (type(value["schema_version"]) is not int or value["schema_version"] != 1
            or value["client_source_tree_sha256"] != SOURCE_TREE
            or value["package_name"] != PACKAGE or value["version_name"] != VERSION
            or type(value["version_code"]) is not int or value["version_code"] != VERSION_CODE
            or value["signing_certificate_sha256"] != CERT):
        raise Refusal("wrong_candidate_identity")
    apks = value["apks"]
    if not isinstance(apks, list) or not 1 <= len(apks) <= 32:
        raise Refusal("invalid_candidate_apk_set")
    verified = []
    split_names = set()
    for entry in apks:
        if not isinstance(entry, dict) or set(entry) != {"path", "sha256"}:
            raise Refusal("invalid_candidate_apk_entry")
        if not isinstance(entry["sha256"], str) or not HEX.fullmatch(entry["sha256"]):
            raise Refusal("invalid_expected_apk_digest")
        apk = absolute_file(entry["path"])
        if digest(apk) != entry["sha256"]:
            raise Refusal("candidate_apk_digest_mismatch")
        badging = run([cfg["aapt2"], "dump", "badging", apk], "candidate_package")
        line = next((x for x in badging.splitlines() if x.startswith("package: ")), "")
        fields = dict(re.findall(r"([A-Za-z]+)='([^']*)'", line))
        split = fields.get("split", "")
        if (fields.get("name") != PACKAGE or fields.get("versionCode") != str(VERSION_CODE)
                or (not split and fields.get("versionName") != VERSION)
                or (split and fields.get("versionName", "") not in ("", VERSION))
                or split in split_names):
            raise Refusal("candidate_package_metadata_mismatch")
        split_names.add(split)
        signature = run(
            [cfg["java"], "-jar", cfg["apksigner_jar"], "verify", "--print-certs", apk],
            "candidate_signature", timeout=45,
        )
        certificates = re.findall(r"Signer #\d+ certificate SHA-256 digest:\s*([0-9A-Fa-f:]+)", signature)
        if len(certificates) != 1 or certificates[0].replace(":", "").lower() != CERT:
            raise Refusal("candidate_certificate_mismatch")
        stat = apk.stat()
        verified.append({"path": str(apk), "sha256": entry["sha256"], "split": split,
                         "size": stat.st_size, "mtime_ns": stat.st_mtime_ns})
    if "" not in split_names or len({x["sha256"] for x in verified}) != len(verified):
        raise Refusal("ambiguous_candidate_apk_set")
    return {"path": str(path), "sha256": digest(path), "apks": verified, "certificate_sha256": CERT}


def package(cfg, full_hash=False):
    info = adb(cfg, "shell", "dumpsys", "package", PACKAGE)
    versions = set(re.findall(r"^\s*versionName=(\S+)\s*$", info, re.M))
    codes = set(re.findall(r"^\s*versionCode=(\d+)\b", info, re.M))
    if versions != {VERSION} or codes != {str(VERSION_CODE)}:
        raise Refusal("installed_package_version_mismatch")
    raw = adb(cfg, "shell", "pm", "path", PACKAGE).splitlines()
    paths = []
    for line in raw:
        if (not line.startswith("package:") or not REMOTE_APK.fullmatch(line[8:])
                or any(part in (".", "..") for part in line[8:].split("/"))):
            raise Refusal("invalid_installed_apk_path")
        paths.append(line[8:])
    if not paths or len(paths) != len(set(paths)) or len(paths) > 32:
        raise Refusal("installed_apk_set_unavailable")
    result = []
    for path in sorted(paths):
        stat = adb(cfg, "shell", "toybox", "stat", "-c", "%i:%s:%Y", path).strip()
        if not re.fullmatch(r"\d+:\d+:\d+", stat):
            raise Refusal("installed_apk_metadata_unavailable")
        entry = {"path": path, "stat": stat}
        if full_hash:
            value = adb(cfg, "shell", "toybox", "sha256sum", path, timeout=45).strip()
            match = re.fullmatch(r"([0-9A-Fa-f]{64})\s+(.+)", value)
            if not match or match[2] != path:
                raise Refusal("installed_apk_digest_unavailable")
            entry["sha256"] = match[1].lower()
        result.append(entry)
    return result


def installation_match(installed, artifacts):
    if sorted(x["sha256"] for x in installed) != sorted(x["sha256"] for x in artifacts["apks"]):
        raise Refusal("installed_complete_apk_set_mismatch")


def integer_field(text, field):
    match = re.search(r"^\s*" + re.escape(field) + r":\s*(\d+)", text or "", re.M)
    return int(match[1]) if match else None


def service_state(text, pid):
    found = []
    for block in re.split(r"(?=^\s*\* ServiceRecord\{)", text or "", flags=re.M):
        component = re.search(r"\b" + re.escape(PACKAGE) + r"/(\.?[A-Za-z0-9_.]*MainService)\}", block)
        if not component:
            continue
        owner = re.search(r"\bapp=ProcessRecord\{[^}]*\s(\d+):", block)
        foreground = re.search(r"\bisForeground=(true|false)\b", block)
        found.append({"component": PACKAGE + "/" + component[1],
                      "pid": int(owner[1]) if owner else None,
                      "foreground": foreground[1] == "true" if foreground else None})
    if len(found) != 1 or found[0]["pid"] != pid or found[0]["foreground"] is not True:
        raise Refusal("target_background_service_not_confirmed")
    return found[0]


def require_identity(value):
    if (type(value.get("pid")) is not int or value["pid"] <= 0
            or type(value.get("process_start_ticks")) is not int or value["process_start_ticks"] <= 0
            or not isinstance(value.get("device_boot_id"), str)
            or not re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", value["device_boot_id"])):
        raise Refusal("target_process_identity_unknown")


def same_identity(before, after):
    require_identity(before)
    require_identity(after)
    if any(before[key] != after[key] for key in ("pid", "process_start_ticks", "device_boot_id")):
        raise Refusal("target_process_or_device_restarted")


def target_identity(cfg):
    raw = adb(cfg, "shell", "pidof", PACKAGE).strip()
    if not re.fullmatch(r"[1-9]\d*", raw):
        raise Refusal("target_process_not_running_or_ambiguous")
    pid = int(raw)
    stat = adb(cfg, "shell", "cat", "/proc/%d/stat" % pid, optional=True)
    fields = stat.rsplit(") ", 1)[-1].split() if stat and ") " in stat else []
    ticks = start = None
    if len(fields) >= 22 and fields[0] not in ("Z", "X", "x"):
        try:
            ticks, start = int(fields[11]) + int(fields[12]), int(fields[19])
        except ValueError:
            pass
    boot = adb(cfg, "shell", "cat", "/proc/sys/kernel/random/boot_id", optional=True)
    result = {"pid": pid, "process_start_ticks": start,
              "device_boot_id": boot.strip() if boot else None, "cpu_ticks": ticks}
    require_identity(result)
    return result


def sample(cfg):
    if adb(cfg, "get-state").strip() != "device":
        raise Refusal("android_device_disconnected")
    installed = package(cfg)
    before = target_identity(cfg)
    pid = before["pid"]
    services = adb(cfg, "shell", "dumpsys", "activity", "services", PACKAGE)
    component = service_state(services, pid)
    status = adb(cfg, "shell", "cat", "/proc/%d/status" % pid, optional=True)
    memory = adb(cfg, "shell", "dumpsys", "meminfo", str(pid), optional=True)
    pss = re.search(r"TOTAL PSS:\s*(\d+)", memory or "")
    if pss is None:
        pss = re.search(r"^\s*TOTAL\s+(\d+)\s+", memory or "", re.M)
    handles = adb(cfg, "shell", "ls", "-1", "/proc/%d/fd" % pid, optional=True)
    fds = handles.splitlines() if handles else []
    handle_count = len(fds) if fds and all(x.isdigit() for x in fds) else None
    low_power = adb(cfg, "shell", "settings", "get", "global", "low_power", optional=True)
    background = adb(cfg, "shell", "cmd", "appops", "get", PACKAGE,
                     "RUN_ANY_IN_BACKGROUND", optional=True)
    mode = re.search(r"RUN_ANY_IN_BACKGROUND:\s*(allow|ignore|deny|default|foreground)\b", background or "")
    after = target_identity(cfg)
    same_identity(before, after)
    return {
        "at": now(), "pid": pid, "process_start_ticks": after["process_start_ticks"],
        "device_boot_id": after["device_boot_id"],
        "installed_apks": installed, "background_service": component,
        "cpu_ticks": after["cpu_ticks"], "rss_kib": integer_field(status, "VmRSS"),
        "virtual_memory_kib": integer_field(status, "VmSize"),
        "threads": integer_field(status, "Threads"),
        "pss_kib": int(pss[1]) if pss else None, "handles": handle_count,
        "power_saver": low_power.strip() == "1" if low_power and low_power.strip() in ("0", "1") else None,
        "background_app_op": mode[1] if mode else "unknown",
        "unknown_semantics": "null means unavailable or permission denied; never assumed zero",
        "capabilities": UNKNOWN.copy(),
    }


def gate(cfg):
    if cfg.get("interval") != 15:
        raise Refusal("protocol_interval_must_be_15_seconds")
    absolute_file(cfg["adb"])
    actual_device = device(cfg)
    for key in ("aapt2", "java", "apksigner_jar"):
        cfg[key] = str(absolute_file(cfg[key]))
    artifacts = manifest(cfg)
    installed = package(cfg, full_hash=True)
    installation_match(installed, artifacts)
    observation = sample(cfg)
    require_identity(observation)
    if [{k: x[k] for k in ("path", "stat")} for x in installed] != observation["installed_apks"]:
        raise Refusal("installed_package_changed_during_preflight")
    hz = adb(cfg, "shell", "getconf", "CLK_TCK", optional=True)
    hz = int(hz.strip()) if hz and re.fullmatch(r"[1-9]\d*\s*", hz) else None
    return {"device": actual_device, "artifacts": artifacts, "installed_apks": installed,
            "observation": observation, "cpu_ticks_per_second": hz, "checked_at": now()}


def process_birth(pid):
    try:
        if os.name == "nt":
            from ctypes import wintypes
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
            kernel.GetProcessTimes.restype = wintypes.BOOL
            kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel.GetExitCodeProcess.restype = wintypes.BOOL
            kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel.WaitForSingleObject.restype = wintypes.DWORD
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel.OpenProcess(0x1000 | 0x100000, False, pid)
            if not handle:
                return None
            values = [wintypes.FILETIME() for _ in range(4)]
            try:
                exit_code = wintypes.DWORD()
                if (kernel.WaitForSingleObject(handle, 0) != 258
                        or not kernel.GetExitCodeProcess(handle, ctypes.byref(exit_code))
                        or exit_code.value != 259
                        or not kernel.GetProcessTimes(handle, *(ctypes.byref(x) for x in values))
                        or not kernel.GetExitCodeProcess(handle, ctypes.byref(exit_code))
                        or exit_code.value != 259):
                    return None
                return str((values[0].dwHighDateTime << 32) | values[0].dwLowDateTime)
            finally:
                kernel.CloseHandle(handle)
        fields = Path("/proc/%d/stat" % pid).read_text().rsplit(") ", 1)[1].split()
        if fields[0] in ("Z", "X", "x"):
            return None
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        return boot + ":" + fields[19]
    except (OSError, IndexError, ValueError):
        return None


def current(root):
    job = read_json(root / "job.json")
    state = read_json(root / "state.json")
    if state.get("job_id") != job.get("job_id") or state.get("created_at") != job.get("created_at"):
        raise Refusal("job_identity_mismatch")
    return job, state


def show(root):
    _, state = current(root)
    pid = state.get("worker_pid")
    birth = process_birth(pid) if type(pid) is int else None
    state["worker_process_identity_matches"] = bool(birth and birth == state.get("worker_process_birth"))
    state["recorded_phase"] = state["phase"]
    if state["phase"] in ("starting", "sampling") and not state["worker_process_identity_matches"]:
        state["phase"] = "worker_unavailable"
        state["derived_reason"] = "worker_exited_or_creation_identity_unverified"
    state["observed_worker_state"] = state["phase"]
    return state


def stop_requested(root, job):
    if not (root / "stop.json").is_file():
        return False
    stop = read_json(root / "stop.json", 4096)
    return stop.get("job_id") == job["job_id"] and stop.get("created_at") == job["created_at"]


def worker(root, job_id):
    job, state = current(root)
    if job["job_id"] != job_id or job.get("requested_action") != "start" or state["phase"] != "starting":
        raise Refusal("job_identity_or_launch_state_mismatch")
    try:
        with (root / "worker.lock").open("x", encoding="utf-8") as lock:
            json.dump({"job_id": job_id, "created_at": job["created_at"], "pid": os.getpid()}, lock)
    except FileExistsError:
        raise Refusal("worker_already_started") from None
    cfg = job["config"]
    state.update(worker_pid=os.getpid(), worker_process_birth=process_birth(os.getpid()))
    save(root / "state.json", state)
    started = last_success = None
    code = 3
    try:
        if state["worker_process_birth"] is None:
            raise Refusal("sampler_process_identity_unknown")
        if digest(Path(__file__)) != job["tool_sha256"]:
            raise Refusal("sampler_source_changed")
        if stop_requested(root, job):
            state["phase"], code = "stopped_before_sampling", 4
            return code
        baseline = gate(cfg)
        save(root / "verified-preflight.json", baseline)
        if stop_requested(root, job):
            state["phase"], code = "stopped_before_sampling", 4
            return code
        state.update(phase="sampling", timer_started=True, started_at=now(),
                     intended_end_at=(dt.datetime.now(dt.timezone.utc) +
                                      dt.timedelta(seconds=cfg["duration"])).isoformat(),
                     runtime_device=baseline["device"], target_pid=baseline["observation"]["pid"],
                     continuity_identity_known=True)
        started = last_success = time.monotonic()
        last_wall = time.time()
        next_sample = started
        last = baseline["observation"]
        while True:
            if stop_requested(root, job):
                state["phase"], code = "stopped_by_request", 4
                break
            if digest(Path(__file__)) != job["tool_sha256"]:
                raise Refusal("sampler_source_changed")
            if digest(Path(cfg["artifacts"])) != baseline["artifacts"]["sha256"]:
                raise Refusal("artifact_manifest_changed")
            for apk in baseline["artifacts"]["apks"]:
                st = Path(apk["path"]).stat()
                if st.st_size != apk["size"] or st.st_mtime_ns != apk["mtime_ns"]:
                    raise Refusal("candidate_apk_changed")
            observed = sample(cfg)
            stamp, wall = time.monotonic(), time.time()
            if stamp - last_success > max(30, cfg["interval"] * 2):
                raise Refusal("observation_gap")
            if abs((wall - last_wall) - (stamp - last_success)) > 5:
                raise Refusal("host_clock_or_suspend_gap")
            if observed["installed_apks"] != baseline["observation"]["installed_apks"]:
                raise Refusal("installed_package_changed")
            same_identity(baseline["observation"], observed)
            for key in ("power_saver", "background_app_op"):
                if observed[key] != last[key]:
                    append(root / "events.jsonl", {"at": now(), "event": key + "_changed",
                                                  "previous": last[key], "current": observed[key]})
            observed["elapsed_monotonic_seconds"] = round(stamp - started, 3)
            hz = baseline["cpu_ticks_per_second"]
            observed["cpu_seconds"] = observed["cpu_ticks"] / hz if hz and observed["cpu_ticks"] is not None else None
            append(root / "samples.jsonl", observed)
            state["sample_count"] += 1
            state.update(last_sample_at=observed["at"], elapsed_monotonic_seconds=observed["elapsed_monotonic_seconds"],
                         last_observation=observed)
            last_success, last_wall, last = stamp, wall, observed
            save(root / "state.json", state)
            if stamp - started >= cfg["duration"]:
                for apk in baseline["artifacts"]["apks"]:
                    if digest(Path(apk["path"])) != apk["sha256"]:
                        raise Refusal("candidate_apk_changed_at_end")
                installed = package(cfg, full_hash=True)
                installation_match(installed, baseline["artifacts"])
                if [{k: x[k] for k in ("path", "stat")} for x in installed] != observed["installed_apks"]:
                    raise Refusal("installed_package_changed_at_end")
                state["phase"], code = "observation_completed", 0
                state["requested_observation_duration_reached"] = True
                state["observed_24h_window"] = stamp - started >= 86400
                break
            next_sample += cfg["interval"]
            while time.monotonic() < next_sample:
                if (root / "stop.json").exists():
                    break
                time.sleep(min(1, max(0, next_sample - time.monotonic())))
    except Refusal as exc:
        state.update(phase="interrupted" if started is not None else "preflight_rejected", reason=exc.code)
        append(root / "events.jsonl", {"at": now(), "event": exc.code,
                                      "elapsed_monotonic_seconds": round(time.monotonic() - started, 3) if started else 0})
    except (OSError, ValueError, KeyError, TypeError):
        state.update(phase="interrupted" if started is not None else "preflight_rejected",
                     reason="sampling_input_or_io_failure")
    finally:
        state.update(ended_at=now(), exit_code=code,
                     elapsed_monotonic_seconds=round(last_success - started, 3) if started is not None else 0,
                     formal_acceptance="not_established_by_process_observation",
                     capabilities=UNKNOWN.copy())
        save(root / "state.json", state)
        save(root / "result.json", state)
        (root / "exit-code.txt").write_text(str(code) + "\n", encoding="ascii")
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("preflight", "start"):
        sub = commands.add_parser(action)
        sub.add_argument("--adb", required=True)
        sub.add_argument("--serial")
        sub.add_argument("--adb-port", type=int, default=5037)
        sub.add_argument("--artifacts", required=True, help="Public frozen candidate manifest, including all split APKs")
        sub.add_argument("--aapt2", required=True)
        sub.add_argument("--java", required=True)
        sub.add_argument("--apksigner-jar", required=True)
        sub.add_argument("--run-dir", required=True)
        sub.add_argument("--interval", type=int, default=15)
        sub.add_argument("--duration", type=int, default=86400)
    for action in ("status", "stop", "_worker"):
        sub = commands.add_parser(action)
        sub.add_argument("--run-dir", required=True)
        if action == "_worker":
            sub.add_argument("--job-id", required=True)
    args = parser.parse_args(argv)
    root = Path(args.run_dir)
    if not root.is_absolute():
        raise Refusal("absolute_run_directory_required")
    if args.action == "status":
        print(json.dumps(show(root), ensure_ascii=False, indent=2))
        return 0
    if args.action == "stop":
        job, state = current(root)
        active = state["phase"] in ("preflight", "starting", "sampling")
        if active:
            save(root / "stop.json", {"job_id": job["job_id"], "created_at": job["created_at"], "requested_at": now()})
        print(json.dumps({"job_id": job["job_id"], "status": "stop_requested" if active else "not_running"}))
        return 0
    if args.action == "_worker":
        return worker(root, args.job_id)
    if args.interval != 15:
        raise Refusal("protocol_interval_must_be_15_seconds")
    if not 60 <= args.duration <= 604800 or not 1 <= args.adb_port <= 65535:
        raise Refusal("invalid_observation_limits")
    if args.serial and not SERIAL.fullmatch(args.serial):
        raise Refusal("invalid_device_serial")
    root.mkdir(mode=0o700, parents=False, exist_ok=False)
    created = now()
    job = {"schema_version": 1, "job_id": uuid.uuid4().hex, "created_at": created,
           "requested_action": args.action, "tool_sha256": digest(Path(__file__)), "config": {
               key: getattr(args, key) for key in
               ("adb", "serial", "adb_port", "artifacts", "aapt2", "java", "apksigner_jar", "interval", "duration")}}
    state = {"schema_version": 1, "job_id": job["job_id"], "created_at": created,
             "phase": "preflight", "timer_started": False, "started_at": None,
             "sample_count": 0, "elapsed_monotonic_seconds": 0,
             "requested_duration_seconds": args.duration, "interval_seconds": args.interval,
             "log_path": str(root / "samples.jsonl"), "events_path": str(root / "events.jsonl"),
             "formal_acceptance": "not_established_by_process_observation",
             "capabilities": UNKNOWN.copy()}
    save(root / "job.json", job)
    save(root / "state.json", state)
    try:
        observed = gate(job["config"])
        save(root / "verified-preflight.json", observed)
        save(root / "job.json", job)
    except (Refusal, OSError, ValueError, KeyError, TypeError) as exc:
        state.update(phase="preflight_rejected",
                     reason=exc.code if isinstance(exc, Refusal) else "preflight_input_or_io_failure",
                     ended_at=now(), exit_code=2)
        save(root / "state.json", state)
        save(root / "result.json", state)
        (root / "exit-code.txt").write_text("2\n", encoding="ascii")
        print(json.dumps(state, ensure_ascii=False, indent=2))
        return 2
    if stop_requested(root, job):
        state.update(phase="stopped_before_sampling", exit_code=4, ended_at=now())
        save(root / "state.json", state)
        save(root / "result.json", state)
        (root / "exit-code.txt").write_text("4\n", encoding="ascii")
        print(json.dumps(state, ensure_ascii=False, indent=2))
        return 4
    if args.action == "preflight":
        state.update(phase="preflight_ready", exit_code=0, ended_at=now())
        save(root / "state.json", state)
        print(json.dumps(state, ensure_ascii=False, indent=2))
        return 0
    state["phase"] = "starting"
    save(root / "state.json", state)
    options = {"start_new_session": True} if os.name != "nt" else {
        "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS}
    try:
        process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "_worker", "--run-dir", str(root),
             "--job-id", job["job_id"]], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options)
    except OSError:
        state.update(phase="launch_failed", reason="sampler_process_not_created", ended_at=now(), exit_code=3)
        save(root / "state.json", state)
        save(root / "result.json", state)
        (root / "exit-code.txt").write_text("3\n", encoding="ascii")
        print(json.dumps(state, ensure_ascii=False, indent=2))
        return 3
    print(json.dumps({"job_id": job["job_id"], "created_at": created,
                      "phase": "starting", "worker_pid": process.pid,
                      "status_command": [sys.executable, str(Path(__file__).resolve()),
                                         "status", "--run-dir", str(root)]}, indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Refusal, OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"phase": "rejected", "timer_started": False,
                          "reason": error.code if isinstance(error, Refusal) else "input_or_io_failure"}))
        sys.exit(2)
