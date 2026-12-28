"""Judge saved answers in batches, then put the batches back into one results file (ADR-0028).

    python answers/judge_batches.py split SAVED N        -> N lines, one filter regex per batch
    python answers/judge_batches.py merge OUT IN [IN...] -> one promptfoo results file

T3 of 2026-12-12: one judge step over 25 answers ran past its 105 minutes twice, and promptfoo
writes its file only at the end, so nothing was kept. Two replays of 13 and 12 finished in 78
and 63 minutes. The workflow now judges each batch in its own step, keeps each batch's file,
and merges whatever finished.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

CASE_ID = re.compile(r"^d\d-\d{3}$")


def case_ids(saved: dict[str, Any]) -> list[str]:
    """The case ids in a saved results file, in file order."""
    ids = [r["testCase"]["description"] for r in saved["results"]["results"]]
    bad = [i for i in ids if not CASE_ID.match(i)]
    if bad:
        raise ValueError(f"not case ids: {bad}")
    return ids


def split(ids: list[str], n: int) -> list[str]:
    """n filter patterns of near-equal size, in order; fewer when there are fewer ids."""
    n = max(1, min(n, len(ids)))
    size, extra = divmod(len(ids), n)
    patterns, start = [], 0
    for i in range(n):
        end = start + size + (1 if i < extra else 0)
        patterns.append("^(" + "|".join(ids[start:end]) + ")$")
        start = end
    return patterns


def merge(parts: list[dict[str, Any]]) -> dict[str, Any]:
    """One results file from batch files: results joined, stats summed, the rest from the first."""
    if not parts:
        raise ValueError("no batch to merge")
    out = json.loads(json.dumps(parts[0]))
    results = [r for p in parts for r in p["results"]["results"]]
    out["results"]["results"] = results
    stats = out["results"]["stats"]
    stats["successes"] = sum(1 for r in results if r.get("success"))
    stats["failures"] = sum(1 for r in results if not r.get("success") and not r.get("error"))
    stats["errors"] = sum(1 for r in results if not r.get("success") and r.get("error"))
    for key in ("durationMs", "evaluationDurationMs"):
        if key in stats:
            stats[key] = sum(p["results"]["stats"].get(key, 0) for p in parts)
    assertions = [p["results"]["stats"].get("tokenUsage", {}).get("assertions", {}) for p in parts]
    usage = stats.setdefault("tokenUsage", {}).setdefault("assertions", {})
    for key in ("total", "prompt", "completion", "cached", "numRequests"):
        usage[key] = sum(a.get(key, 0) for a in assertions)
    out.setdefault("metadata", {})["batches"] = [p.get("evalId") for p in parts]
    return out


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[0] == "split":
        saved = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
        print("\n".join(split(case_ids(saved), int(argv[2]))))
        return 0
    if len(argv) >= 3 and argv[0] == "merge":
        parts = [json.loads(Path(p).read_text(encoding="utf-8")) for p in argv[2:]
                 if Path(p).is_file() and Path(p).stat().st_size]
        if not parts:
            print("no judged batch to merge", file=sys.stderr)
            return 1
        Path(argv[1]).write_text(json.dumps(merge(parts), ensure_ascii=False), encoding="utf-8")
        print(f"merged {len(parts)} of {len(argv) - 2} batches, "
              f"{sum(len(p['results']['results']) for p in parts)} cases")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
