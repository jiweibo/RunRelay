#!/usr/bin/env bash
# Exercise the installed OpenSSH and rsync on one Linux host as the current user.
# All keys, SSH config, repository files and remote run data live in the fixture.
set -euo pipefail
cli=$(cd "$(dirname "$0")/.." && pwd)/runrelay
sshd_bin=${SSHD_BIN:-/usr/sbin/sshd}
for program in uv go cargo rustc git ssh ssh-keygen rsync python3 "$sshd_bin"; do
    command -v "$program" >/dev/null || { echo "Missing dependency: $program" >&2; exit 1; }
done
# Select actual toolchain binaries before the server switches to a temporary HOME.
export PATH="$(go env GOROOT)/bin:$(rustc --print sysroot)/bin:$PATH"
fixture=$(mktemp -d)
sshd_pid=
cleanup() {
    if [[ -n $sshd_pid ]]; then
        kill "$sshd_pid" 2>/dev/null || true
        wait "$sshd_pid" 2>/dev/null || true
    fi
    rm -rf -- "$fixture"
}
trap cleanup EXIT
mkdir -p "$fixture"/{bin,repo/scripts,remote,cache,config}
ssh_bin=$(command -v ssh)
ssh-keygen -q -t ed25519 -N '' -f "$fixture/client"
ssh-keygen -q -t ed25519 -N '' -f "$fixture/host"
port=$(python3 - <<'PY'
import socket
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    print(sock.getsockname()[1])
PY
)
user=$(id -un)
cat >"$fixture/sshd.conf" <<CFG
ListenAddress 127.0.0.1
Port $port
HostKey "$fixture/host"
PidFile "$fixture/sshd.pid"
AuthorizedKeysFile "$fixture/client.pub"
PubkeyAuthentication yes
AuthenticationMethods publickey
PasswordAuthentication no
KbdInteractiveAuthentication no
UsePAM no
AllowUsers $user
PermitRootLogin prohibit-password
DisableForwarding yes
StrictModes no
ForceCommand "$fixture/remote-shell"
CFG
# Both ssh commands and the rsync server process start in a temporary remote home.
{
    echo '#!/bin/bash'
    printf 'export HOME=%q PATH=%q\n' "$fixture/remote" "$PATH"
    printf 'export PROFILE_NAME=%q\n' $'two\nlines'
    cat <<'REMOTE'
cd "$HOME" || exit 1
if [[ -f hold-ack && $SSH_ORIGINAL_COMMAND == *"UPLOAD %s"* ]]; then
    /bin/bash -c "$SSH_ORIGINAL_COMMAND" | while IFS= read -r line; do
        if [[ $line == STARTED* ]]; then
            while [[ -e hold-ack ]]; do sleep .05; done
        fi
        printf '%s\n' "$line"
    done
    exit "${PIPESTATUS[0]}"
fi
if [[ $SSH_ORIGINAL_COMMAND == *"ARTIFACT %s"* ]]; then
    if [[ -f hold-artifact ]]; then
        /bin/bash -c "$SSH_ORIGINAL_COMMAND" | {
            IFS= read -r header
            printf '%s\n' "$header"
            head -c 262144
            while [[ -f hold-artifact ]]; do sleep .05; done
            cat
        }
        exit "${PIPESTATUS[0]}"
    elif [[ -f capture-offset ]]; then
        tee capture-offset | /bin/bash -c "$SSH_ORIGINAL_COMMAND"
        exit "${PIPESTATUS[1]}"
    fi
fi
exec /bin/bash -c "$SSH_ORIGINAL_COMMAND"
REMOTE
} >"$fixture/remote-shell"
printf '[127.0.0.1]:%s %s\n' "$port" "$(cat "$fixture/host.pub")" >"$fixture/known_hosts"
cat >"$fixture/client.conf" <<CFG
Host loopback
    HostName 127.0.0.1
    User $user
    Port $port
    IdentityFile "$fixture/client"
    IdentitiesOnly yes
    UserKnownHostsFile "$fixture/known_hosts"
    GlobalKnownHostsFile /dev/null
    StrictHostKeyChecking yes
CFG
printf '#!/bin/bash\nif [[ -n ${TEST_RR_SSH_PID:-} && ( ${!#} == *"UPLOAD %%s"* || ${!#} == *"ARTIFACT %%s"* ) ]]; then echo $$ >"$TEST_RR_SSH_PID"; fi\nexec %q -F %q "$@"\n' "$ssh_bin" "$fixture/client.conf" >"$fixture/bin/ssh"
chmod 700 "$fixture/bin/ssh" "$fixture/remote-shell"
export PATH="$fixture/bin:$PATH" XDG_STATE_HOME="$fixture/state" XDG_CACHE_HOME="$fixture/cache" XDG_CONFIG_HOME="$fixture/config"
"$sshd_bin" -D -e -f "$fixture/sshd.conf" 2>"$fixture/sshd.log" &
sshd_pid=$!
for _ in {1..40}; do
    if ssh -oBatchMode=yes loopback true 2>"$fixture/client.log"; then break; fi
    if ! kill -0 "$sshd_pid" 2>/dev/null; then break; fi
    sleep .25
done
if ! ssh -oBatchMode=yes loopback true; then
    cat "$fixture/sshd.log" >&2
    exit 1
fi
cd "$fixture/repo"
git init -q
cat > scripts/check.sh <<'TASK'
set -eu
cat "value with spaces"
score=100
[[ $(cat "value with spaces") == first ]] || score=94
if [[ -f "$HOME/experiment-executions" ]]; then
    echo "$score" >>"$HOME/experiment-executions"
    if [[ $score == 94 ]]; then
        while [[ -f "$HOME/pause-candidate" ]]; do sleep .05; done
    fi
fi
printf '{"values":{"rate":%d},"conditions":{"batch":4}}\n' "$score" >"$RUNRELAY_DIAGNOSTICS_DIR/metrics.json"
echo rewritten-by-task >"value with spaces"
echo "stderr marker" >&2
printf 'phase=cpu-check rc=%s\n' "${RC:-0}" > "$RUNRELAY_DIAGNOSTICS_DIR/check.log"
exit "${RC:-0}"
TASK
echo committed >'scripts/value with spaces'
git add scripts
git -c user.name=Fixture -c user.email=test@localhost commit -qm baseline
echo first >'scripts/value with spaces'
printf 'old' >scripts/removed
ln -s removed scripts/link
printf '#!/bin/sh\n' >scripts/executable
cat > runrelay.json <<'JSON'
{
  "target": "lab",
  "project": "ci",
  "include": ["scripts/"],
  "inspect_env": ["PROFILE_NAME", "ABSENT_RUNRELAY_VAR", "OVERRIDE"],
  "metrics": {"rate": {"unit": "items/s", "direction": "higher", "max_regression_pct": 5}},
  "tasks": {
    "ok": {"cwd": "scripts", "env": {"OVERRIDE": "task"}, "command": ["bash", "check.sh"]},
    "fail": {"cwd": "scripts", "env": {"RC": "37"}, "command": ["bash", "check.sh"]}
  }
}
JSON
"$cli" add-target lab --host loopback --remote-root "~/team's relay work" --env OVERRIDE=target --env PRIVATE=hidden-marker
"$cli" doctor
test "$("$cli" history --json)" = '[]'
rid=$("$cli" start ok)
"$cli" wait "$rid" --timeout 30
test "$("$cli" status "$rid")" = 0
"$cli" log "$rid" | grep -Fx first
# Same timestamp and byte count on the next submission exercise checksum comparison.
touch -r 'scripts/value with spaces' "$fixture/mtime"
echo later >'scripts/value with spaces'
rm -- scripts/removed scripts/link
odd=$'added\nfile'
touch "scripts/$odd"
ln -s "$odd" scripts/link
chmod +x scripts/executable
touch -r "$fixture/mtime" 'scripts/value with spaces'
rc=0
rid2=$("$cli" run fail --output "$fixture/errors" --timeout 30) || rc=$?
test "$rc" -eq 37
test "$("$cli" status "$rid2")" = 37
bundle=$("$cli" fetch "$rid2" --output "$fixture/errors")
python3 - "$fixture/errors" "$bundle" "$rid2" <<'PY'
import json
from pathlib import Path
import sys
parent, bundle, rid = sys.argv[1:]
reports = list(Path(parent).glob("*/report.json"))
assert len(reports) == 2 and (Path(bundle) / "report.json") in reports
for path in reports:
    report = json.loads(path.read_text())
    assert (report["run_id"], report["exit_code"], report["state"]) == (rid, 37, "failed")
    assert (path.parent / "diagnostics/check.log").read_text() == "phase=cpu-check rc=37\n"
    assert (path.parent / "output.log").read_text().splitlines() == ["later", "stderr marker"]
PY
"$cli" log "$rid" | grep -Fx first
base="$fixture/remote/team's relay work/ci"
test -f "$base/$rid2/src/scripts/value with spaces"
"$cli" history --json >"$fixture/history.json"
python3 - "$fixture/history.json" "$rid" "$rid2" <<'PYH'
import json
from pathlib import Path
import sys
history = json.loads(Path(sys.argv[1]).read_text())
assert [r["run_id"] for r in history] == [sys.argv[3], sys.argv[2]]
assert [r["state"] for r in history] == ["failed", "succeeded"]
assert [r["exit_code"] for r in history] == [37, 0]
assert all(r["history_retention_seconds"] == 3600 and r["finished_at"] for r in history)
PYH
# Expire a history record without delaying the test or changing the system clock.
echo "$(( $(date +%s) - 3601 )) 37" >"$base/.history/$rid2/end"
test "$("$cli" --remote-root "$fixture/remote/other root" history --json)" = '[]'
"$cli" history --json >"$fixture/history.json"
python3 - "$fixture/history.json" "$rid" <<'PYH'
import json, sys
with open(sys.argv[1]) as f:
    assert [r["run_id"] for r in json.load(f)] == [sys.argv[2]]
PYH
test ! -d "$base/.history/$rid2"
test "$("$cli" result "$rid")" = 0
test "$("$cli" status "$rid2")" = 37
"$cli" log "$rid2" | grep -Fx later
# A new submission prunes on its own. A project override applies to new runs.
echo "$(( $(date +%s) - 3601 )) 0" >"$base/.history/$rid/end"
python3 - <<'PYCFG'
from pathlib import Path
import json
p = Path("runrelay.json")
p.write_text(json.dumps({**json.loads(p.read_text()), "history_retention": "5m"}))
PYCFG
rid3=$("$cli" run ok --timeout 30)
test ! -d "$base/.history/$rid"
"$cli" history --json >"$fixture/history.json"
python3 - "$fixture/history.json" "$rid3" <<'PYH'
import json, sys
with open(sys.argv[1]) as f:
    record, = json.load(f)
assert record["run_id"] == sys.argv[2] and record["history_retention_seconds"] == 300
PYH
# The history entry has expired and the task overwrote its own input. Inspect the original bytes.
"$cli" inspect "$rid" --json >"$fixture/receipt.json"
"$cli" compare "$rid" "$rid3" --check --json >"$fixture/compare.json" && rc=0 || rc=$?
test "$rc" -eq 2
"$cli" compare "$rid" "$rid" --check | grep -Fx 'Verdict: pass'
"$cli" compare "$rid" "$rid2" --check > /dev/null && rc=0 || rc=$?
test "$rc" -eq 3
python3 - "$fixture" <<'PYEXP'
from pathlib import Path
import hashlib, json, subprocess, sys
root = Path(sys.argv[1])
raw = (root / "receipt.json").read_text()
assert "hidden-marker" not in raw
record = json.loads(raw)
receipt = record["receipt"]
assert record["metrics"] == {"rate": 100} and record["exit_code"] == 0
assert receipt["git_commit"] == subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
assert receipt["command"] == ["bash", "check.sh"] and receipt["cwd"] == "scripts"
assert receipt["environment"] == {"ABSENT_RUNRELAY_VAR": None, "OVERRIDE": "task", "PROFILE_NAME": "two\nlines"}
assert receipt["files"]["scripts/value with spaces"]["sha256"] == hashlib.sha256(b"first\n").hexdigest()
assert receipt["files"]["scripts/link"]["type"] == "symlink"
report = json.loads((root / "compare.json").read_bytes())
assert not report["changes"] and report["verdict"] == "regressed"
assert report["files"] == {"added": ["scripts/added\nfile"], "removed": ["scripts/removed"],
                           "modified": ["scripts/executable", "scripts/link", "scripts/value with spaces"]}
assert report["metrics"]["rate"]["change_pct"] == -6
PYEXP
# Simulate a broken metric writer; the receipt and genuine exit code are still readable.
metrics="$base/$rid3/diagnostics/metrics.json"
truncate -s 1048577 "$metrics"
"$cli" inspect "$rid3" --json | python3 -c 'import json,sys; r=json.load(sys.stdin); assert "1 MiB" in r["metrics_error"] and r["exit_code"] == 0'
printf 'invalid' >"$metrics"
"$cli" compare "$rid" "$rid3" --check > /dev/null && rc=0 || rc=$?
test "$rc" -eq 3
rm "$metrics"
ln -s "$base/$rid/diagnostics/metrics.json" "$metrics"
"$cli" inspect "$rid3" --json | python3 -c 'import json,sys; r=json.load(sys.stdin); assert not r["metrics"] and r["metrics_error"]'
# Old snapshots retain exit/log metadata; reconstructing their original sources would be misleading.
rm "$base/$rid/receipt.json"
"$cli" inspect "$rid" --json | python3 -c 'import json,sys; r=json.load(sys.stdin); assert r["receipt"] is None and r["state"]=="succeeded"'
"$cli" compare "$rid" "$rid3" --check > /dev/null && rc=0 || rc=$?
test "$rc" -eq 3
# Hold only the launch acknowledgement in the fixture, then kill the real SSH
# client after the task writes its PID. A second client must attach to that run.
cat >scripts/once.sh <<'TASK'
set -eu
printf '%s\n' "$$" >>"$HOME/executions"
while [[ -e $HOME/hold-task ]]; do sleep .05; done
exit 19
TASK
python3 - <<'PY'
import json
from pathlib import Path
p = Path("runrelay.json")
cfg = json.loads(p.read_bytes())
cfg["tasks"]["once"] = "bash scripts/once.sh"
p.write_text(json.dumps(cfg))
PY
touch "$fixture/remote/hold-ack" "$fixture/remote/hold-task"
TEST_RR_SSH_PID="$fixture/ssh.pid" "$cli" start once --request-id retry-test >"$fixture/first.id" &
first_client=$!
for _ in {1..200}; do
    [[ -s "$fixture/remote/executions" && -s "$fixture/ssh.pid" ]] && break
    sleep .05
done
test -s "$fixture/remote/executions"
kill -KILL "$(cat "$fixture/ssh.pid")"
if wait "$first_client"; then echo "Expected lost acknowledgement" >&2; exit 1; fi
rm "$fixture/remote/hold-ack"
# A new local state directory simulates an independent client. The remote record
# is authoritative even when the local tree no longer has the entry point.
mv scripts/once.sh "$fixture/once.sh"
retried=$(XDG_STATE_HOME="$fixture/other-client" "$cli" start once --request-id retry-test)
test "$retried" = "$(cat "$fixture/first.id")"
test "$("$cli" status "$retried")" = running
rm "$fixture/remote/hold-task"
"$cli" run once --request-id retry-test --output "$fixture/errors" --timeout 30 >"$fixture/retry.id" && rc=0 || rc=$?
test "$rc" -eq 19
test "$(cat "$fixture/retry.id")" = "$retried"
test "$(wc -l <"$fixture/remote/executions")" -eq 1
"$cli" requests --json | python3 -c 'import json,sys; assert any(r["request_id"] == "retry-test" and r["task"] == "once" for r in json.load(sys.stdin))'
if XDG_STATE_HOME="$fixture/third-client" "$cli" start ok --request-id retry-test; then exit 1; fi
mv "$fixture/once.sh" scripts/once.sh
# Simultaneous first submissions also converge; a fresh request is an intentional new job.
"$cli" start once --request-id concurrent >"$fixture/concurrent1.id" &
p1=$!
XDG_STATE_HOME="$fixture/other-client" "$cli" start once --request-id concurrent >"$fixture/concurrent2.id" &
p2=$!
wait "$p1"; wait "$p2"
cmp "$fixture/concurrent1.id" "$fixture/concurrent2.id"
test "$(wc -l <"$fixture/remote/executions")" -eq 2
test "$(cat "$fixture/concurrent1.id")" != "$retried"

# Use two uncommitted Git working trees and the same CPU-only benchmark task.
mkdir "$fixture/baseline"
cp -a scripts "$fixture/baseline/"
git -C "$fixture/baseline" init -q
echo first >"$fixture/baseline/scripts/value with spaces"
experiment=(experiment ok --baseline "$fixture/baseline" --rounds 3 --experiment-id series --json --check)
touch "$fixture/remote/experiment-executions" "$fixture/remote/pause-candidate"
"$cli" "${experiment[@]}" --timeout 3 > /dev/null && rc=0 || rc=$?
test "$rc" -eq 1
test "$(wc -l <"$fixture/remote/experiment-executions")" -eq 2
rm "$fixture/remote/pause-candidate"
"$cli" "${experiment[@]}" >"$fixture/series.json" && rc=0 || rc=$?
test "$rc" -eq 2
"$cli" "${experiment[@]}" >"$fixture/resumed.json" && rc=0 || rc=$?
test "$rc" -eq 2
cmp "$fixture/series.json" "$fixture/resumed.json"
test "$(wc -l <"$fixture/remote/experiment-executions")" -eq 6
python3 - "$fixture/series.json" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
assert r["verdict"] == "regressed"
assert [row["order"] for row in r["rounds"]] == [["baseline","candidate"],["candidate","baseline"],["baseline","candidate"]]
ids = {row[arm]["run_id"] for row in r["rounds"] for arm in row["order"]}
assert len(ids) == 6
for arm in ("baseline","candidate"):
    assert len({row[arm]["snapshot_sha256"] for row in r["rounds"]}) == 1
assert r["metrics"]["rate"]["baseline"] == {"median":100,"mad":0}
assert r["metrics"]["rate"]["candidate"] == {"median":94,"mad":0}
PY
echo changed >"$fixture/baseline/scripts/value with spaces"
if "$cli" "${experiment[@]}" > /dev/null; then exit 1; else test "$?" -eq 1; fi
# Publish a large file from a failed run. Diagnostics remain small and the
# operator can first download only the summary.
cat >scripts/publish.sh <<'TASK'
set -eu
mkdir -p "$RUNRELAY_ARTIFACTS_DIR/traces"
printf 'kernelA 12 ms\n' >"$RUNRELAY_ARTIFACTS_DIR/hotspots.log"
dd if=/dev/urandom of="$RUNRELAY_ARTIFACTS_DIR/traces/rank 0.bin" bs=1048576 count=3 status=none
exit 17
TASK
python3 - <<'PY'
import json
from pathlib import Path
p = Path("runrelay.json")
cfg = json.loads(p.read_bytes())
cfg["tasks"]["publish"] = "bash scripts/publish.sh"
p.write_text(json.dumps(cfg))
PY
artid=$("$cli" run publish --output "$fixture/art-errors" --timeout 30) && rc=0 || rc=$?
test "$rc" -eq 17
test -z "$(find "$fixture/art-errors" -name '*.bin')"
"$cli" artifacts list "$artid" --json >"$fixture/art-list.json"
digest=$(python3 - "$fixture/art-list.json" <<'PY'
import json, sys
entries = json.load(open(sys.argv[1]))
assert [e["name"] for e in entries] == ["hotspots.log", "traces/rank 0.bin"]
assert entries[1]["size_bytes"] == 3 * 1048576
print(entries[1]["sha256"])
PY
)
dest="$fixture/art-downloads"
summary=$("$cli" artifacts get "$artid" hotspots.log --output "$dest")
test "$(cat "$summary")" = 'kernelA 12 ms'
test ! -e "$dest/traces"

# Let a real SSH transfer deliver a prefix, then hold the test connection so
# we can cut it deterministically before the client receives the rest.
touch "$fixture/remote/hold-artifact"
TEST_RR_SSH_PID="$fixture/art-ssh.pid" "$cli" artifacts get "$artid" "traces/rank 0.bin" --output "$dest" &
transfer=$!
partial=
for _ in {1..200}; do
    for file in "$dest"/traces/.runrelay-*.part; do
        if [[ -f $file ]] && (( $(stat -c %s -- "$file") >= 131072 )); then partial=$file; break; fi
    done
    [[ -n $partial ]] && break
    sleep .05
done
test -n "$partial"
kill -KILL "$(cat "$fixture/art-ssh.pid")"
if wait "$transfer"; then echo "Expected interrupted artifact transfer" >&2; exit 1; fi
rm "$fixture/remote/hold-artifact"
test ! -e "$dest/traces/rank 0.bin"
offset=$(stat -c %s -- "$partial")
touch "$fixture/remote/capture-offset"
got=$("$cli" artifacts get "$artid" "traces/rank 0.bin" --sha256 "$digest" --output "$dest")
test "$(cat "$fixture/remote/capture-offset")" = "$offset"
test ! -e "$partial"
cmp -- "$got" "$base/$artid/artifacts/traces/rank 0.bin"
# Production-side Python subprocesses inherit a seccomp filter which denies sockets.
# SSH itself stays outside the filter; all wheels come from the office-side fixture.
mkdir "$fixture/wheel-demo"
python3 "$(dirname "$cli")/tests/test_wheelhouse.py" --fixture "$fixture/wheel-demo"
cat >"$fixture/offline-python" <<'PY'
#!/usr/bin/env python3
import ctypes as c
import errno, os, socket, sys
lib = c.CDLL("libseccomp.so.2")
lib.seccomp_init.argtypes = [c.c_uint32]
lib.seccomp_init.restype = c.c_void_p
lib.seccomp_rule_add.argtypes = [c.c_void_p, c.c_uint32, c.c_int, c.c_uint]
lib.seccomp_load.argtypes = [c.c_void_p]
lib.seccomp_syscall_resolve_name.argtypes = [c.c_char_p]
ctx = lib.seccomp_init(0x7fff0000)  # SCMP_ACT_ALLOW
for name in (b"socket", b"connect"):
    syscall = lib.seccomp_syscall_resolve_name(name)
    if syscall < 0 or lib.seccomp_rule_add(ctx, 0x00050000 | errno.EPERM, syscall, 0):
        sys.exit("Could not install test network filter")
if lib.seccomp_load(ctx):
    sys.exit("Could not activate test network filter")
try:
    socket.socket()
except OSError as exc:
    assert exc.errno == errno.EPERM
else:
    sys.exit("Expected socket creation to fail")
os.execv(sys.executable, [sys.executable, *sys.argv[1:]])
PY
chmod 700 "$fixture/offline-python"
"$cli" deps probe --python "$fixture/offline-python" >"$fixture/wheel-demo/linux.json"
(
    cd "$fixture/wheel-demo"
    # Saved probe works without a project or an SSH connection.
    "$cli" deps prepare --target-info linux.json --lock requirements.lock --wheel-dir available --output bundle >id
)
wheel_opts=(deps install "$fixture/wheel-demo/bundle" --sha256 "$(cat "$fixture/wheel-demo/id")"
            --python "$fixture/offline-python" --json)
"$cli" "${wheel_opts[@]}" >"$fixture/first-install.json"
"$cli" "${wheel_opts[@]}" >"$fixture/second-install.json"
wenv=$(python3 - "$fixture" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
first, second = [json.loads((root / (name + "-install.json")).read_bytes()) for name in ("first", "second")]
assert first["bundle_id"] == second["bundle_id"] == (root / "wheel-demo/id").read_text().strip()
assert not first["reused"] and first["uploaded_wheels"] == 2 and first["uploaded_bytes"] > 0
assert second["reused"] and second["uploaded_wheels"] == 0 and second["uploaded_bytes"] == 0
assert first["venv"] == second["venv"]
print(second["venv"])
PY
)
# A different bundle uses the already verified common wheel; it gets its own venv.
echo 'rr-core==1.0' >"$fixture/wheel-demo/core.lock"
"$cli" deps prepare --python "$fixture/offline-python" --lock "$fixture/wheel-demo/core.lock" \
    --wheel-dir "$fixture/wheel-demo/available" --output "$fixture/wheel-demo/core" >/dev/null
"$cli" deps install "$fixture/wheel-demo/core" --python "$fixture/offline-python" --json >"$fixture/core-install.json"
python3 - "$fixture/core-install.json" "$wenv" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
assert not r["reused"] and r["uploaded_bytes"] == 0 and r["venv"] != sys.argv[2]
PY
# Ordinary RunRelay task uses the managed environment, including a generated entry point.
"$cli" add-target wheel-lab --host loopback --venv "$wenv"
python3 - <<'PY'
import json
from pathlib import Path
cfg = Path("runrelay.json")
data = json.loads(cfg.read_bytes())
data["tasks"]["wheel-test"] = "python -c 'import rr_app, rr_core' && rr-wheel-smoke"
cfg.write_text(json.dumps(data))
PY
wheel_rid=$("$cli" --target wheel-lab run wheel-test --timeout 30)
"$cli" --target wheel-lab log "$wheel_rid" | grep -Fx 'wheelhouse OK'
# The office-side index is stopped before the offline bundle goes over SSH.
uv_demo="$fixture/uv-demo"
python3 "$(dirname "$cli")/tests/test_uv.py" --http-fixture "$uv_demo" "$fixture/wheel-demo/linux.json"
uv_args=(deps install "$uv_demo/offline" --sha256 "$(cat "$uv_demo/id")" --python "$fixture/offline-python" --json)
"$cli" "${uv_args[@]}" >"$uv_demo/first.json"
"$cli" "${uv_args[@]}" >"$uv_demo/second.json"
python3 - "$uv_demo" <<'PYUV'
import json, subprocess, sys
from pathlib import Path
from shlex import join
root = Path(sys.argv[1])
first, second = [json.loads((root / name).read_bytes()) for name in ("first.json", "second.json")]
assert first["uploaded_wheels"] == 1 and first["uploaded_bytes"] > 0 and not first["reused"]
assert second["uploaded_bytes"] == 0 and second["reused"] and first["venv"] == second["venv"]
subprocess.run(["ssh", "loopback", join([second["venv"] + "/bin/python", "-I", "-c", "import rr_uv_http"])], check=True)
PYUV
bash "$(dirname "$cli")/tests/vendor_loopback.sh" "$cli" "$fixture"
bash "$(dirname "$cli")/tests/resource_loopback.sh" "$cli" "$fixture"
echo "Loopback SSH integration passed"
