"""Deterministic CSVs and an independent decimal result oracle."""
import argparse
import csv
import io
import random
from decimal import Decimal
from pathlib import Path


def text(value):
    return "0" if not value else format(value.normalize(), "f")


def make_case(index, rows, seed, padding=0):
    rng = random.Random(f"{seed}:{index}")
    values = [rng.randrange(-9999, 10000) for _ in range(rows)]
    raw = io.StringIO(newline="")
    writer = csv.writer(raw, lineterminator="\n")
    writer.writerow(("item", "amount", "notes"))
    for row, cents in enumerate(values):
        writer.writerow((f"row-{row:05}", f"{Decimal(cents) / 100:.2f}", "x" * padding))
    csv_text = raw.getvalue()
    if len(csv_text.encode("ascii")) > 64 * 1024:
        raise ValueError("Synthetic CSV exceeds the API's 64 KiB limit.")
    expected = {"rowCount": rows, "column": "amount", "count": rows,
                "sum": text(Decimal(sum(values)) / 100),
                "mean": text((Decimal(sum(values)) / (rows * 100)).quantize(Decimal("0.000000000001"))),
                "minimum": text(Decimal(min(values)) / 100),
                "maximum": text(Decimal(max(values)) / 100)}
    return {"operation": "csv_aggregate_v1", "column": "amount", "csv": csv_text}, expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--index", type=int, default=0)
    parser.add_argument("--rows", type=int, default=32)
    parser.add_argument("--seed", type=int, default=271828)
    parser.add_argument("--padding", type=int, default=0)
    args = parser.parse_args()
    if not 1 <= args.rows <= 10_000 or not 0 <= args.padding <= 64 * 1024:
        parser.error("Use 1–10000 rows and nonnegative padding bounded by the file limit.")
    payload, _ = make_case(args.index, args.rows, args.seed, args.padding)
    args.output.write_bytes(payload["csv"].encode("ascii"))


if __name__ == "__main__":
    main()
