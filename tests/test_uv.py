import functools
import hashlib
import http.server
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

from test_wheelhouse import ROOT, make_wheel, rr


def linux_python_profile():
    from pip._vendor.packaging.markers import default_environment

    markers = dict(default_environment(), os_name="posix", sys_platform="linux", platform_system="Linux",
                   platform_machine="aarch64", python_version="3.12", python_full_version="3.12.1")
    return dict(system="Linux", implementation="cp", machine="aarch64", python="3.12.1",
                soabi="cpython-312-aarch64-linux-gnu", libc=["glibc", "2.17"], markers=markers,
                tags=["cp312-cp312-manylinux_2_17_aarch64", "py3-none-any"])


@unittest.skipUnless(shutil.which("uv"), "requires uv export")
class UvProjectTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.wheels = self.project / "wheels"
        self.profile = linux_python_profile()
        self.profile_path = self.root / "profile.json"
        self.profile_path.write_text(json.dumps(self.profile))
        self.env = dict(os.environ, UV_CACHE_DIR=str(self.root / "uv-cache"),
                        XDG_CACHE_HOME=str(self.root / "cache"), UV_PYTHON_DOWNLOADS="never")
        for name in ("runtime", "linux-only", "mac-only", "dev-pkg", "docs-pkg", "speed-pkg"):
            make_wheel(self.wheels, name)
        self.pyproject = self.project / "pyproject.toml"
        self.pyproject.write_text("""[project]
name = "rr-uv-example"
version = "1.0"
requires-python = ">=3.8"
dependencies = ["runtime", "linux-only; sys_platform == 'linux'", "mac-only; sys_platform == 'darwin'"]
[project.optional-dependencies]
speed = ["speed-pkg"]
[dependency-groups]
dev = ["dev-pkg"]
docs = ["docs-pkg"]
[tool.uv]
no-index = true
find-links = ["wheels"]
""")
        subprocess.run(["uv", "lock", "--offline"], cwd=self.project, env=self.env, check=True, capture_output=True)
        self.lock = self.project / "uv.lock"

    def prepare(self, output, *args, fail=False):
        dest = self.root / output
        r = subprocess.run([sys.executable, str(ROOT / "runrelay"), "deps", "prepare", "--profile", str(self.profile_path),
                            "--output", str(dest), "--offline", *args], cwd=self.project, env=self.env, capture_output=True)
        if fail:
            self.assertNotEqual(r.returncode, 0)
            self.assertFalse(dest.exists())
            return r.stderr.decode()
        self.assertEqual(r.returncode, 0, r.stderr.decode())
        meta = json.loads((dest / "manifest.json").read_bytes())
        self.assertEqual(r.stdout.decode().strip(), rr["bundle_digest"](meta))
        return meta

    def test_selection_autodiscovery_and_markers(self):
        meta = self.prepare("default")
        self.assertEqual(meta["uv"]["lock_sha256"], hashlib.sha256(self.lock.read_bytes()).hexdigest())
        names = lambda m: {w["filename"].split("-")[0] for w in m["wheels"]}
        self.assertEqual(names(meta), {"runtime", "dev_pkg", "linux_only"})
        selection = self.prepare("selected", "--kind", "uv", "--project", str(self.project),
                                 "--no-dev", "--extra", "speed", "--group", "docs")
        self.assertEqual(names(selection), {"runtime", "speed_pkg", "docs_pkg", "linux_only"})
        self.assertEqual(names(self.prepare("docs", "--lock", str(self.lock), "--only-group", "docs")), {"docs_pkg"})

    def test_workspace_member_exports_dependencies_without_local_project(self):
        self.pyproject.write_text(self.pyproject.read_text() + '\n[tool.uv.workspace]\nmembers=["packages/*"]\n')
        member = self.project / "packages/worker"
        member.mkdir(parents=True)
        (member / "pyproject.toml").write_text('[project]\nname="worker"\nversion="1.0"\n'
                                               'requires-python=">=3.8"\ndependencies=["docs-pkg"]\n')
        subprocess.run(["uv", "lock", "--offline"], cwd=self.project, env=self.env, check=True, capture_output=True)
        meta = self.prepare("member", "--package", "worker", "--no-dev")
        self.assertEqual([w["filename"] for w in meta["wheels"]], ["docs_pkg-1.0-py3-none-any.whl"])

    def test_locked_frozen_and_project_python(self):
        original = self.lock.read_bytes()
        self.pyproject.write_text(self.pyproject.read_text().replace('"runtime",', '"runtime==0.1",'))
        self.prepare("stale", "--locked", fail=True)
        self.assertEqual(self.lock.read_bytes(), original)
        self.prepare("frozen", "--frozen", "--no-dev")
        self.assertEqual(self.lock.read_bytes(), original)
        self.profile.update(python="3.7.0")
        self.profile_path.write_text(json.dumps(self.profile))
        self.assertIn("requires Python", self.prepare("incompatible", "--frozen", fail=True))

    def test_external_wheel_dir_must_match_exported_hash(self):
        bad = self.root / "bad"
        shutil.copytree(self.wheels, bad)
        with next(bad.glob("runtime-*.whl")).open("ab") as out:
            out.write(b"tampered")
        self.assertIn("does not match its lock", self.prepare("bad-result", "--wheel-dir", str(bad), fail=True))

    def test_no_dependencies_and_environment_marker_changes(self):
        self.pyproject.write_text('[project]\nname="empty"\nversion="1.0"\nrequires-python=">=3.8"\ndependencies=[]\n')
        subprocess.run(["uv", "lock", "--offline"], cwd=self.project, env=self.env, check=True, capture_output=True)
        meta = self.prepare("empty")
        self.assertEqual(meta["wheels"], [])
        self.assertEqual((self.root / "empty/requirements.lock").read_text(), "")
        info = dict(requires_python=">=3.8", markers=["python_full_version < '3.12.2'"])
        other = dict(self.profile, python="3.12.2", markers=dict(self.profile["markers"], python_full_version="3.12.2"))
        with self.assertRaisesRegex(ValueError, "marker changed"):
            rr["check_uv_profile"](info, self.profile, other)

    def test_locked_platform_and_unsupported_sources(self):
        intel = "uv_platform-1.0-cp312-cp312-manylinux_2_17_x86_64.whl"
        arm = intel.replace("x86_64", "aarch64")
        rows = [{"url": "https://wheels.example/" + name, "hashes": {"sha256": "f"*64}} for name in (intel, arm)]
        pkg = dict(name="uv-platform", version="1.0", wheels=rows)
        export = {"lock-version": "1.0", "packages": [pkg]}
        picks, _ = rr["uv_wheel_plan"](export, self.project, self.profile)
        self.assertEqual(picks["uv-platform"][1], arm)
        for source in ({"wheels": [rows[0]]}, {"vcs": {"type":"git"}}, {"directory": {"path": "../example"}}):
            export["packages"] = [dict(name="uv-platform", version="1.0", **source)]
            with self.assertRaisesRegex(ValueError, "No compatible locked wheel"):
                rr["uv_wheel_plan"](export, self.project, self.profile)


def http_fixture(root, profile):
    """Lock against a real private index, stop it, and hand the offline bundle to loopback.sh."""
    root.mkdir()
    simple = root / "simple"
    folder = simple / "rr-uv-http"
    path = make_wheel(folder, "rr-uv-http", entry=True)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    (folder / "index.html").write_text(f'<a href="{path.name}#sha256={sha}">{path.name}</a>')
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    env = dict(os.environ, UV_CACHE_DIR=str(root / "uv-cache"), XDG_CACHE_HOME=str(root / "cache"),
               UV_PYTHON_DOWNLOADS="never")
    project = root / "project"
    project.mkdir()
    def prepare(dest, *args, check=True):
        return subprocess.run([sys.executable, str(ROOT / "runrelay"), "deps", "prepare", "--profile", str(profile),
                               "--output", str(root/dest), *args], cwd=project, env=env, text=True,
                              stdout=subprocess.PIPE, check=check)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            (project/"pyproject.toml").write_text('[project]\nname="demo"\nversion="1.0"\nrequires-python=">=3.8"\n'
                'dependencies=["rr-uv-http==1.0"]\n[[tool.uv.index]]\nname="office"\ndefault=true\n'
                f'url="http://127.0.0.1:{server.server_port}/simple"\n')
            subprocess.run(["uv", "lock"], cwd=project, env=env, check=True)
            first = prepare("online").stdout.strip()
        finally:
            server.shutdown()
            thread.join()
    # Closed source, completely fresh uv resolver cache. The original archive is served by RunRelay's cache.
    env["UV_CACHE_DIR"] = str(root / "cold-uv-cache")
    second = prepare("offline", "--offline").stdout.strip()
    assert first == second
    (root / "id").write_text(second)
    (root / "cache/runrelay/uv-wheels" / sha).write_bytes(b"corrupt")
    assert prepare("bad", "--offline", check=False).returncode != 0
    assert not (root / "bad").exists()


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--http-fixture":
        http_fixture(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        unittest.main()
