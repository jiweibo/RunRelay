#!/usr/bin/env bash
set -euo pipefail
mode=${1:-bench}
[[ $mode == bench || $mode == profile ]] || exit 2
: "${MODEL_DIR:?Set MODEL_DIR to a local model directory}"
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
port=${PORT:-18901}
base="http://127.0.0.1:$port"
# Keep originals and published hard links on one filesystem, including large traces.
artifact_dir=${RUNRELAY_ARTIFACTS_DIR:-}
if [[ -n $artifact_dir ]]; then
    out=$(mktemp -d "$artifact_dir/.vllm-$mode.XXXXXXXX")
else
    out=$(mktemp -d "$PWD/../vllm-$mode.XXXXXXXX")
fi
name="test-${out##*/}"
echo "Artifacts: $out"
export HF_HUB_OFFLINE=1
serve=(vllm serve "$MODEL_DIR" --host 127.0.0.1 --port "$port" --served-model-name "$name")
if [[ $mode == profile ]]; then
    command -v trace_processor_shell >/dev/null
    mkdir "$out/traces"
    cfg=$(python3 -c 'import json,sys; print(json.dumps(dict(profiler="torch",torch_profiler_dir=sys.argv[1])))' "$out/traces")
    serve+=(--profiler-config "$cfg")
fi
# Publish bounded snapshots even when either the service or client fails.
publish_logs() {
    local dest=${RUNRELAY_DIAGNOSTICS_DIR:-} log tmp
    [[ -d "$dest" && ! -L "$dest" ]] || return 0
    for log in server.log warmup.log measure.log hotspots.log; do
        [[ -f "$out/$log" && ! -L "$out/$log" ]] || continue
        tmp=$(mktemp "$dest/.vllm-log.XXXXXXXX") || return 1
        if ! tail -c 1048576 -- "$out/$log" >"$tmp" || ! mv -fT -- "$tmp" "$dest/$log"; then
            rm -f -- "$tmp"
            return 1
        fi
    done
}

publish_artifacts() {
    [[ -n $artifact_dir ]] || return 0
    local stage file
    stage=$(mktemp -d "$artifact_dir/.publish.XXXXXXXX") || return 1
    for file in measure.json hotspots.log; do
        [[ -f "$out/$file" && ! -L "$out/$file" ]] || continue
        ln -- "$out/$file" "$stage/$file" || return 1
    done
    if [[ -d "$out/traces" ]]; then
        cp -al -- "$out/traces" "$stage/traces" || return 1
    fi
    mv -T -- "$stage" "$artifact_dir/vllm"
}

cleanup() {
    local rc=$?
    if [[ -n ${pid:-} ]]; then
        kill -TERM -- "-$pid" 2>/dev/null || true
        for _ in {1..20}; do
            kill -0 -- "-$pid" 2>/dev/null || break
            sleep 0.5
        done
        kill -KILL -- "-$pid" 2>/dev/null || true
        wait "$pid" 2>/dev/null || true
    fi
    publish_logs || echo "Could not publish diagnostic logs; originals remain in $out" >&2
    if ! publish_artifacts; then
        echo "Could not publish artifacts; originals remain in $out" >&2
        if (( rc == 0 )); then rc=1; fi
    fi
    exit "$rc"
}
pid=
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
setsid "${serve[@]}" >"$out/server.log" 2>&1 &
pid=$!
deadline=$((SECONDS + ${START_TIMEOUT:-600}))
until curl -fsS --max-time 3 "$base/v1/models" 2>/dev/null |
    python3 -c 'import sys,json; sys.exit(not any(m["id"] == sys.argv[1] for m in json.load(sys.stdin)["data"]))' "$name" 2>/dev/null; do
    if ! kill -0 "$pid" 2>/dev/null || (( SECONDS >= deadline )); then
        tail -c 8192 -- "$out/server.log" >&2
        exit 1
    fi
    sleep 2
done
seed=42
input_len=512
output_len=128
concurrency=${CONCURRENCY:-8}
client=(vllm bench serve --backend vllm --base-url "$base" --model "$MODEL_DIR"
        --served-model-name "$name" --dataset-name random --seed "$seed" --random-input-len "$input_len"
        --random-output-len "$output_len" --ignore-eos --max-concurrency "$concurrency"
        --percentile-metrics ttft,tpot,e2el)
run_batch() {
    local label=$1 count=$2 rc
    timeout "${CLIENT_TIMEOUT:-900}" "${client[@]}" --num-prompts "$count" --save-result \
        --result-dir "$out" --result-filename "$label.json" >"$out/$label.log" 2>&1 || {
            rc=$?
            tail -c 8192 -- "$out/$label.log" >&2
            return "$rc"
        }
    python3 - "$out/$label.json" "$count" "$label" "$mode" "$concurrency" "$seed" "$input_len" "$output_len" <<'PY'
import json, os, sys
from pathlib import Path
with open(sys.argv[1]) as f:
    r = json.load(f)
if r.get("completed") != int(sys.argv[2]) or r.get("failed", 0):
    sys.exit("Incomplete benchmark: " + sys.argv[1])
metrics = {k: r[k] for k in ("output_throughput", "p99_ttft_ms", "p99_tpot_ms", "p99_e2el_ms")
           if k in r and r[k] is not None}
print(json.dumps({"completed": r["completed"], **metrics}))
if sys.argv[3] == "measure" and os.environ.get("RUNRELAY_DIAGNOSTICS_DIR"):
    conditions = {"mode": sys.argv[4], "prompts": int(sys.argv[2]), "concurrency": int(sys.argv[5]),
                  "seed": int(sys.argv[6]), "input_len": int(sys.argv[7]), "output_len": int(sys.argv[8])}
    dest = Path(os.environ["RUNRELAY_DIAGNOSTICS_DIR"]) / "metrics.json"
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps({"values": metrics, "conditions": conditions}, allow_nan=False))
    tmp.replace(dest)
PY
}
run_batch warmup 4
if [[ $mode == profile ]]; then
    curl -fsS --max-time 120 -X POST "$base/start_profile" -o /dev/null
fi
run_batch measure "${PROMPTS:-64}"
if [[ $mode == profile ]]; then
    curl -fsS --max-time 300 -X POST "$base/stop_profile" -o /dev/null
    shopt -s nullglob globstar
    traces=("$out"/traces/**/*.json "$out"/traces/**/*.json.gz)
    (( ${#traces[@]} )) || { echo "No profiler trace under $out/traces" >&2; exit 1; }
    for trace in "${traces[@]}"; do
        trace_name=$trace
        if [[ -n $artifact_dir ]]; then trace_name="vllm/${trace#"$out"/}"; fi
        printf '\nTrace: %s\n' "$trace_name" >>"$out/hotspots.log"
        trace_processor_shell -q "$script_dir/hotspots.sql" "$trace" >>"$out/hotspots.log" 2>&1 || {
            tail -c 8192 -- "$out/hotspots.log" >&2
            exit 1
        }
    done
    echo "Analyzed ${#traces[@]} trace(s); first 8 KiB of hotspot summary:"
    head -c 8192 -- "$out/hotspots.log"
fi
