import json
import os
from pathlib import Path
import platform
import shlex
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "runrelay"


@unittest.skipUnless(platform.system() == "Linux", "remote fixture uses Linux procfs and GNU utilities")
class DoctorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.local = self.root / "local"
        self.remote = self.root / "remote"
        self.local.mkdir()
        self.remote.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        self.config = {"host": "test-gpu", "project": "demo",
                       "include": ["task.sh"], "tasks": {"test": "bash task.sh"}}
        (self.root / "task.sh").write_text("true\n")
        for folder in (self.local, self.remote):
            self.executable(folder, "rsync", """
test "$*" = '-azcn --from0 --files-from=- --copy-dest=. ./ ./' || exit 1
if read -r unused; then exit 1; fi
""")
        self.executable(self.local, "ssh",
                        'for script do :; done\nexport PATH='
                        + shlex.quote(str(self.remote)) + ':/usr/bin:/bin\nexec /bin/sh -c "$script"')

    def executable(self, folder, name, body):
        path = folder / name
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)

    def doctor(self, *args):
        (self.root / "runrelay.json").write_text(json.dumps(self.config))
        return subprocess.run([sys.executable, str(CLI), "doctor", *args], cwd=self.root,
                              env={**os.environ, "PATH": str(self.local) + ":" + os.environ["PATH"]},
                              text=True, capture_output=True)

    def test_checks_login_path_even_with_job_path_override(self):
        self.config["env"] = {"PATH": "/task-only"}
        result = self.doctor()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Source mode: rsync snapshot", result.stdout)
        self.assertIn('Remote working directory: "./.runrelay/demo/<run_id>/src"', result.stdout)
        self.assertIn("Virtual environment: none", result.stdout)
        self.assertIn("[PASS] Local rsync", result.stdout)
        self.assertIn("[PASS] Remote rsync", result.stdout)

    def test_rsync_option_rejection_is_attributed_to_correct_endpoint(self):
        for location, label in ((self.remote, "Remote"), (self.local, "Local")):
            with self.subTest(location=label):
                self.executable(location, "rsync", "exit 1")
                result = self.doctor()
                self.assertNotEqual(0, result.returncode)
                self.assertIn(label + " rsync", result.stderr)
                self.assertIn("--copy-dest", result.stderr)

    def test_reports_incompatible_linux_utilities(self):
        for utility in ("stat", "dd"):
            with self.subTest(utility=utility):
                self.executable(self.remote, utility, "exit 1")
                result = self.doctor()
                self.assertNotEqual(0, result.returncode)
                self.assertIn("GNU " + utility, result.stderr)
                (self.remote / utility).unlink()

    def test_reports_login_failure(self):
        self.executable(self.local, "ssh", "exit 255")
        result = self.doctor()
        self.assertNotEqual(0, result.returncode)
        self.assertIn("BatchMode", result.stderr)
        self.assertIn("[FAIL] SSH login to test-gpu", result.stdout)
        self.assertNotIn("[PASS] Remote Linux tools", result.stdout)

    def test_selected_task_skips_other_source_modes_and_environments(self):
        self.executable(self.local, "rsync", "exit 1")
        self.executable(self.remote, "rsync", "exit 1")
        venv = self.remote / "unit venv"
        (venv / "bin").mkdir(parents=True)
        self.executable(venv / "bin", "python", "exit 0")
        self.config["venv"] = str(self.root / "missing venv")
        self.config["tasks"].update({
            "unit": {"remote_project_dir": str(self.remote), "venv": str(venv), "command": "true"},
            "remote": {"remote_project_dir": str(self.root / "missing checkout"), "command": "true"},
        })
        result = self.doctor("unit")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("task unit", result.stdout)
        self.assertIn("Source mode: remote_project_dir", result.stdout)
        self.assertIn(f'Remote working directory: "{self.remote}"', result.stdout)
        self.assertIn(f'Virtual environment: "{venv}"', result.stdout)
        self.assertIn(f'[PASS] Remote directory "{self.remote}"', result.stdout)
        self.assertIn(f'[PASS] Virtual environment "{venv}"', result.stdout)
        self.assertNotIn("rsync", result.stdout)
        self.assertIn("Local rsync failed", self.doctor("test").stderr)
        self.assertIn("Local rsync failed", self.doctor().stderr)
        (venv / "bin/python").unlink()
        self.config["tasks"]["unit"]["remote_project_dir"] = str(self.root / "missing checkout")
        failed = self.doctor("unit")
        self.assertEqual(failed.returncode, 1)
        self.assertIn('[FAIL] Remote directory "', failed.stdout)
        self.assertIn(f'[FAIL] Virtual environment "{venv}"', failed.stdout)
        self.assertIn("[PASS] Remote run storage and history", failed.stdout)
        self.assertIn(f"Invalid venv: {venv}", failed.stderr)

    def test_unknown_task_is_reported_before_ssh(self):
        self.executable(self.local, "ssh", 'echo "Unexpected SSH call" >&2\nexit 1')
        result = self.doctor("unknown")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Unknown task: unknown", result.stderr)
        self.assertNotIn("Unexpected SSH call", result.stderr)

    def test_report_distinguishes_snapshot_path_from_remote_reference(self):
        basis = self.remote / "team's checkout"
        basis.mkdir()
        self.config["tasks"]["test"] = {"remote_basis": str(basis), "command": "true"}
        result = self.doctor("test")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f'Remote reference directory: "{basis}"', result.stdout)
        self.assertIn('Remote working directory: "./.runrelay/demo/<run_id>/src"', result.stdout)
        self.assertIn(f'[PASS] Remote directory "{basis}"', result.stdout)

    def test_remote_source_modes_cannot_be_combined(self):
        for field in ("remote_basis", "remote_workspace"):
            with self.subTest(field=field):
                self.config["tasks"]["test"] = {"remote_project_dir": str(self.remote), field: str(self.remote),
                                                 "command": "true"}
                result = self.doctor("test")
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"remote_project_dir and {field} cannot be combined", result.stderr)


if __name__ == "__main__":
    unittest.main()
