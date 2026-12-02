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

    def init(self, directory, command="true", *options, check=True):
        return self.cli("init", "--project", "demo", "--host", "loopback", "--remote-root", str(self.root / "runs"),
                        "--remote-project-dir", str(directory), "--command", command, *options, check=check)

    def test_init_and_files_without_git(self):
        self.init(self.checkout)
        doc = json.loads(self.config.read_text())
        self.assertNotIn("include", doc)
        self.assertEqual(doc["tasks"]["test"]["remote_project_dir"], str(self.checkout))
        self.assertEqual(doc["tasks"]["test"]["cwd"], ".")
        self.assertEqual(self.cli("files").stdout, "")

    def test_reject_relative_root_and_cwd_outside_source_root(self):
        self.assertIn("absolute Linux path", self.init("relative", check=False).stderr)
        self.assertFalse(self.config.exists())
        self.init(self.checkout)
        doc = json.loads(self.config.read_text())
        for directory in ("/absolute", "../outside"):
            with self.subTest(directory=directory):
                doc["tasks"]["test"]["cwd"] = directory
                self.config.write_text(json.dumps(doc))
                for args in (("run", "test"), ("doctor", "test")):
                    result = self.cli(*args, check=False)
                    self.assertEqual(result.returncode, 1)
                    self.assertIn("cwd must be relative to the source root", result.stderr)

    def test_old_field_and_flag_are_rejected(self):
        self.init(self.checkout)
        doc = json.loads(self.config.read_text())
        doc["tasks"]["test"]["remote_cwd"] = str(self.checkout)
        self.config.write_text(json.dumps(doc))
        result = self.cli("run", "test", check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("unknown fields: remote_cwd", result.stderr)
        result = self.cli("init", "--host", "loopback", "--remote-cwd", str(self.checkout),
                          "--command", "true", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("unrecognized arguments: --remote-cwd", result.stderr)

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

    def test_artifact_patterns_are_validated_before_ssh(self):
        self.init(self.checkout)
        doc = json.loads(self.config.read_text())
        for value in ("out/*.json", [None], ["/absolute"], ["out/../outside"], ["out/.hidden/a"]):
            with self.subTest(value=value):
                doc["tasks"]["test"]["artifacts"] = value
                self.config.write_text(json.dumps(doc))
                result = self.cli("files", "test", check=False)
                self.assertEqual(result.returncode, 1)
                self.assertIn("artifacts", result.stderr)

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("flock"), "requires the Linux runner tools")
    def test_declared_artifacts_are_collected_after_failure_from_task_cwd(self):
        self.executable("ssh", 'for script do :; done\nexec /bin/sh -c "$script"')
        cwd = "bench dir"
        (self.checkout / cwd).mkdir()
        (self.checkout / "outside").write_text("leave outside alone\n")
        self.init(self.checkout, '''
mkdir -p 'results/deep dir' results/.hidden blocked
printf summary >results/summary.json
printf trace >'results/deep dir/trace 2.log'
printf hidden >results/.hidden/skip.log
printf content >blocked/out.log
printf manual >"$RUNRELAY_ARTIFACTS_DIR/manual.log"
ln -s ../../outside results/link.log
ln -s ../.. results/alias
ln -s "$PWD/.." "$RUNRELAY_ARTIFACTS_DIR/blocked"
exit 37
''', "--cwd", cwd)
        doc = json.loads(self.config.read_text())
        doc["tasks"]["test"]["artifacts"] = ["./results/summary.json", "results/**/*.log", "results/*/outside",
                                                "results/deep*/*.log", "blocked/*.log", "does-not-exist"]
        self.config.write_text(json.dumps(doc))
        downloads = self.root / "downloads"
        args = ("run", "test", "--request-id", "collect-failure", "--output", str(self.root / "diagnostics"),
                "--artifacts-output", str(downloads))
        result = self.cli(*args, check=False)
        self.assertEqual(result.returncode, 37, result.stderr)
        rid = result.stdout.strip()
        self.assertEqual(self.cli("status", rid).stdout.strip(), "37")
        rows = json.loads(self.cli("artifacts", "list", rid, "--json").stdout)
        self.assertEqual([row["name"] for row in rows], ["manual.log", "results/deep dir/trace 2.log", "results/summary.json"])
        self.assertEqual((downloads / "results/deep dir/trace 2.log").read_text(), "trace")
        self.assertEqual((downloads / "results/summary.json").read_text(), "summary")
        self.assertFalse((downloads / "manual.log").exists())
        self.assertIn("Could not collect artifact blocked/out.log", result.stderr)
        self.assertFalse((self.checkout / "out.log").exists())
        conflict = downloads / "results/summary.json"
        conflict.write_text("keep local")
        resumed = self.cli(*args, check=False)
        self.assertEqual(resumed.returncode, 37, resumed.stderr)
        self.assertEqual(resumed.stdout, result.stdout)
        self.assertIn("Could not download artifact 'results/summary.json'", resumed.stderr)
        self.assertEqual(conflict.read_text(), "keep local")

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("flock"), "requires the Linux runner tools")
    def test_artifacts_output_download_errors_after_a_successful_task(self):
        self.executable("ssh", 'for script do :; done\nexec /bin/sh -c "$script"')
        self.init(self.checkout, "mkdir -p reports; echo ok >reports/a; echo ok >reports/b")
        doc = json.loads(self.config.read_text())
        doc["tasks"]["test"]["artifacts"] = ["reports/*"]
        self.config.write_text(json.dumps(doc))
        downloads = self.root / "downloads"
        (downloads / "reports").mkdir(parents=True)
        (downloads / "reports/a").write_text("leave me")
        result = self.cli("run", "test", "--artifacts-output", str(downloads), check=False)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.cli("status", result.stdout.strip()).stdout.strip(), "0")
        self.assertEqual((downloads / "reports/a").read_text(), "leave me")
        self.assertEqual((downloads / "reports/b").read_text(), "ok\n")
        self.assertIn("Could not download artifact 'reports/a'", result.stderr)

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
        work = {"remote_project_dir": str(self.checkout), "command": ["python"]}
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
        directory = self.checkout / "services" / "unit's files"
        directory.mkdir(parents=True)
        (directory / "value.txt").write_text("existing remote content\n")
        cwd = directory.relative_to(self.checkout).as_posix()
        self.init(self.checkout, 'cat value.txt && printf "saved" > "$RUNRELAY_ARTIFACTS_DIR/result.txt"',
                  "--cwd", cwd)
        preflight = self.cli("doctor", "test").stdout
        self.assertIn("0 files", preflight)
        self.assertIn(f'Remote working directory: "{directory}"', preflight)
        self.assertIn(f'[PASS] Remote directory "{directory}"', preflight)
        result = self.cli("run", "test", "--timeout", "10")
        run_id = result.stdout.strip()
        self.assertIn(f"Remote run directory: loopback:{self.root}/runs/demo/{run_id}\n", result.stderr)
        self.assertIn("existing remote content", self.cli("log", run_id).stdout)
        receipt = json.loads(self.cli("inspect", run_id, "--json").stdout)["receipt"]
        self.assertEqual(receipt["remote_project_dir"], str(self.checkout))
        self.assertEqual(receipt["cwd"], cwd)
        self.assertIsNone(receipt["snapshot_sha256"])
        self.assertEqual(receipt["files"], {})
        self.assertIn("result.txt", self.cli("artifacts", "list", run_id).stdout)
        comparison = json.loads(self.cli("compare", run_id, run_id, "--json").stdout)
        self.assertEqual(comparison["verdict"], "inconclusive")
        self.assertIn("An existing remote directory has no source snapshot", comparison["reasons"])
        directory.rename(directory.with_name("missing"))
        self.assertNotEqual(self.cli("doctor", check=False).returncode, 0)
        failed = self.cli("run", "test", "--timeout", "10", "--output", str(self.root / "errors"), check=False)
        self.assertEqual(failed.returncode, 125)
        self.assertIn("No such file or directory", failed.stderr)

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("flock"), "requires the Linux runner tools")
    def test_start_and_reconnect_report_absolute_remote_run_directory(self):
        login = self.root / "login home"
        login.mkdir()
        storage = self.root / "actual run storage"
        storage.mkdir()
        (login / "linked runs").symlink_to(storage, target_is_directory=True)
        self.env["RUNRELAY_TEST_LOGIN"] = str(login)
        self.executable("ssh", 'for script do :; done\ncd "$RUNRELAY_TEST_LOGIN" && exec /bin/sh -c "$script"')
        self.init(self.checkout)
        doc = json.loads(self.config.read_text())
        doc["remote_root"] = "~/linked runs"
        self.config.write_text(json.dumps(doc))

        args = ("start", "test", "--request-id", "directory-test")
        started = self.cli(*args)
        run_id = started.stdout.strip()
        self.assertRegex(started.stdout, r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{10}\n$")
        expected = f"Remote run directory: loopback:{storage}/demo/{run_id}\n"
        self.assertIn(expected, started.stderr)
        resumed = self.cli(*args)
        self.assertEqual(resumed.stdout, started.stdout)
        self.assertIn(expected, resumed.stderr)
        self.cli("wait", run_id, "--timeout", "10")
