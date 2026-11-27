#!/bin/sh
# Keep the installation inside a function so a truncated pipe cannot start it.
install_runrelay() {
    if ! command -v python3 >/dev/null 2>&1; then
        echo "RunRelay needs Python 3.8 or newer. Install python3 and retry." >&2
        return 1
    fi

    python3 - <<'PY'
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def install():
    if sys.version_info < (3, 8):
        sys.exit("RunRelay needs Python 3.8 or newer.")
    ref = os.environ.get("RUNRELAY_REF") or "main"
    endpoint = "https://api.github.com/repos/jiweibo/RunRelay/contents/runrelay?" + urlencode({"ref": ref})
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "RunRelay-installer"}
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        with urlopen(Request(endpoint, headers=headers), timeout=30) as response:
            blob = json.load(response)
    except HTTPError as exc:
        sys.exit(f"GitHub returned HTTP {exc.code}. Check the ref ({ref}) and repository read access. "
                 "For private repositories, export GH_TOKEN and retry.")

    if blob.get("encoding") != "base64" or blob.get("path") != "runrelay":
        sys.exit("GitHub returned an unexpected file response.")
    data = base64.b64decode("".join(blob["content"].split()), validate=True)
    digest = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
    if len(data) != blob["size"] or digest != blob["sha"]:
        sys.exit("The download did not match the GitHub file. Please retry.")

    directory = Path(os.environ.get("RUNRELAY_INSTALL_DIR") or Path.home() / ".local/bin").expanduser().absolute()
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / "runrelay"
    with tempfile.TemporaryDirectory(prefix=".runrelay-install-", dir=directory) as tmp:
        candidate = Path(tmp) / "runrelay"
        candidate.write_bytes(data)
        candidate.chmod(0o755)
        version = subprocess.check_output([sys.executable, str(candidate), "--version"], text=True).strip()
        if not re.fullmatch(r"v0\.1\.[0-9]{3}", version):
            sys.exit("Downloaded CLI returned an unexpected version.")
        os.replace(candidate, destination)
    print(f"Installed RunRelay {version} to {destination}")
    if str(directory) not in os.environ.get("PATH", "").split(os.pathsep):
        print(f'For this shell, run: export PATH={shlex.quote(str(directory))}:"$PATH"')


try:
    install()
except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
    sys.exit(f"RunRelay installation failed: {exc}")
PY
}

install_runrelay
