"""Execute increasing local workloads or matched worker-scaling trials."""
import argparse
import subprocess
import sys
from pathlib import Path

PROGRESSION = ((100, 5), (500, 10), (1_000, 25), (5_000, 50), (10_000, 50))
SCALING = ((1, 2, 4, 8), (8, 4, 2, 1))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("progressive", "scaling"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--dynamodb-local", action="store_true")
    parser.add_argument("--from-stage", type=int, choices=range(1, 6), default=1)
    args = parser.parse_args()
    if args.mode == "progressive":
        runs = [(f"progress-{jobs:05}", jobs, users, 4) for jobs, users in PROGRESSION[args.from_stage - 1:]]
    else:
        runs = [(f"scale-{workers}w-r{rep}", 500, 25, workers)
                for rep, order in enumerate(SCALING, 1) for workers in order]
    for name, jobs, users, workers in runs:
        print(f"\n{name} | {jobs} jobs | {users} clients | {workers} workers", flush=True)
        command = [sys.executable, str(Path(__file__).with_name("run.py")),
                   "--out", str(args.out / name), "--jobs", str(jobs), "--users", str(users), "--workers", str(workers)]
        if args.dynamodb_local:
            command.append("--dynamodb-local")
        status = subprocess.run(command).returncode
        if status:
            print(f"Stopped at {name}. Review its raw data before changing workload.", file=sys.stderr, flush=True)
            return status
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
