#!/usr/bin/env bash
# Called by loopback.sh with its private SSH account home, source tree and keys.
set -euo pipefail
cli=$1 fixture=$2
cd "$fixture/repo"
cat >resource-task.sh <<'TASK'
set -eu
action=$1
echo "$action" >>"$HOME/resource-executions"
if [[ $action == hold ]]; then
    touch "$HOME/holder-ready"
    for _ in {1..1200}; do [[ -f "$HOME/free-gpu" ]] && exit 0; sleep .1; done
    exit 124
fi
[[ $action != failure ]] || exit 7
TASK
python3 - <<'PY'
import json
from pathlib import Path

def task(action, resources, wait=0):
    return {"command": ["bash", "resource-task.sh", action], "resources": resources, "resource_wait": wait}

for name, tasks in (("alpha", {"hold": task("hold", ["port:18901", "GPU0"])}),
                    ("beta", {"clash": task("unwanted", ["gpu0"]),
                              "queue": task("failure", ["cpu", "gpu0"], 60),
                              "expire": task("unwanted", ["port:18901"], 1),
                              "independent": task("independent", ["cpu"])})):
    Path(name + ".json").write_text(json.dumps({"project": name, "host": "loopback", "include": ["resource-task.sh"],
                                                "remote_root": "~/resource " + name, "tasks": tasks}))
PY
a=("$cli" --config alpha.json)
b=("$cli" --config beta.json)
"${a[@]}" doctor
holder=$(RUNRELAY_OWNER='perf agent' "${a[@]}" start hold)
for _ in {1..100}; do [[ -f "$fixture/remote/holder-ready" ]] && break; sleep .05; done
test -f "$fixture/remote/holder-ready"
(cd "$fixture" && "$cli" --host loopback resources --json) >"$fixture/holders.json"
python3 - "$fixture/holders.json" "$holder" <<'PY'
import json, sys
items = json.load(open(sys.argv[1]))
assert [x["name"] for x in items] == ["gpu0","port:18901"]
assert all(x["owner"] == "perf agent" and x["project"] == "alpha" and x["task"] == "hold"
           and x["run_id"] == sys.argv[2] and sys.argv[2] in x["remote_dir"] for x in items)
PY
rc=0
"${b[@]}" run clash --timeout 20 >"$fixture/clash-id" 2>"$fixture/clash-log" || rc=$?
test "$rc" = 75
grep -F "$holder" "$fixture/clash-log" >/dev/null
waiter=$("${b[@]}" start queue --request-id resource-retry)
for _ in {1..40}; do [[ $("${b[@]}" status "$waiter") == waiting_resources ]] && break; sleep .1; done
rc=0
state=$("${b[@]}" result "$waiter") || rc=$?
test "$rc:$state" = 75:waiting_resources
snapshot=$("${b[@]}" fetch "$waiter" --output "$fixture/waiting-errors")
python3 - "$snapshot/report.json" <<'PYWAIT'
import json, sys
with open(sys.argv[1]) as f:
    report = json.load(f)
assert report["state"] == "waiting_resources" and report["exit_code"] is None
PYWAIT
test "$("${b[@]}" start queue --request-id resource-retry)" = "$waiter"
"${b[@]}" history --json | python3 -c 'import json,sys; assert any(r["state"]=="waiting_resources" for r in json.load(sys.stdin))'
# wait must keep polling on resource contention; the local timeout does not cancel the waiter.
rc=0
"${b[@]}" wait "$waiter" --timeout 1 2>"$fixture/local-wait-log" || rc=$?
test "$rc" = 1
grep -F 'Wait timed out' "$fixture/local-wait-log" >/dev/null
"${b[@]}" run independent --timeout 20
rc=0
"${b[@]}" run expire --timeout 15 >"$fixture/expire-id" 2>"$fixture/expire-log" || rc=$?
test "$rc" = 75
grep -F 'Resources unavailable after 1s' "$fixture/expire-log" >/dev/null
touch "$fixture/remote/free-gpu"
"${a[@]}" wait "$holder" --timeout 15
rc=0
"${b[@]}" wait "$waiter" --timeout 20 || rc=$?
test "$rc" = 7
test "$("${b[@]}" resources --json)" = '[]'
test "$(cat "$fixture/remote/resource-executions")" = $'hold\nindependent\nfailure'
"${b[@]}" inspect "$waiter" --json | python3 -c 'import json,sys; r=json.load(sys.stdin); assert r["receipt"]["resources"]==["cpu","gpu0"] and r["exit_code"]==7'
echo "Named resource coordination passed"
