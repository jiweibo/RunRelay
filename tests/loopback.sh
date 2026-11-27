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
  "host": "loopback",
  "project": "ci",
  "include": ["scripts/"],
  "tasks": {
    "ok": {"cwd": "scripts", "command": ["bash", "check.sh"]},
    "fail": {"cwd": "scripts", "env": {"RC": "37"}, "command": ["bash", "check.sh"]}
  }
}
JSON
"$cli" doctor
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
# Retained v0.1.001 snapshots and project config names remain readable after migration.
mv -- runrelay.json agent-remote.json
mv -- "$fixture/remote/.runrelay" "$fixture/remote/.agent-remote"
test "$("${cli%/*}/agent-remote" status "$rid2")" = 37
"$cli" log "$rid" | grep -Fx first
echo "Loopback SSH integration passed"
