import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class InitTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.repo = self.home / "project"
        self.repo.mkdir()
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.env = {**os.environ, "XDG_CONFIG_HOME": str(self.home / "config")}
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        (self.repo / "build.sh").write_text("echo complete\n")

    def cli(self, *args, executable="runrelay", check=True):
        return subprocess.run([str(ROOT / executable), *args], cwd=self.repo, env=self.env,
                              check=check, capture_output=True, text=True)

    def test_init_resource_flags_and_shared_target(self):
        self.cli("init", "--target", "lab", "--script", "build.sh", "--resource", "gpu0",
                 "--resource", "port:18901", "--resource-wait", "30")
        spec = json.loads((self.repo / "runrelay.json").read_text())["tasks"]["test"]
        self.assertEqual(spec["resources"], ["gpu0", "port:18901"])
        self.assertEqual(spec["resource_wait"], 30)
        self.cli("add-target", "lab", "--host", "gpu", "--resource-dir", "/srv/relay-team")
        target = Path(self.env["XDG_CONFIG_HOME"]) / "runrelay/targets/lab.json"
        self.assertEqual(json.loads(target.read_text())["resource_dir"], "/srv/relay-team")

    def test_named_task_and_standalone_install(self):
        # An installation containing only the CLI can configure general tasks.
        installed = self.bin / "runrelay"
        installed.write_bytes((ROOT / "runrelay").read_bytes())
        installed.chmod(0o755)
        (self.repo / "src").mkdir()
        (self.repo / "src/source.txt").write_text("test")
        self.cli("init", "--target", "lab", "--script", "build.sh", "--name", "build",
                 "--cwd", "src", "--include", "src", "--env", "MODE=debug",
                 "--remote-root", "/srv/relay", "--history-retention", "2h", executable=installed)
        config = json.loads((self.repo / "runrelay.json").read_text())
        self.assertEqual((config["remote_root"], config["history_retention"]), ("/srv/relay", "2h"))
        task = config["tasks"]["build"]
        self.assertEqual(task["env"], {"MODE": "debug"})
        output = subprocess.check_output(task["command"], cwd=self.repo / task["cwd"], text=True)
        self.assertEqual(output, "complete\n")
