"""Build a content-reproducible Lambda zip for Python 3.12 / arm64."""

import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[2]
TARGET = ROOT / "infra" / "build" / "nimbus.zip"
RUNTIME_LOCK = ROOT / "backend" / "requirements-lambda.txt"


def main():
    if sys.version_info[:2] != (3, 12):
        raise SystemExit("Use Python 3.12 to build the Lambda artifact.")
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".nimbus-package-", dir=TARGET.parent) as path:
        work = Path(path)
        stage = work / "runtime"
        subprocess.run([
            sys.executable, "-m", "pip", "--isolated", "install", "--disable-pip-version-check",
            "--index-url", "https://pypi.org/simple", "--require-hashes", "--only-binary=:all:",
            "--no-deps", "--no-compile", "--platform", "manylinux2014_aarch64", "--implementation", "cp",
            "--python-version", "3.12", "--target", str(stage), "-r", str(RUNTIME_LOCK),
        ], check=True)
        shutil.copytree(ROOT / "backend" / "src" / "nimbus", stage / "nimbus",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "local.py", "emulator.py"))
        archive = work / "nimbus.zip"
        with ZipFile(archive, "w") as bundle:
            for entry in sorted(stage.rglob("*")):
                if not entry.is_file() or entry.relative_to(stage).parts[0] == "bin":
                    continue
                member = ZipInfo(entry.relative_to(stage).as_posix(), (2020, 1, 1, 0, 0, 0))
                member.create_system = 3
                member.external_attr = 0o100644 << 16
                bundle.writestr(member, entry.read_bytes(), compress_type=ZIP_DEFLATED, compresslevel=9)
        archive.replace(TARGET)
    print(f"{hashlib.sha256(TARGET.read_bytes()).hexdigest()}  {TARGET}")


if __name__ == "__main__":
    main()
