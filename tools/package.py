#!/usr/bin/env python3
"""Build a source archive named after the version reported by the installed CLI code."""
import argparse
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path.cwd())
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    version = subprocess.check_output([sys.executable, str(root / "runrelay"), "--version"],
                                      text=True).strip()
    if not re.fullmatch(r"v0\.1\.[0-9]{3}", version):
        parser.error(f"Expected release version v0.1.xxx, got {version!r}")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    archive = args.output_dir / f"runrelay-{version}.zip"
    sources = [root / name for name in ("runrelay", "install.sh", "README.md", "README.zh-CN.md",
                                        "runrelay.json.example", ".agents/skills/runrelay/SKILL.md", "tools/package.py")]
    for pattern in ("examples/*/README.md", "examples/*/runrelay.json", "examples/*/*.sh",
                    "examples/*/*.sql", "examples/*/*.py", "tests/*.py", "tests/*.sh",
                    ".github/workflows/*.yml", "LICENSE*"):
        sources.extend(sorted(root.glob(pattern)))
    with tempfile.TemporaryDirectory(dir=args.output_dir) as stage:
        temp = Path(stage) / archive.name
        with ZipFile(temp, "w", compression=ZIP_DEFLATED) as contents:
            for source in sources:
                contents.write(source, Path("runrelay") / source.relative_to(root))
        temp.replace(archive)
    print(archive)


if __name__ == "__main__":
    main()
