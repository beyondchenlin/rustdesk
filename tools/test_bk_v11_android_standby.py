"""Tool regressions only: synthetic observations and own short-lived processes, never phone acceptance."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

args = argparse.ArgumentParser()
args.add_argument("--tool", required=True)
options = args.parse_args()
tool = Path(options.tool).resolve()
spec = importlib.util.spec_from_file_location("bk_android_sampler_under_test", tool)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
BASE = {"pid": 123, "process_start_ticks": 400, "device_boot_id": "12345678-1234-1234-1234-123456789abc", "cpu_ticks": 20}


class SamplerReviewRegressions(unittest.TestCase):
    def refused(self, code, operation):
        with self.assertRaises(m.Refusal) as failure:
            operation()
        self.assertEqual(failure.exception.code, code)

    def test_gate_refuses_missing_target_creation_or_boot_identity(self):
        cfg = {"interval": 15, "adb": str(tool), "aapt2": str(tool),
               "java": str(tool), "apksigner_jar": str(tool)}
        for field in ("process_start_ticks", "device_boot_id"):
            with self.subTest(field=field):
                observation = dict(BASE, installed_apks=[])
                observation[field] = None
                with mock.patch.object(m, "device", return_value={}), \
                     mock.patch.object(m, "manifest", return_value={"apks": []}), \
                     mock.patch.object(m, "package", return_value=[]), \
                     mock.patch.object(m, "sample", return_value=observation), \
                     mock.patch.object(m, "adb", return_value="100"):
                    self.refused("target_process_identity_unknown", lambda: m.gate(cfg))

    def test_sample_refuses_pid_reuse_reboot_and_identity_loss(self):
        changed = [
            (dict(BASE, process_start_ticks=401), "target_process_or_device_restarted"),
            (dict(BASE, pid=124), "target_process_or_device_restarted"),
            (dict(BASE, device_boot_id="12345678-1234-1234-1234-123456789abd"), "target_process_or_device_restarted"),
            (dict(BASE, process_start_ticks=None), "target_process_identity_unknown"),
        ]
        def probe(cfg, *command, **kwargs):
            return "device" if command == ("get-state",) else ""
        for after, reason in changed:
            with self.subTest(reason=reason, after=after):
                with mock.patch.object(m, "adb", side_effect=probe), \
                     mock.patch.object(m, "package", return_value=[]), \
                     mock.patch.object(m, "target_identity", side_effect=[dict(BASE), after]), \
                     mock.patch.object(m, "service_state", return_value={"pid": 123, "foreground": True}):
                    self.refused(reason, lambda: m.sample({}))

    def test_query_does_not_present_exited_worker_as_sampling(self):
        for exit_code in (0, 259):
            with self.subTest(exit_code=exit_code), tempfile.TemporaryDirectory() as directory:
                child = subprocess.Popen(
                    [sys.executable, "-c", "import sys; sys.stdin.read(); sys.exit(int(sys.argv[1]))", str(exit_code)],
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    birth = m.process_birth(child.pid)
                    self.assertIsNotNone(birth)
                    root = Path(directory)
                    m.save(root / "job.json", {"job_id": "query-test", "created_at": "unit-test"})
                    m.save(root / "state.json", {"job_id": "query-test", "created_at": "unit-test",
                        "phase": "sampling", "worker_pid": child.pid, "worker_process_birth": birth})
                    self.assertEqual(m.show(root)["phase"], "sampling")
                    child.communicate(timeout=5)
                    result = m.show(root)
                    self.assertEqual(result["phase"], "worker_unavailable")
                    self.assertEqual(result["recorded_phase"], "sampling")
                    self.assertFalse(result["worker_process_identity_matches"])
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.wait()

    @unittest.skipIf(os.name == "nt", "Unix zombie observation is not a Windows process state")
    def test_zombie_creation_time_is_not_liveness(self):
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        try:
            deadline = time.monotonic() + 3
            state = ""
            while time.monotonic() < deadline:
                state = Path("/proc/%d/stat" % child.pid).read_text().rsplit(") ", 1)[1].split()[0]
                if state == "Z":
                    break
                time.sleep(0.01)
            self.assertEqual(state, "Z")
            self.assertIsNone(m.process_birth(child.pid))
        finally:
            child.wait(timeout=5)

    def test_non_protocol_interval_is_rejected_before_job_or_device_probe(self):
        with tempfile.TemporaryDirectory() as directory:
            for interval in (5, 3600):
                destination = Path(directory) / str(interval)
                command = [sys.executable, str(tool), "start", "--interval", str(interval),
                           "--adb", str(tool), "--artifacts", str(tool), "--aapt2", str(tool),
                           "--java", str(tool), "--apksigner-jar", str(tool), "--run-dir", str(destination)]
                result = subprocess.run(command, capture_output=True, text=True, timeout=10)
                record = json.loads(result.stdout)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(record["reason"], "protocol_interval_must_be_15_seconds")
                self.assertFalse(record["timer_started"])
                self.assertFalse(destination.exists())


suite = unittest.defaultTestLoader.loadTestsFromTestCase(SamplerReviewRegressions)
result = unittest.TextTestRunner(verbosity=2).run(suite)
print(json.dumps({"scope": "tool regressions; not physical-device or standby acceptance",
                  "tests": result.testsRun, "failures": len(result.failures), "errors": len(result.errors),
                  "skipped": len(result.skipped), "successful": result.wasSuccessful()}))
sys.exit(0 if result.wasSuccessful() else 1)
