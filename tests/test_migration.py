import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
RUN_ID = "20261127T130000Z-abcdef0123"


class MigrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.repo = self.home / "project"
        self.repo.mkdir()
        self.remote = self.home / "server"
        self.remote.mkdir()
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.env = {**os.environ, "XDG_CONFIG_HOME": str(self.home / "config"),
                    "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
                    "SERVER": str(self.remote)}
        ssh = self.bin / "ssh"
        ssh.write_text('#!/bin/bash\ncd "$SERVER" && exec /bin/sh -c "${!#}"\n')
        ssh.chmod(0o755)
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        (self.repo / "build.sh").write_text("echo complete\n")

    def cli(self, *args, executable="runrelay", check=True):
        return subprocess.run([str(ROOT / executable), *args], cwd=self.repo, env=self.env,
                              check=check, capture_output=True, text=True)

    def test_named_task_and_standalone_install(self):
        # An installation containing only the CLI can configure general tasks.
        installed = self.bin / "runrelay"
        installed.write_bytes((ROOT / "runrelay").read_bytes())
        installed.chmod(0o755)
        (self.repo / "src").mkdir()
        (self.repo / "src/source.txt").write_text("test")
        self.cli("init", "--target", "lab", "--script", "build.sh", "--name", "build",
                 "--cwd", "src", "--include", "src", "--env", "MODE=debug", executable=installed)
        config = json.loads((self.repo / "runrelay.json").read_text())
        task = config["tasks"]["build"]
        self.assertEqual(task["env"], {"MODE": "debug"})
        output = subprocess.check_output(task["command"], cwd=self.repo / task["cwd"], text=True)
        self.assertEqual(output, "complete\n")
        self.assertEqual(self.cli("--version", executable="agent-remote").stdout,
                         self.cli("--version", executable=installed).stdout)

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires Linux diagnostic utilities")
    def test_read_existing_config_target_and_run(self):
        cfg = {"project": "alpha", "target": "lab", "include": ["build.sh"],
               "tasks": {"build": "bash build.sh"}}
        (self.repo / "agent-remote.json").write_text(json.dumps(cfg))
        target = self.home / "config/agent-remote/targets/lab.json"
        target.parent.mkdir(parents=True)
        target.write_text('{"host":"fixture"}')
        old = self.remote / ".agent-remote/alpha" / RUN_ID
        old.mkdir(parents=True)
        (old / "output.log").write_text("build failed\n")
        (old / "exit").write_text("17\n")
        self.assertEqual(self.cli("files").stdout, "build.sh\n")
        self.assertEqual(self.cli("status", RUN_ID).stdout, "17\n")
        self.assertEqual(self.cli("result", RUN_ID, check=False).returncode, 17)
        self.assertEqual(self.cli("log", RUN_ID, executable="agent-remote").stdout, "build failed\n")
        bundle = Path(self.cli("fetch", RUN_ID, "--output", str(self.home / "logs")).stdout.strip())
        self.assertEqual((bundle / "output.log").read_text(), "build failed\n")
        self.assertEqual(json.loads((bundle / "report.json").read_text())["exit_code"], 17)
        new_project = self.repo / "runrelay.json"
        self.cli("init", "--target", "lab", "--script", "build.sh", check=False)
        self.assertFalse(new_project.exists())
        # Both configurations can coexist, with an explicit override for the old one.
        (self.repo / "other").write_text("new\n")
        new_project.write_text(json.dumps({**cfg, "include": ["other"]}))
        self.assertEqual(self.cli("files").stdout, "other\n")
        self.assertEqual(self.cli("--config", "agent-remote.json", "files").stdout, "build.sh\n")
