import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

CLI = Path(__file__).resolve().parents[1] / "runrelay"
rr = runpy.run_path(str(CLI))


def has_tool(command, flag, prefix):
    binary = shutil.which(command)
    if not binary:
        return False
    version = subprocess.run([binary, flag], capture_output=True, text=True)
    return version.returncode == 0 and version.stdout.startswith(prefix)


class VendorBundleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vendor = self.root / "source"
        self.vendor.mkdir()
        self.archive = self.root / "vendor.tar.gz"

    def test_deterministic_pack_and_modes(self):
        binary = self.vendor / "test file"
        binary.write_text("abc")
        binary.chmod(0o755)
        (self.vendor / "folder").mkdir()
        (self.vendor / "link").symlink_to(binary.name)
        # macOS temporary paths often start with /var, a symlink to /private/var.
        alias = self.root / "source-alias"
        alias.symlink_to(self.vendor, target_is_directory=True)
        rr["pack_vendor"](alias, self.archive)
        data = self.archive.read_bytes()
        os.utime(binary, (0, 0))
        rr["pack_vendor"](self.vendor, self.archive)
        self.assertEqual(data, self.archive.read_bytes())
        output = self.root / "result"
        output.mkdir()
        rr["unpack_vendor"](self.archive, output)
        self.assertEqual((output / "link").read_text(), "abc")
        self.assertFalse((output / "link").is_symlink())
        self.assertTrue(os.access(output / binary.name, os.X_OK))
        self.assertTrue((output / "folder").is_dir())

    def test_rejects_links_and_paths_outside_bundle(self):
        (self.vendor / "external").symlink_to(self.root)
        with self.assertRaisesRegex(ValueError, "link"):
            rr["pack_vendor"](self.vendor, self.archive)
        for name, filetype in (("../out", tarfile.REGTYPE), ("/outside", tarfile.REGTYPE),
                               ("link", tarfile.SYMTYPE), ("hard", tarfile.LNKTYPE)):
            with self.subTest(name=name):
                with tarfile.open(self.archive, "w:gz") as archive:
                    item = tarfile.TarInfo(name)
                    item.type = filetype
                    archive.addfile(item, io.BytesIO())
                with self.assertRaisesRegex(ValueError, "Invalid vendor"):
                    rr["unpack_vendor"](self.archive, self.vendor)

    def test_pin_validation_and_lock_binding(self):
        for deps in ("go", {"cpp": "a" * 64}, {"go": "../xx"}, {"rust": None}):
            with self.subTest(deps=deps), self.assertRaises(ValueError):
                rr["task_vendor_setup"](deps)
        with self.assertRaises(FileNotFoundError):
            rr["vendor_inputs"]("rust", self.vendor)
        (self.vendor / "go.mod").write_text("module example.org/app")
        self.assertEqual(rr["vendor_inputs"]("go", self.vendor).keys(), {"go.mod"})
        (self.vendor / "go.sum").touch()
        self.assertEqual(rr["vendor_inputs"]("go", self.vendor).keys(), {"go.mod", "go.sum"})

    def prepare(self, kind, output):
        return subprocess.check_output([sys.executable, str(CLI), "deps", "prepare", "--kind", kind,
                                        "--source", str(self.vendor), "--output", str(self.root / output)],
                                       cwd=self.root, text=True).strip()

    @unittest.skipUnless(has_tool("go", "version", "go version go"), "requires Go")
    def test_prepare_go_module_with_local_replacement(self):
        lib = self.root / "lib"
        lib.mkdir()
        (lib / "go.mod").write_text("module example.org/lib\n\ngo 1.18\n")
        (lib / "lib.go").write_text("package lib\n")
        mod = self.vendor / "go.mod"
        mod.write_text("module example.org/app\n\ngo 1.18\n\nrequire example.org/lib v1.0.0\n"
                       "replace example.org/lib => ../lib\n")
        (self.vendor / "main.go").write_text('package main\nimport _ "example.org/lib"\nfunc main() {}\n')
        original = mod.read_bytes()
        self.assertEqual(self.prepare("go", "one"), self.prepare("go", "two"))
        self.assertEqual(mod.read_bytes(), original)
        self.assertFalse((self.vendor / "go.sum").exists())
        with tarfile.open(self.root / "one/vendor.tar.gz") as tar:
            self.assertIn("example.org/lib/lib.go", tar.getnames())

    @unittest.skipUnless(has_tool("cargo", "--version", "cargo "), "requires Cargo")
    def test_cargo_workspace_without_external_dependencies(self):
        (self.vendor / "Cargo.toml").write_text('[workspace]\nmembers = ["app"]\nresolver = "2"\n')
        member = self.vendor / "app"
        (member / "src").mkdir(parents=True)
        (member / "Cargo.toml").write_text('[package]\nname="app"\nversion="1.0.0"\nedition="2021"\n')
        (member / "src/lib.rs").touch()
        subprocess.run(["cargo", "generate-lockfile", "--offline"], cwd=self.vendor, check=True)
        self.assertEqual(self.prepare("rust", "one"), self.prepare("rust", "two"))
        with tarfile.open(self.root / "one/vendor.tar.gz") as tar:
            self.assertEqual(tar.getnames(), [])

    def test_transfer_failures_retry_and_zero_bytes_on_hit(self):
        (self.vendor / "file").write_bytes(b"dep")
        rr["pack_vendor"](self.vendor, self.archive)
        contents = self.archive.read_bytes()
        meta = {"format": "runrelay-vendor-v1", "kind": "go", "inputs": {"go.mod": "2" * 64},
                "cargo_config": "", "size": len(contents), "sha256": hashlib.sha256(contents).hexdigest()}
        digest = rr["bundle_digest"](meta)
        cache = self.root / "cache"
        functions = [rr[k] for k in ("bundle_digest", "validate_vendor", "unpack_vendor", "vendor_install_worker")]
        command = rr["deps_worker_command"]({}, sys.executable, functions, "vendor_install_worker(*sys.argv[1:])",
                                            (str(cache), digest))
        def install(data):
            return subprocess.run(["bash", "-c", command], input=(json.dumps(meta) + "\n").encode() + data,
                                  capture_output=True)
        for data in (contents[:8], b"x" * len(contents)):
            result = install(data)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((cache / ".deps/vendor/go" / digest).exists())
        first = install(contents)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(json.loads(first.stdout.splitlines()[-1])["uploaded_bytes"], len(contents))
        again = install(b"")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(len(again.stdout.splitlines()), 1)
        self.assertEqual(json.loads(again.stdout)["uploaded_bytes"], 0)


if __name__ == "__main__":
    unittest.main()
