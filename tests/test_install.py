import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class InstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.directory = self.root / "custom bin"
        self.target = self.directory / "runrelay"
        # Exercise the actual piped installer with a local GitHub Contents response.
        (self.root / "sitecustomize.py").write_text(
            'import os, urllib.request\n'
            'def local(request, timeout):\n'
            '    return open(os.environ["INSTALL_FIXTURE"], "rb")\n'
            'urllib.request.urlopen = local\n'
        )
        self.response = self.root / "response.json"
        self.env = {**os.environ, "PYTHONPATH": str(self.root), "RUNRELAY_INSTALL_DIR": str(self.directory),
                    "INSTALL_FIXTURE": str(self.response)}

    def blob(self, data):
        return {"encoding": "base64", "path": "runrelay", "size": len(data),
                "sha": hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest(),
                "content": base64.b64encode(data).decode()}

    def install(self):
        return subprocess.run(["sh"], input=(ROOT / "install.sh").read_bytes(), env=self.env,
                              capture_output=True)

    def test_fresh_install_and_upgrade(self):
        source = (ROOT / "runrelay").read_bytes()
        self.response.write_text(json.dumps(self.blob(source)))
        for upgrade in (False, True):
            if upgrade:
                self.target.write_bytes(b"previous installation")
            result = self.install()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.target.read_bytes(), source)
            self.assertTrue(os.access(self.target, os.X_OK))

    def test_failed_download_preserves_previous_installation(self):
        self.directory.mkdir()
        self.target.write_bytes(b"previous")
        for response in (b'{"incomplete":', json.dumps({**self.blob(b"short"), "size": 100}).encode(),
                         json.dumps(self.blob(b"print('invalid version')")).encode()):
            with self.subTest(response=response):
                self.response.write_bytes(response)
                self.assertNotEqual(self.install().returncode, 0)
                self.assertEqual(self.target.read_bytes(), b"previous")
                self.assertEqual(list(self.directory.iterdir()), [self.target])
