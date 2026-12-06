"""Preserve selected benchmark evidence as lossless CSV/log gzip and plain JSON."""
import argparse
import gzip
import json
import re
import shutil
from pathlib import Path


SAFE = re.compile(r"(?i)(?:aws_secret_access_key|authorization|bearer)[ \t:=]+[A-Za-z0-9+/_-]{16,}|AKIA[A-Z0-9]{16}")


def preserve(source, target):
    if not source.is_dir():
        raise ValueError(f"Missing evidence directory {source}")
    if target.exists():
        raise FileExistsError(target)
    files = [path for path in source.rglob("*") if path.is_file() and path.suffix in {".json", ".jsonl", ".csv", ".log"}]
    for path in files:
        if SAFE.search(path.read_text(errors="replace")):
            raise ValueError(f"Credential-like data detected in {path.name}. Review before publishing.")
    for path in files:
        dest = target / path.relative_to(source)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if path.name == "dynamodb-docker-stats.jsonl":
            # Docker emits terminal redraw commands even when stdout is a file.
            ansi = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
            with gzip.open(dest.with_suffix(".jsonl.gz"), "wt", encoding="utf-8") as compressed:
                for raw in path.read_text().splitlines():
                    line = ansi.sub("", raw).strip()
                    if line:
                        json.loads(line)
                        compressed.write(line + "\n")
        elif path.suffix in {".log", ".jsonl", ".csv"}:
            with path.open("rb") as data, dest.with_suffix(path.suffix + ".gz").open("wb") as stream:
                with gzip.GzipFile(filename="", mode="wb", fileobj=stream, mtime=0) as compressed:
                    shutil.copyfileobj(data, compressed)
        else:
            shutil.copyfile(path, dest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("sources", nargs="+", type=Path)
    args = parser.parse_args()
    for source in args.sources:
        preserve(source, args.out / source.name)


if __name__ == "__main__":
    main()
