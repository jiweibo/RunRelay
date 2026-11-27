#!/usr/bin/env bash
# Exercise the installed OpenSSH and rsync on one Linux host as the current user.
# All keys, SSH config, repository files and remote run data live in the fixture.
set -euo pipefail
cli=$(cd "$(dirname "$0")/.." && pwd)/runrelay
sshd_bin=${SSHD_BIN:-/usr/sbin/sshd}
for program in git ssh ssh-keygen rsync python3 "$sshd_bin"; do
    command -v "$program" >/dev/null || { echo "Missing dependency: $program" >&2; exit 1; }
done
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
    printf '%s\n' 'cd "$HOME" && exec /bin/bash -c "$SSH_ORIGINAL_COMMAND"'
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
printf '#!/bin/bash\nexec %q -F %q "$@"\n' "$ssh_bin" "$fixture/client.conf" >"$fixture/bin/ssh"
chmod 700 "$fixture/bin/ssh" "$fixture/remote-shell"
export PATH="$fixture/bin:$PATH" XDG_CACHE_HOME="$fixture/cache" XDG_CONFIG_HOME="$fixture/config"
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
echo "stderr marker" >&2
printf 'phase=cpu-check rc=%s\n' "${RC:-0}" > "$RUNRELAY_DIAGNOSTICS_DIR/check.log"
exit "${RC:-0}"
TASK
echo first >'scripts/value with spaces'
cat > runrelay.json <<'JSON'
{
  "target": "lab",
  "project": "ci",
  "include": ["scripts/"],
  "tasks": {
    "ok": {"cwd": "scripts", "command": ["bash", "check.sh"]},
    "fail": {"cwd": "scripts", "env": {"RC": "37"}, "command": ["bash", "check.sh"]}
  }
}
JSON
"$cli" add-target lab --host loopback --remote-root "~/team's relay work"
"$cli" doctor
test "$("$cli" history --json)" = '[]'
rid=$("$cli" start ok)
"$cli" wait "$rid" --timeout 30
test "$("$cli" status "$rid")" = 0
"$cli" log "$rid" | grep -Fx first
# Same timestamp and byte count on the next submission exercise checksum comparison.
touch -r 'scripts/value with spaces' "$fixture/mtime"
echo later >'scripts/value with spaces'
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
echo "Loopback SSH integration passed"
