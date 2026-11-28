import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import tempfile
import time
import unittest

rr = runpy.run_path(str(Path(__file__).resolve().parents[1] / "runrelay"))


class ResourceConfigTests(unittest.TestCase):
    def test_names_and_legacy_defaults(self):
        parse = rr["task_resources"]
        self.assertEqual(parse({}), {})
        self.assertEqual(parse({"resources": ["port:18901", "GPU0"]}),
                         {"resources": ["gpu0", "port:18901"], "resource_wait": 0})
        for spec in ({"resources": "gpu0"}, {"resources": ["gpu0", "GPU0"]}, {"resources": ["../gpu0"]},
                     {"resources": ["gpu\n0"]}, {"resource_wait": 1},
                     {"resources": ["gpu0"], "resource_wait": True}, {"resources": ["gpu0"], "resource_wait": -1}):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                parse(spec)


@unittest.skipUnless(Path("/proc/sys/kernel/random/boot_id").is_file(), "uses Linux flock and procfs")
class ResourceLockTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = dict(os.environ, HOME=tmp.name)
        self.project = rr["RemoteProject"]("lab", "example", rr["remote_root"]("~/one"), 3600)

    def worker(self, number, names, command):
        rid = f"20260101T000000Z-{number:010x}"
        path = self.root / f"run-{number}"
        path.mkdir()
        setup, _ = rr["resource_wrapper"](self.project, rid, "task", f"op-{number}",
                                          {"resources": names, "resource_wait": 0})
        proc = subprocess.Popen(["bash", "-c", setup + '\nrr_acquire || exit $?\nexec 7>&-\n' + command],
                                cwd=path, env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True)
        def cleanup():
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=5)
        self.addCleanup(cleanup)
        return proc

    def leases(self):
        script = rr["RESOURCE_REGISTRY"] + '\nset -eu\nrr_open_registry\nflock -x 7\nrr_scan list'
        output = subprocess.check_output(["bash", "-c", script], env=self.env, text=True)
        return [json.loads(line.split("\t", 2)[2]) for line in output.splitlines()]

    def test_simultaneous_overlapping_requests(self):
        cmd = 'touch "$HOME/started"; while [[ ! -e "$HOME/release" ]]; do sleep .05; done'
        workers = [self.worker(i, ["gpu0", f"other{i}"], cmd) for i in range(6)]
        deadline = time.monotonic() + 8
        while sum(p.poll() is not None for p in workers) < 5 and time.monotonic() < deadline:
            time.sleep(.03)
        self.assertEqual(sum(p.returncode == 75 for p in workers), 5)
        rows = self.leases()
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(rows[0]["resources"]), 2)
        (self.root / "release").touch()
        self.assertEqual(sorted(p.wait(timeout=4) for p in workers), [0, 75, 75, 75, 75, 75])
        self.assertEqual(self.leases(), [])

    def test_worker_death_and_inherited_lock(self):
        proc = self.worker(0, ["gpu0"], "sleep 30 & echo $! >child; wait")
        child_file = self.root / "run-0/child"
        for _ in range(150):
            if child_file.exists() and child_file.read_text().strip():
                break
            time.sleep(.02)
        child = int(child_file.read_text())
        proc.kill()
        proc.wait(timeout=5)
        self.assertEqual(self.worker(1, ["gpu0"], "true").wait(timeout=5), 75)
        os.kill(child, signal.SIGKILL)
        for _ in range(100):
            if not self.leases():
                break
            time.sleep(.02)
        self.assertEqual(self.worker(2, ["gpu0"], "true").wait(timeout=5), 0)
        self.assertEqual(self.leases(), [])


@unittest.skipUnless(os.geteuid() == 0 and Path("/proc").is_dir(), "requires two Linux UIDs")
class CrossAccountTests(unittest.TestCase):
    def test_shared_group_across_uids(self):
        import pwd
        import shlex

        first = pwd.getpwnam("daemon")
        second = pwd.getpwnam("nobody")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            root.chmod(0o755)
            shared = root / "group locks"
            shared.mkdir()
            os.chown(shared, 0, second.pw_gid)
            shared.chmod(0o2770)
            project = rr["RemoteProject"]("lab", "train", rr["remote_root"]("~/relay"), 3600, str(shared))
            def client(account, script):
                home = root / account.pw_name
                if not home.exists():
                    home.mkdir(mode=0o700)
                    os.chown(home, account.pw_uid, account.pw_gid)
                return subprocess.Popen(["bash", "-c", "umask 077\n" + script], user=account.pw_uid,
                                        group=account.pw_gid, extra_groups=[second.pw_gid], cwd=home,
                                        env=dict(os.environ, HOME=str(home)), stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

            prefix, _ = rr["resource_wrapper"](project, "20260101T000000Z-0000000001", "job", "op",
                                                {"resources": ["gpu0"], "resource_wait": 0})
            acquire = prefix + '\nrr_acquire || exit $?\nexec 7>&-\n'
            holder = client(first, acquire + 'umask; read -r release')
            try:
                self.assertEqual(holder.stdout.readline().strip(), "0077")
                observer = client(second, rr["RESOURCE_REGISTRY"] + "\nset -eu\nrr_shared_dir=" + shlex.quote(str(shared)) +
                                  "\nrr_open_registry\nflock -x 7\nrr_scan list")
                data, err = observer.communicate(timeout=5)
                self.assertEqual(observer.returncode, 0, err)
                self.assertEqual(data.split("\t")[1], first.pw_name)
                contender = client(second, acquire + 'echo entered')
                data, err = contender.communicate(timeout=5)
                self.assertEqual(contender.returncode, 75, err)
                self.assertNotIn("entered", data)
            finally:
                holder.communicate("release\n", timeout=5)
            successor = client(second, acquire + 'echo acquired')
            data, err = successor.communicate(timeout=5)
            self.assertEqual(successor.returncode, 0, err)
            self.assertEqual(data.strip(), "acquired")


if __name__ == "__main__":
    unittest.main()
