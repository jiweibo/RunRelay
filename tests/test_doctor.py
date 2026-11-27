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

    def doctor(self):
        (self.root / "runrelay.json").write_text(json.dumps(self.config))
        return subprocess.run([sys.executable, str(CLI), "doctor"], cwd=self.root,
                              env={**os.environ, "PATH": str(self.local) + ":" + os.environ["PATH"]},
                              text=True, capture_output=True)

    def test_checks_login_path_even_with_job_path_override(self):
        self.config["env"] = {"PATH": "/task-only"}
        result = self.doctor()
        self.assertEqual(result.returncode, 0, result.stderr)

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


if __name__ == "__main__":
    unittest.main()
