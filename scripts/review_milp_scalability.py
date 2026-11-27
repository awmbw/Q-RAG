"""Pair the original corpus sizes on common IDs using frozen public records."""

import argparse
import gzip
import json
from pathlib import Path

import numpy as np

from qrag.experiments.artifacts import file_hash, write_json


def review():
    base = Path("docs/research_report/evidence")
    results = {}
    hashes = {}
    for dataset in ("hotpotqa", "musique"):
        pools = {}
        for size in (25, 50, 100):
            path = base / f"final_{dataset}_corpus{size}.jsonl.gz"
            hashes[str(path)] = file_hash(path)
            with gzip.open(path, "rt") as source:
                pools[size] = {
                    r["question_id"]: r
                    for r in map(json.loads, source)
                    if r["method"] == "milp_full"
                }
        common = sorted(set.intersection(*(set(pool) for pool in pools.values())))
        if not common:
            raise ValueError("No questions shared across corpus sizes")
        sizes = {}
        for size, pool in pools.items():
            rows = [pool[q] for q in common]
            observed = [r for r in rows if r["selection_seconds"] is not None]
            feasible = [r for r in rows if r["feasible"]]
            times = [1000 * r["selection_seconds"] for r in observed]
            gaps = [
                r["selection"]["relative_gap"]
                for r in feasible
                if r["selection"]["relative_gap"] is not None
            ]
            sizes[str(size)] = {
                "questions": len(rows),
                "feasible": len(feasible),
                "certified": sum(r["selection"]["optimal"] for r in feasible),
                "median_selection_ms": float(np.median(times)),
                "p95_selection_ms": float(np.percentile(times, 95)),
                "median_reported_gap": float(np.median(gaps)),
                "gap_count": len(gaps),
            }
        results[dataset] = {"common_question_ids": common, "sizes": sizes}
    return {
        "scope": "Paired reanalysis of existing full MILP records, one-second solver cap, five passages. No new inference or solve. Selection time includes construction overhead.",
        "sources_sha256": hashes,
        "datasets": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    result = review()
    if args.verify:
        if result != json.loads(args.path.read_text()):
            raise ValueError("MILP review did not reproduce")
    else:
        write_json(args.path, result)
    print(
        json.dumps(
            {dataset: r["sizes"] for dataset, r in result["datasets"].items()}, indent=2
        )
    )


if __name__ == "__main__":
    main()
