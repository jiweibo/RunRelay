import base64
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
rr = runpy.run_path(str(ROOT / "runrelay"))


def make_wheel(folder, name, requires=(), extras=(), entry=False, tag="py3-none-any"):
    folder.mkdir(parents=True, exist_ok=True)
    stem = name.replace("-", "_")
    info = stem + "-1.0.dist-info/"
    metadata = f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\nRequires-Python: >=3.8\n"
    metadata += "".join(f"Requires-Dist: {item}\n" for item in requires)
    metadata += "".join(f"Provides-Extra: {item}\n" for item in extras)
    body = {info + "METADATA": metadata + "\n",
            info + "WHEEL": f"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: {tag}\n",
            stem + "/__init__.py": "def main():\n    print('wheelhouse OK')\n"}
    if entry:
        body[info + "entry_points.txt"] = "[console_scripts]\nrr-wheel-smoke = " + stem + ":main\n"
    path = folder / f"{stem}-1.0-{tag}.whl"
    with ZipFile(path, "w") as archive:
        record = []
        for filename, value in body.items():
            data = value.encode()
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
            record.append(f"{filename},sha256={digest},{len(data)}")
            archive.writestr(filename, data)
        archive.writestr(info + "RECORD", "\n".join(record + [info + "RECORD,,"]) + "\n")
    return path


def fixture(root):
    wheels = root / "available"
    make_wheel(wheels, "rr-core")
    make_wheel(wheels, "rr-app", ['rr-core==1.0; sys_platform == "linux"',
                                  'rr-macos-only==1.0; sys_platform == "darwin"'], entry=True)
    (root / "requirements.lock").write_text("rr-app==1.0\nrr-core==1.0\n")


class CrossPlatformPrepareTests(unittest.TestCase):
    def test_saved_linux_profile_selects_compatible_wheel(self):
        from pip._vendor.packaging.markers import default_environment

        arm = "cp311-cp311-manylinux_2_17_aarch64"
        intel = "cp311-cp311-manylinux_2_17_x86_64"
        markers = dict(default_environment(), os_name="posix", sys_platform="linux", platform_machine="aarch64",
                       platform_system="Linux", implementation_name="cpython", platform_python_implementation="CPython",
                       implementation_version="3.11.9", python_version="3.11", python_full_version="3.11.9")
        profile = dict(system="Linux", implementation="cp", machine="aarch64", python="3.11.9",
                       soabi="cpython-311-aarch64-linux-gnu", libc=["glibc", "2.17"], markers=markers,
                       tags=[arm, "py3-none-any"])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for tag in (arm, intel):
                make_wheel(root / "wheels", "rr-native", tag=tag)
            (root / "profile.json").write_text(json.dumps(profile))
            (root / "requirements.lock").write_text("rr-native==1.0 ; platform_machine == 'aarch64'\n")
            result = subprocess.run([sys.executable, str(ROOT / "runrelay"), "deps", "prepare",
                                     "--profile", "profile.json", "--lock", "requirements.lock",
                                     "--wheel-dir", "wheels", "--output", "bundle"], cwd=root, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            manifest = json.loads((root / "bundle/manifest.json").read_text())
            self.assertEqual(manifest["python_profile"], profile)
            self.assertEqual([p.name for p in (root / "bundle/wheels").iterdir()], [f"rr_native-1.0-{arm}.whl"])


@unittest.skipUnless(sys.platform.startswith("linux"), "uses a Linux Python profile")
class WheelhouseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        fixture(self.root)
        self.lock = self.root / "requirements.lock"
        self.wheels = self.root / "available"
        self.profile = rr["wheel_profile"]()
        self.dest = self.root / "bundle"
        self.project = rr["RemoteProject"]("test", "app", self.root / "remote", 3600)

    def prepare(self):
        return rr["prepare_wheels"](self.lock, self.dest, self.profile, self.wheels)

    def test_lock_does_not_accept_network_or_unpinned_inputs(self):
        def parse(text):
            return rr["wheel_pins"](text, self.profile["markers"])
        for value in ("numpy", "numpy==1.*", "-r other.txt", "foo @ https://example.invalid/foo.whl",
                      "--extra-index-url https://example.invalid",
                      "foo>=1", "foo==1 --hash=md5:abc", "foo==1\nFoo==2", "foo["):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse(value)
        h = "a" * 64
        self.assertEqual(parse("foo[bar]==1.2 \\\n  --hash=sha256:" + h + " # comment\n")["foo"],
                         ("foo[bar]==1.2", "1.2", [h]))

    def test_lock_markers_are_selected_for_probed_profile(self):
        self.lock.write_text("rr-app==1.0\nrr-core==1.0 ; sys_platform == 'linux'\n"
                             "rr-core==2.0 ; sys_platform == 'darwin'\n")
        self.prepare()
        wheels = sorted(p.name for p in (self.dest / "wheels").iterdir())
        self.assertEqual(wheels, ["rr_app-1.0-py3-none-any.whl", "rr_core-1.0-py3-none-any.whl"])

    def test_profile_compatibility_and_lock_binding(self):
        bundle_id = self.prepare()
        meta = json.loads((self.dest / "manifest.json").read_bytes())
        self.assertEqual(bundle_id, rr["bundle_digest"](meta))
        check = rr["check_wheel_bundle"]
        for key, value in (("machine", "different"), ("soabi", "other"), ("python", "2.7.9"), ("tags", ["cp39-none-foo"])):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "mismatch|compatible"):
                check(meta, self.lock.read_text(), {**self.profile, key: value})
        with self.assertRaisesRegex(ValueError, "lock checksum"):
            check(meta, "changed", self.profile)
        meta["wheels"][0]["filename"] = "../other.whl"
        with self.assertRaisesRegex(ValueError, "Invalid wheel"):
            check(meta, self.lock.read_text(), self.profile)

    def test_rejects_missing_transitives_and_direct_url_in_wheel(self):
        self.lock.write_text("rr-app==1.0\n")
        with self.assertRaisesRegex(ValueError, "does not satisfy"):
            self.prepare()
        self.assertFalse(self.dest.exists())
        make_wheel(self.wheels, "rr-app", ["foo @ https://example.invalid/foo.whl"])
        with self.assertRaisesRegex(ValueError, "Direct URL"):
            self.prepare()
        self.assertFalse(self.dest.exists())

    def test_nested_extras_follow_profile_markers(self):
        make_wheel(self.wheels, "rr-app", ["rr-core[plugin]"])
        make_wheel(self.wheels, "rr-core", ['missing; extra == "plugin"'], extras=["plugin"])
        with self.assertRaisesRegex(ValueError, "missing"):
            self.prepare()

    def test_interrupted_or_corrupt_upload_never_publishes_an_environment(self):
        digest = self.prepare()
        meta = json.loads((self.dest / "manifest.json").read_bytes())
        command = rr["wheel_worker_command"]({}, sys.executable, "install", str(self.project.root), digest)
        header = (json.dumps([meta, self.lock.read_text()]) + "\n").encode()
        for data, message in ((b"incomplete", b"Interrupted"), (b"x" * meta["wheels"][0]["size"], b"SHA-256")):
            with self.subTest(message=message):
                result = subprocess.run(["bash", "-c", command], input=header + data, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertFalse(list(self.project.root.rglob("ready")))
                self.assertFalse(list((self.project.root / ".deps/wheelhouse/objects").iterdir()))

    def test_install_checks_requested_digest_before_ssh(self):
        self.prepare()
        with patch.dict(rr["install_wheels"].__globals__, ssh_argv=lambda *a: self.fail("unexpected SSH")):
            with self.assertRaisesRegex(ValueError, "--sha256"):
                rr["install_wheels"](self.project, {}, None, self.dest, "0" * 64)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--fixture":
        fixture(Path(sys.argv[2]))
    else:
        unittest.main()
