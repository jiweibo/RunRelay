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

    def write_files_config(self, filename, included_file):
        (self.repo / included_file).touch()
        (self.repo / filename).write_text(json.dumps({
            "project": "test", "host": "lab", "include": [included_file],
        }))

    def test_reads_dotfile_when_default_is_missing(self):
        self.write_files_config(".runrelay.json", "dotfile.txt")
        self.assertEqual(self.cli("files").stdout, "dotfile.txt\n")

    def test_default_and_explicit_config_take_precedence(self):
        self.write_files_config(".runrelay.json", "dotfile.txt")
        self.write_files_config("runrelay.json", "default.txt")
        self.write_files_config("custom.json", "custom.txt")
        self.assertEqual(self.cli("files").stdout, "default.txt\n")
        self.assertEqual(self.cli("--config", "custom.json", "files").stdout, "custom.txt\n")

    def test_missing_explicit_config_does_not_fall_back(self):
        self.write_files_config("runrelay.json", "default.txt")
        self.write_files_config(".runrelay.json", "dotfile.txt")
        result = self.cli("--config", "missing.json", "files", check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing.json", result.stderr)

    def test_invalid_default_config_does_not_fall_back(self):
        self.write_files_config(".runrelay.json", "dotfile.txt")
        (self.repo / "runrelay.json").write_text("{")
        result = self.cli("files", check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Expecting property name", result.stderr)

    def test_missing_default_configs_reports_both_names(self):
        result = self.cli("files", check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Looked for runrelay.json and .runrelay.json", result.stderr)

    def test_project_requires_an_ssh_host(self):
        (self.repo / "runrelay.json").write_text(json.dumps({"project": "demo"}))
        result = self.cli("files", check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Set 'host' to an SSH alias", result.stderr)

    def test_invalid_project_venv_is_rejected_by_init(self):
        result = self.cli("init", "--host", "lab", "--script", "build.sh", "--venv", "venv", check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("venv must be an absolute Linux path", result.stderr)

    def test_init_uses_default_name_with_existing_dotfile(self):
        self.write_files_config(".runrelay.json", "dotfile.txt")
        dotfile = self.repo / ".runrelay.json"
        original = dotfile.read_bytes()
        self.cli("init", "--host", "lab", "--script", "build.sh")
        self.assertTrue((self.repo / "runrelay.json").is_file())
        self.assertEqual(dotfile.read_bytes(), original)

    def test_init_can_write_explicit_config(self):
        self.cli("--config", ".runrelay.json", "init", "--host", "lab", "--script", "build.sh")
        self.assertTrue((self.repo / ".runrelay.json").is_file())
        self.assertFalse((self.repo / "runrelay.json").exists())

    def test_init_resource_flags_and_project_defaults(self):
        self.cli("init", "--host", "lab", "--script", "build.sh", "--resource", "gpu0",
                 "--resource", "port:18901", "--resource-wait", "30",
                 "--resource-dir", "/srv/relay-team", "--venv", "/opt/venvs/test")
        config = json.loads((self.repo / "runrelay.json").read_text())
        self.assertEqual(config["host"], "lab")
        self.assertEqual(config["resource_dir"], "/srv/relay-team")
        self.assertEqual(config["venv"], "/opt/venvs/test")
        spec = config["tasks"]["test"]
        self.assertEqual(spec["resources"], ["gpu0", "port:18901"])
        self.assertEqual(spec["resource_wait"], 30)

    def test_init_accepts_remote_workspace_without_reference(self):
        self.cli("init", "--host", "lab", "--script", "build.sh", "--remote-workspace", "/srv/relay/app")
        spec = json.loads((self.repo / "runrelay.json").read_text())["tasks"]["test"]
        self.assertEqual(spec["remote_workspace"], "/srv/relay/app")
        self.assertNotIn("remote_basis", spec)

    def test_named_task_and_standalone_install(self):
        # An installation containing only the CLI can configure general tasks.
        installed = self.bin / "runrelay"
        installed.write_bytes((ROOT / "runrelay").read_bytes())
        installed.chmod(0o755)
        (self.repo / "src").mkdir()
        (self.repo / "src/source.txt").write_text("test")
        self.cli("init", "--host", "lab", "--script", "build.sh", "--name", "build",
                 "--cwd", "src", "--include", "src", "--env", "MODE=debug",
                 "--remote-root", "/srv/relay", "--history-retention", "2h", executable=installed)
        config = json.loads((self.repo / "runrelay.json").read_text())
        self.assertEqual((config["remote_root"], config["history_retention"]), ("/srv/relay", "2h"))
        task = config["tasks"]["build"]
        self.assertEqual(task["env"], {"MODE": "debug"})
        output = subprocess.check_output(task["command"], cwd=self.repo / task["cwd"], text=True)
        self.assertEqual(output, "complete\n")
