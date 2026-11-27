import hashlib
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest


cli = runpy.run_path(str(Path(__file__).resolve().parents[1] / "runrelay"))


@unittest.skipUnless(shutil.which("flock") and Path("/proc").exists(), "requires Linux and flock")
class SubmissionTests(unittest.TestCase):
    def test_partial_launch_message_can_retry_same_run(self):
        rid = "20261127T000000Z-0123456789"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = ["bash", "-c", cli["SUBMISSION"], "test", tmp, "operation", rid, "task"]
            # Simulate a closed SSH stream after the header, halfway through the launch message.
            wire = b'{}\n{}\nexit 0\n'
            truncated = hashlib.sha256(wire).hexdigest().encode() + b'\n' + wire[:-2]
            attempt = subprocess.run(script, input=truncated, capture_output=True)
            self.assertNotEqual(attempt.returncode, 0)
            self.assertIn(("UPLOAD " + rid).encode(), attempt.stdout)
            self.assertFalse((root / rid).exists())
            self.assertFalse(list((root / ".requests/operation").glob("upload.*")))
            # Another client proposes a different ID. The remote returns the original reservation.
            script[-2] = "20261127T000001Z-abcdef1234"
            retry = subprocess.run(script, input=b"", capture_output=True)
            self.assertIn(("UPLOAD " + rid).encode(), retry.stdout)
            self.assertFalse((root / rid).exists())

    def test_linked_request_directory_is_not_used_for_staging(self):
        rid = "20261127T000000Z-0123456789"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".requests").mkdir()
            foreign = root / "unrelated"
            source = foreign / "upload.12345678"
            source.mkdir(parents=True)
            (root / ".requests/once").symlink_to(foreign)
            attempt = subprocess.run(["bash", "-c", cli["SUBMISSION"], "test", tmp, "once", rid, "task"],
                                     input=b"", capture_output=True)
            self.assertNotEqual(attempt.returncode, 0)
            self.assertTrue(source.is_dir())
            self.assertFalse((foreign / "record").exists())

    def test_removed_published_run_cannot_be_recreated_by_retry(self):
        rid = "20261127T000000Z-0123456789"
        with tempfile.TemporaryDirectory() as tmp:
            entry = Path(tmp) / ".requests" / "once"
            entry.mkdir(parents=True)
            (entry / "record").write_text(rid + " task\n")
            (entry / "published").touch()
            attempt = subprocess.run(["bash", "-c", cli["SUBMISSION"], "test", tmp, "once", rid, "task"],
                                     input=b"", capture_output=True)
            self.assertNotEqual(attempt.returncode, 0)
            self.assertIn(b"was removed", attempt.stderr)
            self.assertFalse((Path(tmp) / rid).exists())
