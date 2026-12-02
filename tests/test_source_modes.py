import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "runrelay"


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
        self.executable("ssh", 'for script do :; done\nexec /bin/sh -c "$script"')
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

    def git(self, *args, cwd=None):
        return subprocess.check_output(["git", *args], cwd=cwd or self.local, env=self.env, text=True).strip()

    def commit(self, message):
        self.git("-c", "user.name=RunRelay Test", "-c", "user.email=test@example.invalid", "commit", "-qm", message)

    def cli(self, *args, check=True):
        result = subprocess.run([sys.executable, str(CLI), *args], cwd=self.local, env=self.env,
                                text=True, capture_output=True, timeout=25)
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def config(self, **task):
        self.local.joinpath("runrelay.json").write_text(json.dumps({
            "project": "demo", "host": "loopback", "remote_root": str(self.store),
            "include": ["src/"], "tasks": {"check": {"cwd": "src", **task}},
        }))

    def receipt(self, rid):
        return json.loads(self.cli("inspect", rid, "--json").stdout)["receipt"]

    def test_worktree_runs_local_changes_and_preserves_both_repositories(self):
        self.executable("rsync", 'echo "Unexpected rsync" >&2\nexit 99')
        base = self.git("rev-parse", "HEAD")
        (self.remote / "src/changed").write_text("remote edit\n")
        (self.local / "src/changed").write_text("staged edit\n")
        self.git("add", "src/changed")
        (self.local / "src/changed").write_text("final edit\n")
        (self.local / "src/deleted").unlink()
        (self.local / "src/binary").write_bytes(b"new\x00binary\xff")
        (self.local / "src/new file").symlink_to("changed")
        (self.local / "src/staged.ignore").write_text("explicit\n")
        self.git("add", "-f", "src/staged.ignore")
        (self.local / "src/other.ignore").touch()
        before = self.git("status", "--porcelain")
        self.config(git_worktree=str(self.remote), command=["git", "rev-parse", "HEAD"])
        preflight = self.cli("doctor", "check").stdout
        self.assertIn("Source mode: git_worktree", preflight)
        self.assertIn(f'Remote repository: "{self.remote}"', preflight)
        self.assertIn(f"[PASS] Remote Git commit {base}", preflight)
        self.assertEqual(set(self.cli("files", "check").stdout.splitlines()),
                         {"src/changed", "src/deleted", "src/binary", "src/new file", "src/staged.ignore"})
        rid = self.cli("run", "check", "--request-id", "worktree-check", "--timeout", "10").stdout.strip()
        self.assertEqual(self.cli("log", rid).stdout.strip(), base)
        run_src = self.store / "demo" / rid / "src"
        self.assertEqual((run_src / "src/changed").read_text(), "final edit\n")
        self.assertEqual((run_src / "src/binary").read_bytes(), b"new\x00binary\xff")
        self.assertEqual(os.readlink(run_src / "src/new file"), "changed")
        self.assertTrue((run_src / "src/staged.ignore").is_file())
        self.assertFalse((run_src / "src/other.ignore").exists())
        self.assertFalse((run_src / "src/deleted").exists())
        receipt = self.receipt(rid)
        self.assertNotIn(".git", receipt["files"])
        self.assertEqual(receipt["git_commit"], base)
        self.assertEqual(receipt["git_worktree"], str(self.remote))
        self.assertEqual(self.git("status", "--porcelain"), before)
        self.assertEqual((self.remote / "src/changed").read_text(), "remote edit\n")
        self.assertEqual(self.cli("start", "check", "--request-id", "worktree-check").stdout.strip(), rid)

    def test_worktree_refuses_missing_commit(self):
        (self.local / "extra").touch()
        self.git("add", "extra")
        self.commit("local commit")
        self.config(git_worktree=str(self.remote), command="true")
        result = self.cli("start", "check", "--request-id", "missing-base", check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not have local HEAD", result.stderr)
        self.assertFalse((self.store / "demo" / result.stdout.strip()).exists())
        self.assertEqual(len(self.git("worktree", "list", cwd=self.remote).splitlines()), 1)
        self.git("fetch", "-q", str(self.local), "HEAD", cwd=self.remote)
        recovered = self.cli("run", "check", "--request-id", "missing-base", "--timeout", "10")
        self.assertEqual(recovered.stdout, result.stdout)
        self.assertEqual(self.receipt(recovered.stdout.strip())["git_commit"], self.git("rev-parse", "HEAD"))

    @unittest.skipUnless(shutil.which("rsync"), "requires rsync on both ends")
    def test_remote_basis_supplies_first_snapshot_without_mutating_reference(self):
        rsync = shlex.quote(shutil.which("rsync"))
        report = self.root / "transfer.log"
        self.executable("rsync", f'case " $* " in *" --server "*) exec {rsync} "$@";; esac\n'
                        f'exec {rsync} --itemize-changes --out-format="%i %n" "$@" >{shlex.quote(str(report))}')
        self.executable("ssh", 'if [ "$#" -gt 1 ]; then\n'
                        '    while [ "$#" -gt 1 ] && [ "${1#-o}" != "$1" ]; do shift; done\n'
                        '    shift\nfi\nexec /bin/sh -c "$*"')
        (self.local / "src/changed").write_text("local edit\n")
        (self.local / "src/deleted").unlink()
        self.config(remote_basis=str(self.remote), command=["cat", "changed"])
        rid = self.cli("run", "check", "--timeout", "10").stdout.strip()
        self.assertEqual(self.cli("log", rid).stdout.strip(), "local edit")
        self.assertRegex(report.read_text(), r"(?m)^[<>]f.*changed$")
        self.assertNotRegex(report.read_text(), r"(?m)^[<>]f.*binary$")
        receipt = self.receipt(rid)
        self.assertIn("src/binary", receipt["files"])
        self.assertNotIn("src/deleted", receipt["files"])
        self.assertTrue((self.remote / "src/deleted").exists())
