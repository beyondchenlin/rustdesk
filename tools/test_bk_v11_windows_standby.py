"""Bounded checks of sampler identity handling; never begins standby timing."""
import base64
import json
import os
from pathlib import Path
import subprocess
import unittest

import bk_v11_windows_standby as observer


class StatusIdentityChecks(unittest.TestCase):
    def setUp(self):
        self.record = {"state": "observing", "pid": 100, "formal_started_at": "recorded-start",
                       "planned_end_at": "recorded-end", "process_identity": {"creation_filetime": 77}}

    def test_same_live_process_remains_observing(self):
        value = observer.queried_status(self.record, {"state": "running", "creation_filetime": 77})
        self.assertEqual(value["state"], "observing")

    def test_reused_pid_cannot_claim_observing(self):
        value = observer.queried_status(self.record, {"state": "running", "creation_filetime": 88})
        self.assertEqual(value["state"], "interrupted")
        self.assertEqual(value["recorded_state"], "observing")

    def test_missing_or_exited_process_interrupts_window(self):
        for state in ("missing", "exited"):
            self.assertEqual(observer.queried_status(self.record, {"state": state})["state"], "interrupted")

    def test_access_denied_is_unknown_and_preserves_plan(self):
        value = observer.queried_status(self.record, {"state": "unknown"})
        self.assertEqual(value["state"], "unknown")
        self.assertEqual(value["planned_end_at"], "recorded-end")
        self.assertEqual(value["formal_started_at"], "recorded-start")

    def test_final_record_does_not_change_after_pid_reuse(self):
        final = dict(self.record, state="observation_window_complete", observation_window_complete=True)
        value = observer.queried_status(final, {"state": "running", "creation_filetime": 88})
        self.assertEqual(value["state"], "observation_window_complete")

    @unittest.skipUnless(os.name == "nt", "Actual Windows process APIs are required")
    def test_actual_process_resource_probe_rejects_stale_creation_and_path(self):
        # Execute the exact observer function against this new, owned PowerShell
        # process; stale snapshots must not attribute its resources to another identity.
        script = observer.RESOURCE_FUNCTION + r'''
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false)
$current=Get-CimInstance Win32_Process -Filter "ProcessId=$PID"
$stale=[pscustomobject]@{ProcessId=$current.ProcessId;CreationDate=$current.CreationDate.AddSeconds(-1);ExecutablePath=$current.ExecutablePath}
$wrong=[pscustomobject]@{ProcessId=$current.ProcessId;CreationDate=$current.CreationDate;ExecutablePath='C:\different-process.exe'}
[pscustomobject]@{current=(Get-VerifiedProcessResources $current);stale=(Get-VerifiedProcessResources $stale);wrong_path=(Get-VerifiedProcessResources $wrong)}|ConvertTo-Json -Depth 5 -Compress
'''
        executable = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        environment = dict(os.environ)
        for key in list(environment):
            if key.lower() == "psmodulepath":
                del environment[key]
        environment["PSModulePath"] = str(executable.parent / "Modules")
        result = subprocess.run([str(executable), "-NoProfile", "-NonInteractive", "-EncodedCommand",
                                 base64.b64encode(script.encode("utf-16le")).decode("ascii")],
                                env=environment, capture_output=True, timeout=40,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0, "The isolated actual process probe failed")
        value = json.loads(result.stdout.decode("utf-8-sig"))
        self.assertEqual(value["current"]["resources"], "observed")
        for name in ("stale", "wrong_path"):
            self.assertEqual(value[name]["resources"], "unknown")
            self.assertIsNone(value[name]["cpu_seconds"])
            self.assertIsNone(value[name]["working_bytes"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
