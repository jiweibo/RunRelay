import json
import io
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch


CLI = runpy.run_path(str(Path(__file__).resolve().parents[1] / "runrelay"))
FETCH = CLI["fetch_run"]
RID = "20261127T000000Z-1234567890"


@unittest.skipUnless(sys.platform.startswith("linux"), "uses Linux to simulate the remote host")
class TestFetch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.downloads = self.root / "downloads"
        self.remote = self.root / ".runrelay" / "project" / RID
        self.remote.mkdir(parents=True)
        (self.remote / "exit").write_text("13\n")
        (self.remote / "output.log").write_bytes(b"example traceback\n" * 200000)
        self.transport = self.root / "loopback"
        self.transport.write_text(
            "#!/bin/bash\n"
            'cd "$REMOTE_ROOT" || exit 1\n'
            'case "$FETCH_MODE" in\n'
            '  truncated) bash -c "${!#}" | head -c 10000 ;;\n'
            '  disconnected) bash -c "${!#}" && exit 255 ;;\n'
            '  streaming)\n'
            '    bash -c "${!#}" | {\n'
            '      head -c 2000000\n'
            '      for attempt in {1..100}; do\n'
            '        compgen -G "$REMOTE_ROOT/downloads/.*/output.log" >/dev/null && break\n'
            '        sleep 0.02\n'
            '      done\n'
            '      compgen -G "$REMOTE_ROOT/downloads/.*/output.log" >/dev/null || exit 5\n'
            '      cat\n'
            '    } ;;\n'
            '  complete) exec bash -c "${!#}" ;;\n'
            '  *) exit 2 ;;\n'
            "esac\n"
        )
        self.transport.chmod(0o755)

    def fetch(self, mode):
        def argv(host, command):
            return [str(self.transport), host, command]
        with patch.dict(os.environ, REMOTE_ROOT=str(self.root), FETCH_MODE=mode), \
             patch.dict(FETCH.__globals__, ssh_argv=argv):
            project = CLI["RemoteProject"]("loopback", "project", CLI["remote_root"]("~/.runrelay"), 3600)
            return FETCH(project, RID, self.downloads)

    def test_complete(self):
        result = self.fetch("complete")
        self.assertEqual((result / "output.log").read_bytes(), (self.remote / "output.log").read_bytes())
        report = json.loads((result / "report.json").read_text())
        self.assertEqual((report["state"], report["exit_code"]), ("failed", 13))
        self.assertEqual(list(self.downloads.iterdir()), [result])

    def test_task_diagnostics(self):
        diagnostics = self.remote / "diagnostics"
        diagnostics.mkdir()
        payload = b"x" * (1024 * 1024)
        (diagnostics / "00-main.log").write_bytes(b"header\n" + payload)
        (diagnostics / "00-link").symlink_to(self.remote / "output.log")
        (diagnostics / "00-subdir").mkdir()
        (diagnostics / "00-subdir" / "private").touch()
        (diagnostics / "00 name").touch()
        for number in range(1, 14):
            (diagnostics / f"{number:02}.txt").touch()
        result = self.fetch("complete")
        files = {f.name for f in (result / "diagnostics").iterdir()}
        self.assertEqual(files, {"00-main.log"} | {f"{n:02}.txt" for n in range(1, 12)})
        self.assertEqual((result / "diagnostics/00-main.log").read_bytes(), payload)
        report = json.loads((result / "report.json").read_text())
        self.assertEqual(report["files"]["diagnostics/00-main.log"],
                         {"file_bytes": len(payload) + 7, "saved_bytes": len(payload)})

    def test_skips_linked_diagnostics_directory(self):
        (self.remote / "diagnostics").symlink_to(self.remote)
        result = self.fetch("complete")
        self.assertFalse((result / "diagnostics").exists())

    def test_rejects_unsafe_wire_records(self):
        for name in ("../outside", "diagnostics/../outside", "diagnostics/.hidden",
                     "/absolute", "diagnostics/one/two", "diagnostics/dir name"):
            with self.subTest(name=name):
                stream = io.BytesIO(f"STATE unknown\nFILE {name} 0 0\nEND\n".encode())
                with self.assertRaises(ValueError):
                    CLI["unpack_diagnostics"](stream, self.root)
        records = "".join(f"FILE diagnostics/{n} 0 0\n" for n in range(13))
        stream = io.BytesIO(f"STATE unknown\n{records}END\n".encode())
        with self.assertRaisesRegex(ValueError, "Too many"):
            CLI["unpack_diagnostics"](stream, self.root)

    def test_truncated(self):
        with self.assertRaises(ValueError):
            self.fetch("truncated")
        self.assertEqual(list(self.downloads.iterdir()), [])

    def test_disconnect_after_complete_records(self):
        with self.assertRaisesRegex(ValueError, "SSH command exit 255"):
            self.fetch("disconnected")
        self.assertEqual(list(self.downloads.iterdir()), [])

    def test_stages_file_before_remote_finishes(self):
        result = self.fetch("streaming")
        self.assertEqual((result / "output.log").read_bytes(), (self.remote / "output.log").read_bytes())


if __name__ == "__main__":
    unittest.main()
