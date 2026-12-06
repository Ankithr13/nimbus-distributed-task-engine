"""Render the published local measurements from their saved JSON."""
import argparse
import json
from pathlib import Path
from statistics import mean

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


INK = "#172c3a"
COLORS = ("#167f78", "#4a67ae", "#b2513c")
plt.rcParams.update({"text.color": INK, "axes.labelcolor": INK, "axes.titleweight": "bold",
                     "axes.spines.top": False, "axes.spines.right": False,
                     "axes.grid": True, "axes.grid.axis": "y", "grid.alpha": .2,
                     "figure.facecolor": "white", "font.size": 11})


def save(figure, directory, name):
    figure.savefig(directory / f"{name}.png", dpi=158, bbox_inches="tight")
    plt.close(figure)


def progressive(data, directory, profile, filename):
    data = sorted(data, key=lambda pair: pair[1]["configured_jobs"])
    positions = list(range(len(data)))
    labels = [f"{s['configured_jobs']:,} / {s['configured_clients']} clients"
              + ("\nGate failed" if not s["accepted_progression"] else "") for _, s in data]
    figure, (volume, latency) = plt.subplots(1, 2, figsize=(13, 4.7), layout="constrained")
    figure.suptitle(f"Nimbus load progression · {profile}", fontsize=17, fontweight="bold")
    for key, name, color in (("accepted_jobs_per_second", "Accepted jobs", COLORS[1]),
                             ("succeeded_jobs_per_second", "Succeeded jobs", COLORS[0])):
        volume.plot(positions, [s[key] for _, s in data], "o-", color=color, label=name)
    volume.set(title="Acceptance and successful completion", ylabel="Jobs per second")
    volume.set_ylim(bottom=0)
    volume.legend(frameon=False, loc="best")
    for percentile, color in zip(("p50", "p95", "p99"), COLORS, strict=True):
        latency.plot(positions, [s["end_to_end_ms"][percentile] / 1000 if s["end_to_end_ms"][percentile] else None
                                 for _, s in data], "o-", color=color, label=f"End to end {percentile}")
    latency.plot(positions, [s["routes"]["submit"]["latency_ms"]["p99"] / 1000
                             if s["routes"]["submit"]["latency_ms"]["p99"] else None for _, s in data],
                 "s--", color="#667680", label="Submit p99")
    latency.set(title="Observed latency percentiles", ylabel="Seconds (log scale)", yscale="log")
    latency.legend(frameon=False, loc="center left")
    for axis in (volume, latency):
        axis.set_xticks(positions, labels, rotation=14, ha="right")
        axis.set_xlabel("Jobs / peak concurrent clients")
    save(figure, directory, filename)


def scaling(data, directory):
    workers = sorted({s["workers"] for _, s in data})
    groups = {w: [s for _, s in data if s["workers"] == w and s["accepted_progression"]] for w in workers}
    tested = [w for w in workers if groups[w]]
    if not tested:
        return
    baseline = mean(s["succeeded_jobs_per_second"] for s in groups[tested[0]])
    figure, (throughput, latency) = plt.subplots(1, 2, figsize=(11.5, 4.5), layout="constrained")
    figure.suptitle("Worker scaling · 500 jobs and 25 clients per trial", fontsize=16, fontweight="bold")
    for axis, metric, unit in ((throughput, lambda s: s["succeeded_jobs_per_second"], "Completed jobs/s"),
                               (latency, lambda s: s["end_to_end_ms"]["p95"] / 1000, "End-to-end p95 (s)")):
        means = [mean(metric(s) for s in groups[w]) for w in tested]
        axis.plot(tested, means, color=COLORS[0], marker="o", label="Trial mean")
        for w in tested:
            axis.scatter([w] * len(groups[w]), [metric(s) for s in groups[w]],
                         color=COLORS[1], alpha=.75, marker="x", zorder=3,
                         label="Individual trials" if w == tested[0] else None)
        axis.set(xlabel="Local worker processes", ylabel=unit, xticks=workers, ylim=(0, None))
        axis.margins(x=.12)
        axis.legend(frameon=False, loc="lower left")
    if tested[0] == 1:
        for w in tested:
            average = mean(s["succeeded_jobs_per_second"] for s in groups[w])
            throughput.annotate(f"{100 * average / (baseline * w):.0f}% eff.", (w, average),
                                xytext=(0, -17), textcoords="offset points", ha="center", fontsize=9)
    save(figure, directory, "worker-scaling")


def recovery(records, directory):
    names = {"dispatcher_exit": "Dispatcher exit", "worker_exit_and_stale": "Worker exit + stale writes",
             "duplicate": "Duplicate cycle", "transient": "Transient failure",
             "persisted_result": "S3 persisted, then exit", "exhaustion": "Exhaustion to DLQ"}
    figure, axis = plt.subplots(figsize=(9.2, 4.6), layout="constrained")
    figure.suptitle("Fault injection · elapsed time observed locally", fontsize=16, fontweight="bold")
    for index, (key, _) in enumerate(names.items()):
        samples = [r.get("recovery_ms", r.get("dlq_ms")) / 1000 for r in records if r["scenario"] == key]
        if samples:
            axis.barh(index, mean(samples), color=COLORS[0], alpha=.7)
            axis.scatter(samples, [index] * len(samples), marker="|", s=150, color=INK, zorder=4)
    axis.set(yticks=list(range(len(names))), yticklabels=list(names.values()), xlabel="Seconds")
    axis.invert_yaxis()
    save(figure, directory, "fault-recovery")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    data = [(file.parent.name, json.loads(file.read_text()),
             bool(json.loads(file.with_name("metadata.json").read_text()).get("dynamodb_local_image")))
            for file in args.evidence.rglob("summary.json")]
    for hybrid, label, filename in ((False, "stock Moto", "load-progression-moto"),
                                    (True, "DynamoDB Local + Moto", "load-progression-dynamodb-local")):
        if progress := [(name, s) for name, s, mixed in data
                        if name.startswith("progress-") and mixed == hybrid
                        and not s.get("timing_disrupted")
                        and s["completion_window_seconds"] <= s["client_wall_seconds"] + 3]:
            progressive(progress, args.out, label, filename)
    if trials := [(name, s) for name, s, _ in data if name.startswith("scale-")]:
        scaling(trials, args.out)
    for path in args.evidence.rglob("results.json"):
        records = json.loads(path.read_text())
        if isinstance(records, list) and records and "scenario" in records[0]:
            recovery(records, args.out)


if __name__ == "__main__":
    main()
