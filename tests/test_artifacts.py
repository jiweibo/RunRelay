import contextlib
import fcntl
import hashlib
import io
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


cli = runpy.run_path(str(Path(__file__).resolve().parents[1] / "runrelay"))
RID = "20261127T000000Z-1234567890"
GET = cli["get_artifact"]
LIST = cli["list_artifacts"]


@unittest.skipUnless(sys.platform.startswith("linux"), "requires GNU tools to simulate the remote host")
class ArtifactTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.project = cli["RemoteProject"]("fixture", "project", root, 3600)
        self.run = Path(self.project.run_dir(RID))
        self.artifacts = self.run / "artifacts"
        self.directory = root / "downloads"
        self.artifacts.mkdir(parents=True)
        self.transport = 'exec bash -c "$1"'
        def argv(host, script):
            return ["bash", "-c", self.transport, "fixture", script]
        ssh = patch.dict(GET.__globals__, ssh_argv=argv)
        ssh.start()
        self.addCleanup(ssh.stop)

    def put(self, name, data):
        path = self.artifacts / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def get(self, name, digest=None):
        return GET(self.project, RID, name, self.directory, digest)

    def test_listing_and_selected_download(self):
        name = "trace dir/rank '2'\n采样.gz"
        data = bytes(range(256)) * 5000
        self.put(name, data)
        self.put("empty", b"")
        self.put(".stage/private", b"hidden")
        self.put("traces/.temp", b"hidden")
        (self.artifacts / "link").symlink_to(self.artifacts / "empty")
        sha = hashlib.sha256(data).hexdigest()
        rows = LIST(self.project, RID)
        self.assertEqual([row["name"] for row in rows], ["empty", name])
        self.assertEqual(rows[-1], {"name": name, "size_bytes": len(data), "sha256": sha})
        self.assertEqual(self.get(name, sha.upper()).read_bytes(), data)
        self.assertFalse((self.directory / "empty").exists())
        self.assertEqual(self.get("empty").stat().st_size, 0)
        self.assertEqual(self.get(name).read_bytes(), data)

    def test_legacy_missing_root_and_bad_paths(self):
        self.artifacts.rmdir()
        self.assertEqual(LIST(self.project, RID), [])
        with self.assertRaises(ValueError):
            self.get("missing")
        self.artifacts.symlink_to(self.run)
        with self.assertRaises(ValueError):
            LIST(self.project, RID)
        for name in ("", "/tmp/file", "../exit", "a/../b", "a/.stage/f", "a//b", "a/", "./x"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.get(name)

    def test_links_and_existing_local_files(self):
        self.put("nested/data", b"original")
        (self.artifacts / "alias").symlink_to(self.artifacts / "nested")
        with self.assertRaises(ValueError):
            self.get("alias/data")
        self.directory.mkdir()
        (self.directory / "nested").symlink_to(self.run)
        with self.assertRaises(OSError):
            self.get("nested/data")
        self.assertFalse((self.run / "data").exists())
        (self.directory / "nested").unlink()
        (self.directory / "nested").mkdir()
        dest = self.directory / "nested/data"
        dest.write_bytes(b"keep me")
        with self.assertRaisesRegex(ValueError, "different contents"):
            self.get("nested/data")
        self.assertEqual(dest.read_bytes(), b"keep me")

    def cut_after(self, size):
        self.transport = ('set -o pipefail; bash -c "$1" | { IFS= read -r header; '
                          'printf "%s\\n" "$header"; head -c ' + str(size) + '; exit 255; }')

    def test_resume_pins_version_and_rejects_corrupt_prefix(self):
        data = bytes(range(256)) * 6000
        self.put("trace", data)
        self.cut_after(128000)
        with self.assertRaisesRegex(ValueError, "interrupted"):
            self.get("trace")
        self.assertFalse((self.directory / "trace").exists())
        part, = self.directory.iterdir()
        self.assertEqual(part.stat().st_size, 128000)
        with part.open("r+b") as stream:
            stream.write(b"damaged")
        self.transport = 'exec bash -c "$1"'
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            self.get("trace")
        self.assertFalse(part.exists())
        self.assertEqual(self.get("trace").read_bytes(), data)

    def test_changed_artifact_starts_a_new_download(self):
        first, second = b"A" * 512000, b"B" * 512000
        self.put("trace", first)
        self.cut_after(32768)
        with self.assertRaises(ValueError):
            self.get("trace")
        self.transport = 'exec bash -c "$1"'
        self.put("trace", second)
        with self.assertRaisesRegex(ValueError, "differs"):
            self.get("trace", hashlib.sha256(first).hexdigest())
        self.assertEqual(self.get("trace").read_bytes(), second)

    def test_disconnect_after_last_byte_still_requires_confirmation(self):
        data = b"complete"
        self.put("metrics", data)
        self.transport = 'bash -c "$1"; exit 255'
        with self.assertRaisesRegex(ValueError, "not confirmed"):
            self.get("metrics")
        self.assertFalse((self.directory / "metrics").exists())
        self.transport = 'exec bash -c "$1"'
        message = io.StringIO()
        with contextlib.redirect_stderr(message):
            self.assertEqual(self.get("metrics").read_bytes(), data)
        self.assertIn("Resuming at byte 8", message.getvalue())

    def test_other_receiver_cannot_append_to_active_partial(self):
        self.put("trace", b"abcd" * 65536)
        self.cut_after(4096)
        with self.assertRaisesRegex(ValueError, "interrupted"):
            self.get("trace")
        self.transport = 'exec bash -c "$1"'
        partial, = self.directory.iterdir()
        with partial.open("r+b") as active:
            fcntl.flock(active, fcntl.LOCK_EX)
            with self.assertRaisesRegex(ValueError, "in progress"):
                self.get("trace")
        self.assertEqual(partial.stat().st_size, 4096)
        self.assertEqual(self.get("trace").read_bytes(), b"abcd" * 65536)

    def test_source_modified_during_transfer(self):
        src = self.put("trace", b"before")
        command = cli["bash_command"](cli["ARTIFACT_SCRIPT"], str(self.run), "get", "trace")
        with subprocess.Popen(["bash", "-c", command], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as proc:
            self.assertTrue(proc.stdout.readline().startswith(b"ARTIFACT 6 "))
            src.write_bytes(b"after!")
            _, error = proc.communicate(b"0\n", timeout=5)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(b"changed during download", error)
