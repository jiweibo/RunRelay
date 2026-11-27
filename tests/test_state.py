import contextlib
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock


CLI = Path(__file__).resolve().parents[1] / "runrelay"
loader = importlib.machinery.SourceFileLoader("runner_state_cli", str(CLI))
module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(module)


class StateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name)
        self.project = module.RemoteProject("lab", "test", module.remote_root("~/.runrelay"), 3600)

    def probe(self):
        return subprocess.check_output(
            ["bash", "-c", module.REMOTE_STATE + "\nrunner_state"],
            cwd=self.run_dir, text=True,
        ).strip()

    def test_old_or_unconfirmed_run_without_identity(self):
        self.assertEqual(self.probe(), "unknown")
        (self.run_dir / "output.log").write_text("started\n")
        self.assertEqual(self.probe(), "unknown")
        (self.run_dir / "exit").write_text("75\n")
        self.assertEqual(self.probe(), "75")

    @unittest.skipUnless(Path("/proc/sys/kernel/random/boot_id").is_file(), "requires Linux procfs")
    def test_runner_identity_and_kill(self):
        command = module.RUNNER_ID + "\necho ready; read -r line"
        with subprocess.Popen(["bash", "-c", command], cwd=self.run_dir, text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            try:
                self.assertEqual(proc.stdout.readline(), "ready\n")
                identity = self.run_dir / "runner.id"
                boot, pid, ticks = identity.read_text().split()
                self.assertEqual(self.probe(), "running")
                identity.write_text(f"{boot} {pid} {int(ticks) + 1}\n")
                self.assertEqual(self.probe(), "interrupted")
                identity.write_text(f"00000000-0000-0000-0000-000000000000 {pid} {ticks}\n")
                self.assertEqual(self.probe(), "interrupted")
                identity.write_text(f"{boot} {pid} {ticks}\n")
            finally:
                proc.kill()
                proc.wait()
            self.assertEqual(self.probe(), "interrupted")
            (self.run_dir / "exit").write_text("7\n")
            self.assertEqual(self.probe(), "7")

    def test_poll_timeout_limits_transport(self):
        with mock.patch.object(module, "read_state", side_effect=subprocess.TimeoutExpired("ssh", 2)) as probe:
            with self.assertRaisesRegex(ValueError, "timed out"):
                module.wait_for_task(self.project, "rid", None, 2)
            self.assertGreater(probe.call_args.args[-1], 0)
            self.assertLessEqual(probe.call_args.args[-1], 2)

    def test_interrupted_wait_collects_existing_log(self):
        with mock.patch.object(module, "read_state", return_value="interrupted"):
            with mock.patch.object(module, "fetch_run", return_value=self.run_dir) as fetch:
                with open(os.devnull, "w") as null, contextlib.redirect_stderr(null):
                    self.assertEqual(module.wait_for_task(self.project, "rid", None, None), 125)
                fetch.assert_called_once_with(self.project, "rid", None)
