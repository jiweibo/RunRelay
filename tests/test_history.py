import datetime
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
import unittest


CLI = Path(__file__).resolve().parents[1] / "runrelay"
RUNNER = runpy.run_path(str(CLI))
RID = "20261127T120000Z-1234567890"


class StorageConfigTests(unittest.TestCase):
    def test_remote_paths(self):
        path = RUNNER["remote_root"]
        self.assertEqual(str(path("~/jobs and logs")), "jobs and logs")
        self.assertEqual(str(path("/mnt/worker")), "/mnt/worker")
        self.assertEqual(str(path("~")), ".")
        for value in (None, "", "/jobs/../other", "~someone/jobs", "bad\npath"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                path(value)

    def test_durations(self):
        duration = RUNNER["retention_seconds"]
        for value, expected in [(1, 1), ("30s", 30), ("45m", 2700), ("1h", 3600), ("2d", 172800)]:
            with self.subTest(value=value):
                self.assertEqual(duration(value), expected)
        for value in (None, True, 0, "0s", -2, "1day", "1.5h", "999999999d"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                duration(value)


@unittest.skipUnless(sys.platform.startswith("linux"), "simulates the remote Linux host")
class HistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.local = Path(temp.name)
        self.remote = self.local / "server"
        self.remote.mkdir()
        self.storage = self.remote / "runs with spaces" / "app"
        self.config = self.local / "runrelay.json"
        self.config.write_text(json.dumps({"project": "app", "target": "lab"}))
        ssh = self.local / "ssh"
        ssh.write_text('#!/bin/bash\ncd "$SERVER" && exec /bin/sh -c "${!#}"\n')
        ssh.chmod(0o755)
        self.env = {**os.environ, "SERVER": str(self.remote),
                    "PATH": str(self.local) + os.pathsep + os.environ["PATH"],
                    "XDG_CONFIG_HOME": str(self.local / "config")}
        self.cli("add-target", "lab", "--host", "fake", "--remote-root", "~/runs with spaces",
                 "--history-retention", "3h")

    def cli(self, *args):
        return subprocess.check_output([str(CLI), *args], cwd=self.local, env=self.env, text=True)

    def entry(self, *, ttl=3600, finished=None, code=0):
        entry = self.storage / ".history" / RID
        entry.mkdir(parents=True)
        metadata = {"run_id": RID, "task": "build", "submitted_at": "2026-11-27T12:00:00+00:00",
                    "history_retention_seconds": ttl}
        (entry / "record").write_text(f"{ttl}\n{json.dumps(metadata)}\n")
        if finished is not None:
            (entry / "end").write_text(f"{finished} {code}\n")
        return entry

    def history(self, *overrides):
        return json.loads(self.cli(*overrides, "history", "--json"))

    def test_last_result_survives_manual_removal_of_workspace(self):
        finished = int(time.time()) - 1800
        self.entry(finished=finished, code=9)
        row, = self.history()
        self.assertEqual((row["task"], row["state"], row["exit_code"]), ("build", "failed", 9))
        self.assertEqual(datetime.datetime.fromisoformat(row["expires_at"]).timestamp(), finished + 3600)
        self.assertIn(RID, self.cli("history"))

    def test_completion_survives_interruption_between_final_writes(self):
        self.entry()
        run = self.storage / RID
        run.mkdir()
        (run / "exit").write_text("7\n")
        row, = self.history()
        self.assertEqual((row["state"], row["exit_code"]), ("failed", 7))
        self.assertEqual(self.cli("status", RID), "7\n")
        self.assertIsNotNone(row["expires_at"])

    def test_project_and_command_line_root_precedence(self):
        self.entry(finished=int(time.time()))
        self.config.write_text(json.dumps({"project": "app", "target": "lab", "remote_root": "/another/root"}))
        self.assertEqual(self.history(), [])
        records = self.history("--remote-root", str(self.storage.parent))
        self.assertEqual([r["run_id"] for r in records], [RID])

    def test_prune_only_expired_history_under_this_project(self):
        entry = self.entry(ttl=10, finished=int(time.time()) - 10)
        snapshot = self.storage / RID
        snapshot.mkdir()
        (snapshot / "exit").write_text("0\n")
        (snapshot / "output.log").write_text("retained log\n")
        unrelated = self.storage / ".history" / "other-files"
        unrelated.mkdir()
        (unrelated / "keep").touch()
        self.assertEqual(self.history(), [])
        self.assertFalse(entry.exists())
        self.assertTrue((unrelated / "keep").exists())
        self.assertEqual(self.cli("log", RID), "retained log\n")

    def test_active_then_interrupted(self):
        entry = self.entry()
        run = self.storage / RID
        run.mkdir()
        command = RUNNER["RUNNER_ID"] + "\necho ready; read -r line"
        with subprocess.Popen(["bash", "-c", command], cwd=run, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as worker:
            try:
                self.assertEqual(worker.stdout.readline(), "ready\n")
                os.utime(entry / "record", (1, 1))
                row, = self.history()
                self.assertEqual(row["state"], "running")
                self.assertIsNone(row["expires_at"])
            finally:
                worker.kill()
                worker.wait()
        row, = self.history()
        self.assertEqual(row["state"], "interrupted")
        self.assertIsNone(row["finished_at"])
        self.assertIsNone(row["exit_code"])
        self.assertIsNotNone(row["expires_at"])
        os.utime(entry / "observed", (1, 1))
        self.assertEqual(self.history(), [])

    def test_empty_history_no_server_side_files(self):
        self.assertEqual(self.history(), [])
        self.assertFalse(self.storage.exists())
