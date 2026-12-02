import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


CLI = Path(__file__).resolve().parents[1] / "runrelay"


@unittest.skipUnless(sys.platform == "darwin", "requires the macOS rsync client")
class MacRsyncTests(unittest.TestCase):
    def test_openrsync_preserves_remote_shell_quoting(self):
        version = subprocess.check_output(["/usr/bin/rsync", "--version"], stderr=subprocess.STDOUT)
        if not version.startswith(b"openrsync:"):
            self.skipTest("system rsync is not openrsync")
        relay = runpy.run_path(str(CLI))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            client = root / "client"
            project = root / "server's project"
            reference = root / "reference tree"
            destination = project / "upload"
            for path in (client, reference, destination):
                path.mkdir(parents=True)
            (client / "changed").write_text("uploaded\n")
            (client / "same").write_text("reused\n")
            shutil.copy2(client / "same", reference / "same")
            ssh = root / "ssh"
            ssh.write_text('#!/bin/sh\nshift\nexec /bin/sh -c "$*"\n')
            ssh.chmod(0o755)
            script = relay["bash_command"]('set -e\ncd -- "$1"\nshift\nexec rsync "$@"', str(project))
            with patch.dict(os.environ, PATH="/usr/bin:/bin"):
                options = relay["rsync_upload_options"](script, str(reference), "-")
                result = subprocess.run(["rsync", "-azc", "--from0", "--files-from=-", *options,
                                         "-e", str(ssh), "./", "loopback:upload/"], cwd=client,
                                        input=b"changed\0same\0", capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            self.assertEqual((destination / "changed").read_text(), "uploaded\n")
            self.assertEqual((destination / "same").read_text(), "reused\n")


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("flock"), "requires Linux runner tools")
class SourceModeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.local = self.root / "client"
        self.remote = self.root / "server's repository"
        self.store = self.root / "runs"
        self.bin = self.root / "bin"
        self.local.mkdir()
        self.bin.mkdir()
        self.env = {**os.environ, "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
                    "XDG_STATE_HOME": str(self.root / "state"), "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": os.devnull}
        self.executable("ssh", 'while [ "$#" -gt 1 ] && [ "${1#-o}" != "$1" ]; do shift; done\n'
                        'shift\nexec /bin/sh -c "$*"')
        self.git("init", "-q")
        (self.local / ".gitignore").write_text("*.ignore\nrunrelay.json\n")
        (self.local / "src").mkdir()
        for name, value in (("changed", b"base text\n"), ("deleted", b"discard\n"), ("binary", b"base\x00")):
            (self.local / "src" / name).write_bytes(value)
        self.git("add", ".")
        self.commit("baseline")
        self.git("clone", "-q", str(self.local), str(self.remote))

    def executable(self, name, script):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + script + "\n")
        path.chmod(0o755)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.local, env=self.env, text=True).strip()

    def commit(self, message):
        self.git("-c", "user.name=RunRelay Test", "-c", "user.email=test@example.invalid", "commit", "-qm", message)

    def cli(self, *args, check=True):
        result = subprocess.run([sys.executable, str(CLI), *args], cwd=self.local, env=self.env,
                                text=True, capture_output=True, timeout=25)
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def config(self, project="demo", **task):
        self.local.joinpath("runrelay.json").write_text(json.dumps({
            "project": project, "host": "loopback", "remote_root": str(self.store),
            "include": ["src/"], "tasks": {"check": {"cwd": "src", **task}},
        }))

    def receipt(self, rid):
        return json.loads(self.cli("inspect", rid, "--json").stdout)["receipt"]

    @unittest.skipUnless(shutil.which("rsync"), "requires rsync on both ends")
    def test_creates_missing_workspace_on_first_run(self):
        for override in (False, True):
            with self.subTest(override=override):
                workspace = self.root / str(override) / "new workspace"
                options = {"remote_basis": str(self.remote)} if override else {}
                basis = options.get("remote_basis", str(workspace))
                self.config(remote_workspace=str(workspace), command=["cat", "changed"], **options)
                report = self.cli("doctor", "check").stdout
                self.assertIn(f'[PASS] Writable or creatable remote workspace "{workspace}"', report)
                self.assertIn(f'Remote reference directory: "{basis}"', report)
                self.assertFalse(workspace.parent.exists())
                rid = self.cli("run", "check", "--timeout", "10").stdout.strip()
                self.assertEqual((workspace / "src/changed").read_text(), "base text\n")
                self.assertIn("base text", self.cli("log", rid).stdout)
                self.assertEqual(self.receipt(rid)["remote_basis"], basis)

    @unittest.skipUnless(shutil.which("rsync"), "requires rsync on both ends")
    def test_missing_separate_basis_does_not_create_workspace(self):
        workspace = self.root / "new workspace"
        basis = self.root / "missing basis"
        self.config(remote_basis=str(basis), remote_workspace=str(workspace), command="true")
        for action in ("doctor", "start"):
            with self.subTest(action=action):
                result = self.cli(action, "check", check=False)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(f"Missing remote_basis: {basis}", result.stderr)
                self.assertFalse(workspace.exists())

    @unittest.skipUnless(shutil.which("rsync"), "requires rsync on both ends")
    def test_remote_basis_supplies_first_snapshot_without_mutating_reference(self):
        rsync = shlex.quote(shutil.which("rsync"))
        report = self.root / "transfer.log"
        self.executable("rsync", f'case " $* " in *" --server "*) exec {rsync} "$@";; esac\n'
                        f'exec {rsync} --itemize-changes --out-format="%i %n" "$@" >{shlex.quote(str(report))}')
        (self.local / "src/changed").write_text("local edit\n")
        (self.local / "src/deleted").unlink()
        self.config(remote_basis=str(self.remote), command="cat changed; mkdir reports; cp changed reports/first.txt",
                    artifacts=["reports/*.txt"])
        rid = self.cli("run", "check", "--timeout", "10").stdout.strip()
        self.assertEqual(self.cli("log", rid).stdout.strip(), "local edit")
        self.assertRegex(report.read_text(), r"(?m)^[<>]f.*changed$")
        self.assertNotRegex(report.read_text(), r"(?m)^[<>]f.*binary$")
        receipt = self.receipt(rid)
        self.assertIn("src/binary", receipt["files"])
        self.assertNotIn("src/deleted", receipt["files"])
        self.assertTrue((self.remote / "src/deleted").exists())
        self.assertIn("reports/first.txt", self.cli("artifacts", "list", rid).stdout)

    @unittest.skipUnless(shutil.which("rsync"), "requires rsync on both ends")
    def test_fixed_workspace_reuses_cache_and_removes_only_managed_files(self):
        alias = self.root / "workspace alias"
        alias.symlink_to(self.remote, target_is_directory=True)
        (self.remote / "src/unmanaged").write_text("keep\n")
        command = 'n=$(cat build-cache 2>/dev/null || echo 0); echo "$((n+1))" >build-cache; cat changed build-cache'
        self.config(remote_workspace=str(alias), command=command)
        doctor = self.cli("doctor", "check").stdout
        self.assertIn("rsync to fixed remote workspace", doctor)
        self.assertIn(f'Remote working directory: "{alias}/src"', doctor)
        started = self.cli("run", "check", "--timeout", "10")
        first = started.stdout.strip()
        self.assertIn(f"Remote run directory: loopback:{self.store}/demo/{first}\n", started.stderr)
        self.assertIn(f"Remote task working directory: loopback:{alias}/src\n", started.stderr)
        self.assertIn(f"Task working directory: {self.remote}/src\nbase text\n1\n", self.cli("log", first).stdout)
        old_mtime = (self.remote / "src/changed").stat().st_mtime_ns
        unchanged = (self.remote / "src/binary").stat()
        changed = self.local / "src/changed"
        changed.write_text("new text\n")
        os.utime(changed, (1, 1))
        (self.local / "src/deleted").unlink()
        second = self.cli("run", "check", "--timeout", "10").stdout.strip()
        self.assertIn(f"Task working directory: {self.remote}/src\nnew text\n2\n", self.cli("log", second).stdout)
        self.assertGreater((self.remote / "src/changed").stat().st_mtime_ns, old_mtime)
        after = (self.remote / "src/binary").stat()
        self.assertEqual((after.st_ino, after.st_mtime_ns), (unchanged.st_ino, unchanged.st_mtime_ns))
        self.assertFalse((self.remote / "src/deleted").exists())
        self.assertEqual((self.remote / "src/unmanaged").read_text(), "keep\n")
        self.assertTrue((self.remote / ".git").is_dir())
        self.assertEqual(self.receipt(second)["remote_workspace"], str(alias))

    @unittest.skipUnless(shutil.which("rsync"), "requires rsync on both ends")
    def test_fixed_workspace_serializes_runs_across_projects(self):
        workspace = self.root / "shared workspace"
        workspace.mkdir()
        alias = self.root / "workspace alias"
        alias.symlink_to(workspace, target_is_directory=True)
        (workspace / "src").mkdir()
        (workspace / "src/untouched.txt").write_text("old output\n")
        self.config(remote_workspace=str(workspace),
                    command='cat changed; touch ready; until test -e release; do sleep .05; done; '
                            'cat changed; cp changed report.txt', artifacts=["*.txt", "changed"])
        first = self.cli("start", "check").stdout.strip()
        try:
            deadline = time.monotonic() + 8
            while not (workspace / "src/ready").exists() and time.monotonic() < deadline:
                time.sleep(.025)
            self.assertTrue((workspace / "src/ready").exists())
            (self.local / "src/changed").write_text("next run\n")
            self.config(project="another", remote_basis=str(self.remote), remote_workspace=str(alias),
                        command='cat changed; cp changed report.txt', artifacts=["*.txt", "changed"])
            second = self.cli("start", "check").stdout.strip()
            log = self.store / "another" / second / "output.log"
            deadline = time.monotonic() + 8
            while "Waiting for remote workspace lock" not in log.read_text() and time.monotonic() < deadline:
                time.sleep(.025)
            self.assertIn("Waiting for remote workspace lock", log.read_text())
            self.assertEqual((workspace / "src/changed").read_text(), "base text\n")
        finally:
            if (workspace / "src").is_dir():
                (workspace / "src/release").touch()
        self.cli("wait", second, "--timeout", "10")
        self.assertIn("next run", self.cli("log", second).stdout)
        first_log = (self.store / "demo" / first / "output.log").read_text().splitlines()
        self.assertEqual(first_log.count("base text"), 2)
        for project, rid, expected in (("demo", first, "base text\n"), ("another", second, "next run\n")):
            artifacts = self.store / project / rid / "artifacts"
            self.assertEqual([path.name for path in artifacts.iterdir()], ["report.txt"])
            self.assertEqual((artifacts / "report.txt").read_text(), expected)

    @unittest.skipUnless(shutil.which("rsync"), "requires rsync on both ends")
    def test_fixed_workspace_reconciles_files_after_a_failed_sync(self):
        workspace = self.root / "workspace"
        workspace.mkdir()
        flag = self.root / "fail-workspace-sync"
        rsync = shlex.quote(shutil.which("rsync"))
        self.executable("rsync", f'''case " $* " in
  *" --no-times "*)
    {rsync} "$@" || exit
    test ! -f {shlex.quote(str(flag))} ;;
  *) exec {rsync} "$@" ;;
esac''')
        self.config(remote_basis=str(self.remote), remote_workspace=str(workspace), command=["touch", "launched"])
        new = self.local / "src/new file"
        new.touch()
        flag.touch()
        failed = self.cli("run", "check", "--timeout", "10", "--output", str(self.root / "errors"), check=False)
        self.assertEqual(failed.returncode, 125, failed.stderr)
        self.assertIn("Remote workspace sync failed", failed.stderr)
        self.assertFalse((workspace / "src/launched").exists())
        self.assertTrue((workspace / "src/new file").exists())
        new.unlink()
        flag.unlink()
        self.cli("run", "check", "--timeout", "10")
        self.assertFalse((workspace / "src/new file").exists())
        self.assertTrue((workspace / "src/launched").exists())
