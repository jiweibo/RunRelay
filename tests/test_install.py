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
        self.executable = self.directory / "runrelay"
        # Exercise the installer and CLI updater with a local GitHub Contents response.
        (self.root / "sitecustomize.py").write_text(
            'import os, urllib.request\n'
            'from pathlib import Path\n'
            'from urllib.error import HTTPError\n'
            'from urllib.parse import parse_qs, urlsplit\n'
            'def local(request, timeout):\n'
            '    ref = parse_qs(urlsplit(request.full_url).query)["ref"][0]\n'
            '    Path(os.environ["INSTALL_REF_LOG"]).write_text(ref)\n'
            '    if ref == "missing-ref":\n'
            '        raise HTTPError(request.full_url, 404, "Not Found", None, None)\n'
            '    return open(os.environ["INSTALL_FIXTURE"], "rb")\n'
            'urllib.request.urlopen = local\n'
        )
        self.response = self.root / "response.json"
        self.ref_log = self.root / "ref.txt"
        self.env = {**os.environ, "PYTHONPATH": str(self.root), "RUNRELAY_INSTALL_DIR": str(self.directory),
                    "INSTALL_FIXTURE": str(self.response), "INSTALL_REF_LOG": str(self.ref_log)}
        self.env.pop("RUNRELAY_REF", None)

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
                self.executable.write_bytes(b"previous installation")
            result = self.install()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.executable.read_bytes(), source)
            self.assertTrue(os.access(self.executable, os.X_OK))

    def test_failed_download_preserves_previous_installation(self):
        self.directory.mkdir()
        self.executable.write_bytes(b"previous")
        for response in (b'{"incomplete":', json.dumps({**self.blob(b"short"), "size": 100}).encode(),
                         json.dumps(self.blob(b"print('invalid version')")).encode()):
            with self.subTest(response=response):
                self.response.write_bytes(response)
                self.assertNotEqual(self.install().returncode, 0)
                self.assertEqual(self.executable.read_bytes(), b"previous")
                self.assertEqual(list(self.directory.iterdir()), [self.executable])

    def install_current_cli(self):
        self.directory.mkdir()
        source = (ROOT / "runrelay").read_bytes()
        self.executable.write_bytes(source)
        self.executable.chmod(0o700)
        return source

    def update(self, *args):
        return subprocess.run([str(self.executable), "update", *args], cwd=self.root, env=self.env,
                              capture_output=True, text=True)

    def test_update_replaces_the_running_installation(self):
        self.install_current_cli()
        new_script = b'#!/usr/bin/env python3\nprint("v0.1.999")\n'
        self.response.write_text(json.dumps(self.blob(new_script)))
        self.env["RUNRELAY_INSTALL_DIR"] = str(self.root / "unused")
        self.env["RUNRELAY_REF"] = "preview"
        result = self.update("--ref", "release/v0.1.999")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Updated RunRelay to v0.1.999", result.stdout)
        self.assertEqual(self.ref_log.read_text(), "release/v0.1.999")
        self.assertEqual(self.executable.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.executable.read_bytes(), new_script)
        self.assertEqual(subprocess.check_output([str(self.executable), "--version"], text=True).strip(), "v0.1.999")
        self.assertEqual(list(self.directory.iterdir()), [self.executable])
        self.assertFalse((self.root / "unused").exists())

    def test_update_skips_identical_download_and_selects_default_ref(self):
        source = self.install_current_cli()
        self.response.write_text(json.dumps(self.blob(source)))
        inode = self.executable.stat().st_ino
        for ref in ("main", "preview"):
            with self.subTest(ref=ref):
                result = self.update()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("already up to date", result.stdout)
                self.assertEqual(self.ref_log.read_text(), ref)
                self.assertEqual(self.executable.stat().st_ino, inode)
                self.env["RUNRELAY_REF"] = "preview"

    def test_update_failure_preserves_the_executable(self):
        original = self.install_current_cli()
        bad_digest = {**self.blob(b"short"), "sha": "0" * 40}
        invalid_version = self.blob(b"print('invalid version')")
        for blob, message in ((bad_digest, "did not match"), (invalid_version, "unexpected version")):
            with self.subTest(message=message):
                self.response.write_text(json.dumps(blob))
                result = self.update()
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
                self.assertEqual(self.executable.read_bytes(), original)
                self.assertEqual(list(self.directory.iterdir()), [self.executable])

        result = self.update("--ref", "missing-ref")
        self.assertEqual(result.returncode, 1)
        self.assertIn("HTTP 404", result.stderr)
        self.assertEqual(self.executable.read_bytes(), original)
