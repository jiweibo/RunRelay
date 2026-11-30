import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "runrelay"


class RemoteDirectoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.checkout = self.root / "server's checkout"
        self.checkout.mkdir()
        self.config = self.root / "runrelay.json"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.env = {**os.environ, "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
                    "XDG_CONFIG_HOME": str(self.root / "config"), "XDG_STATE_HOME": str(self.root / "state")}
        self.env.pop("VIRTUAL_ENV", None)
        for name in ("rsync", "git"):
            self.executable(name, 'echo "Unexpected transfer or Git invocation" >&2\nexit 99')

    def executable(self, name, script):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + script + "\n")
        path.chmod(0o755)

    def cli(self, *args, check=True):
        result = subprocess.run([sys.executable, str(CLI), *args], cwd=self.root, env=self.env,
                                capture_output=True, text=True, timeout=30)
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def init(self, directory, command="true", *, check=True):
        return self.cli("init", "--project", "demo", "--host", "loopback", "--remote-root", str(self.root / "runs"),
                        "--remote-cwd", str(directory), "--command", command, check=check)

    def test_init_and_files_without_git(self):
        self.init(self.checkout)
        doc = json.loads(self.config.read_text())
        self.assertNotIn("include", doc)
        self.assertEqual(doc["tasks"]["test"]["remote_cwd"], str(self.checkout))
        self.assertEqual(self.cli("files").stdout, "")

    def test_reject_relative_path_and_conflicting_working_directories(self):
        self.assertIn("absolute Linux path", self.init("relative", check=False).stderr)
        self.assertFalse(self.config.exists())
        self.init(self.checkout)
        doc = json.loads(self.config.read_text())
        doc["tasks"]["test"]["cwd"] = "."
        self.config.write_text(json.dumps(doc))
        result = self.cli("run", "test", check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("cwd and remote_cwd cannot be combined", result.stderr)

    def test_invalid_task_venv_is_rejected_before_ssh(self):
        self.init(self.checkout)
        doc = json.loads(self.config.read_text())
        doc["tasks"]["test"]["venv"] = "relative"
        self.config.write_text(json.dumps(doc))
        for args in (("run", "test"), ("doctor",)):
            with self.subTest(args=args):
                result = self.cli(*args, check=False)
                self.assertEqual(result.returncode, 1)
                self.assertIn("venv must be an absolute Linux path", result.stderr)

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("flock"), "requires the Linux runner tools")
    def test_project_venv_task_override_and_opt_out(self):
        self.executable("ssh", 'for script do :; done\nexec /bin/sh -c "$script"')
        self.init(self.checkout)
        doc = json.loads(self.config.read_text())
        doc["env"] = {"MODE": "project", "SHARED": "keep"}
        for label in ("project venv", "task venv"):
            python = self.root / label / "bin/python"
            python.parent.mkdir(parents=True)
            python.write_text('#!/bin/sh\nprintf "%s|%s|%s\\n" "$VIRTUAL_ENV" "$MODE" "$SHARED"\n')
            python.chmod(0o755)
        doc["venv"] = str(self.root / "project venv")
        override = str(self.root / "task venv")
        work = {"remote_cwd": str(self.checkout), "command": ["python"]}
        doc["tasks"] = {
            "inherit": work,
            "override": {**work, "venv": override, "env": {"MODE": "task"}},
            "opt-out": {**work, "venv": None, "command": 'printf "%s\\n" "${VIRTUAL_ENV-unset}"'},
        }
        self.config.write_text(json.dumps(doc))
        self.cli("doctor")
        for task, venv, output in (
            ("inherit", doc["venv"], f'{doc["venv"]}|project|keep'),
            ("override", override, f"{override}|task|keep"),
            ("opt-out", None, "unset"),
        ):
            with self.subTest(task=task):
                rid = self.cli("run", task, "--timeout", "10").stdout.strip()
                self.assertEqual(self.cli("log", rid).stdout.strip(), output)
                receipt = json.loads(self.cli("inspect", rid, "--json").stdout)["receipt"]
                self.assertEqual(receipt["venv"], venv)
        (Path(override) / "bin/python").unlink()
        self.assertIn(f"Invalid venv: {override}", self.cli("doctor", check=False).stderr)

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("flock"), "requires the Linux runner tools")
    def test_remote_run_and_inspection_without_rsync(self):
        self.executable("ssh", 'for script do :; done\nexec /bin/sh -c "$script"')
        (self.checkout / "value.txt").write_text("existing remote content\n")
        self.init(self.checkout, 'cat value.txt && printf "saved" > "$RUNRELAY_ARTIFACTS_DIR/result.txt"')
        self.assertIn("0 files", self.cli("doctor").stdout)
        run_id = self.cli("run", "test", "--timeout", "10").stdout.strip()
        self.assertIn("existing remote content", self.cli("log", run_id).stdout)
        receipt = json.loads(self.cli("inspect", run_id, "--json").stdout)["receipt"]
        self.assertEqual(receipt["remote_cwd"], str(self.checkout))
        self.assertIsNone(receipt["snapshot_sha256"])
        self.assertEqual(receipt["files"], {})
        self.assertIn("result.txt", self.cli("artifacts", "list", run_id).stdout)
        comparison = json.loads(self.cli("compare", run_id, run_id, "--json").stdout)
        self.assertEqual(comparison["verdict"], "inconclusive")
        self.assertIn("An existing remote directory has no source snapshot", comparison["reasons"])
        missing = self.checkout.with_name("missing")
        self.checkout.rename(missing)
        self.assertNotEqual(self.cli("doctor", check=False).returncode, 0)
        failed = self.cli("run", "test", "--timeout", "10", "--output", str(self.root / "errors"), check=False)
        self.assertEqual(failed.returncode, 125)
        self.assertIn("No such file or directory", failed.stderr)
