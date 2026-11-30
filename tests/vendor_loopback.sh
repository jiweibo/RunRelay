#!/usr/bin/env bash
# Run inside loopback.sh's authenticated SSH fixture.
set -euo pipefail
cli=$1
fixture=$2
src="$fixture/native sources"
mkdir -p "$src"/{go-app,rust-app/src} "$fixture/crate/src"
cd "$src"
git init -q
export GOPATH="$fixture/office-go" GOFLAGS=-modcacherw GOSUMDB=off GOTOOLCHAIN=local GOWORK=off
export CARGO_HOME="$fixture/office-cargo"

# A real Go module proxy and checksum, available only during preparation.
python3 - "$fixture/go-proxy" <<'PY'
from pathlib import Path
import sys
from zipfile import ZipFile
proxy = Path(sys.argv[1]) / "example.org/dep/@v"
proxy.mkdir(parents=True)
module = "module example.org/dep\n\ngo 1.20\n"
(proxy / "v1.0.0.mod").write_text(module)
(proxy / "v1.0.0.info").write_text('{"Version":"v1.0.0","Time":"2024-01-01T00:00:00Z"}')
with ZipFile(proxy / "v1.0.0.zip", "w") as archive:
    archive.writestr("example.org/dep@v1.0.0/go.mod", module)
    archive.writestr("example.org/dep@v1.0.0/dep.go", 'package dep\nconst Message = "go vendor OK"\n')
PY
export GOPROXY="file://$fixture/go-proxy"
cat >go-app/go.mod <<'MOD'
module example.org/app

go 1.20

require example.org/dep v1.0.0
MOD
cat >go-app/main.go <<'GO'
package main
import ("fmt"; "example.org/dep")
func main() {fmt.Println(dep.Message)}
GO
(cd go-app && go mod tidy)

# Prepare a registry crate through a private local registry and a separate Git dependency.
mkdir -p "$fixture/office-registry" "$CARGO_HOME"
cat >"$CARGO_HOME/config.toml" <<TOML
[source.crates-io]
replace-with = "office"
[source.office]
local-registry = "$fixture/office-registry"
TOML
python3 - "$fixture/office-registry" <<'PYCRATE'
import hashlib, io, json, sys, tarfile
from pathlib import Path
registry = Path(sys.argv[1])
crate = registry / "relay-reg-1.0.0.crate"
files = {"Cargo.toml": '[package]\nname="relay-reg"\nversion="1.0.0"\nedition="2021"\n',
         "src/lib.rs": 'pub const SUFFIX: &str = " OK";\n'}
with tarfile.open(crate, "w:gz") as archive:
    for name, content in files.items():
        item = tarfile.TarInfo("relay-reg-1.0.0/" + name)
        data = content.encode()
        item.size = len(data)
        archive.addfile(item, io.BytesIO(data))
index = registry / "index/re/la/relay-reg"
index.parent.mkdir(parents=True)
index.write_text(json.dumps({"name":"relay-reg", "vers":"1.0.0", "deps":[], "features":{}, "yanked":False,
                             "cksum":hashlib.sha256(crate.read_bytes()).hexdigest()}) + "\n")
PYCRATE
git -C "$fixture/crate" init -q
cat >"$fixture/crate/Cargo.toml" <<'TOML'
[package]
name = "relay-dep"
version = "1.0.0"
edition = "2021"
TOML
echo 'pub const MESSAGE: &str = "rust vendor";' >"$fixture/crate/src/lib.rs"
git -C "$fixture/crate" add .
git -C "$fixture/crate" -c user.name=fixture -c user.email=fixture@example.org commit -qm fixture
cat >rust-app/Cargo.toml <<TOML
[package]
name = "relay-app"
version = "1.0.0"
edition = "2021"
[dependencies]
relay-reg = "=1.0.0"
relay-dep = { git = "file://$fixture/crate" }
TOML
echo 'fn main() { println!("{}{}", relay_dep::MESSAGE, relay_reg::SUFFIX); }' >rust-app/src/main.rs
(cd rust-app && cargo generate-lockfile)

python3 - <<'PY'
import json
from pathlib import Path
Path("runrelay.json").write_text(json.dumps({"project": "vendor-test", "host": "loopback",
    "include": ["go-app", "rust-app"], "tasks": {}}))
PY
for lang in go rust; do
    bundle="$fixture/$lang-bundle"
    id=$("$cli" deps prepare --kind "$lang" --source "$lang-app" --output "$bundle")
    "$cli" deps install "$bundle" --sha256 "$id" --json >"$fixture/$lang-first.json"
    "$cli" deps install "$bundle" --sha256 "$id" --json >"$fixture/$lang-second.json"
    python3 - "$lang" "$id" "$fixture" <<'PY'
import json, sys
from pathlib import Path
lang, digest, temp = sys.argv[1:]
root = Path(temp)
first, again = [json.loads((root / f"{lang}-{name}.json").read_bytes()) for name in ("first", "second")]
assert first["uploaded_bytes"] > 0 and not first["reused"]
assert again["uploaded_bytes"] == 0 and again["reused"] and first["path"] == again["path"]
assert first["bundle_id"] == again["bundle_id"] == digest
cfg = Path("runrelay.json")
doc = json.loads(cfg.read_bytes())
doc["inspect_env"] = ["GOPROXY", "CARGO_NET_OFFLINE"]
command = ("go build -mod=vendor -buildvcs=false -o ./demo . && ./demo" if lang == "go" else
           "cargo build --frozen && ./target/debug/relay-app")
doc["tasks"][lang] = {"cwd": lang + "-app", "deps": {lang: digest}, "command":
    [str(root / "offline-python"), "-c", "import os,sys; os.execvp(sys.argv[1], sys.argv[1:])",
     "bash", "-ec", command]}
cfg.write_text(json.dumps(doc))
PY
done
(cd go-app && go clean -modcache)
rm -rf "$fixture/office-registry" "$fixture/go-proxy" "$fixture/crate" "$GOPATH" "$CARGO_HOME"
for lang in go rust; do
    rid=$("$cli" run "$lang" --timeout 150)
    "$cli" log "$rid" | grep -Fx "$lang vendor OK"
    "$cli" inspect "$rid" --json | python3 -c 'import json,sys; r=json.load(sys.stdin)["receipt"]; lang=sys.argv[1]; assert lang in r["deps"]; assert r["environment"][{"go":"GOPROXY","rust":"CARGO_NET_OFFLINE"}[lang]] in ("off","true")' "$lang"
done
echo '// updated' >>go-app/go.mod
echo '# updated' >>rust-app/Cargo.lock
for lang in go rust; do
    rc=0
    "$cli" run "$lang" --timeout 30 >"$fixture/changed-run" || rc=$?
    test "$rc" = 125
    "$cli" log "$(cat "$fixture/changed-run")" | grep -F 'Dependency inputs differ'
done
