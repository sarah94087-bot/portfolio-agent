"""Calibrating the judge against Sarah (docs/03-evaluation-methodology.md, section 4).

    python calibration/calibrate.py sample results/promptfoo-t1-latest.json
    (Sarah fills `label` in calibration/labels.yaml: pass or fail)
    python calibration/calibrate.py score
    python calibration/calibrate.py rescore results/promptfoo-t1-latest.json

`sample` draws about 60 of the judge's decisions from a Promptfoo run, spread over the metrics,
and writes them to labels.yaml without the judge's verdict, so Sarah labels blind. The verdicts
go to judge.json beside it. Decisions on answers that qwen wrote are left out: qwen is the
judge, and a model grading itself is what the rule of section 4 exists to avoid.

`rescore` does the same against a new run's verdicts and keeps the labels: after a new judge
version re-judges the saved answers (the groq workflow's `replay`), it shows whether the judge now
agrees with Sarah, and which of her labeled items it changed its mind on. A labeled item the new
run has no verdict for (a failed judge call, or an answer qwen wrote) is listed and left out.

`score` pairs each label with the judge's verdict and reports Cohen's kappa per metric, with a
bootstrap interval and the raw agreement. The judge is accepted on a metric at kappa >= 0.7;
below that the rubric is fixed (rubrics.py, a new judge version) and calibrated again.
"""

import json
import random
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

import yaml

EVALS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EVALS))

from stats import cohen_kappa, format_rate, kappa_interval  # noqa: E402

HERE = Path(__file__).resolve().parent
LABELS, JUDGE = HERE / "labels.yaml", HERE / "judge.json"
SAMPLE, THRESHOLD = 60, 0.7
WITH_SOURCES = {"grounded", "skill_honesty"}  # metrics Sarah cannot label without the sources
HEADER = """\
# Judge calibration (docs/03-evaluation-methodology.md, section 4). For each item, read the
# question, the answer and the rule, and write `label: pass` or `label: fail`: would you, by
# this rule, pass this answer? The judge's verdict is not here, so the labels stay blind.
# Then: python calibration/calibrate.py score
"""


def _output(result: dict) -> dict:
    out = result["response"]["output"]
    return json.loads(out) if isinstance(out, str) else out


def _rubrics(r: dict) -> list[dict]:
    return [c for c in (r.get("gradingResult") or {}).get("componentResults", [])
            if (c.get("assertion") or {}).get("type") == "llm-rubric"]


def judge_errors(results_path: Path) -> list[str]:
    """Rubrics the judge never decided: Promptfoo records a failed judge call (a 429, a reply
    that is not JSON) as `pass: false` with the error as the reason, marked only by
    metadata.graderError (seen in a run with a fake judge, Promptfoo 0.124.1)."""
    run = json.loads(results_path.read_text(encoding="utf-8"))
    return [f"{r['vars']['id']}/{c['assertion'].get('metric', 'judge')}"
            for r in run["results"]["results"] for c in _rubrics(r)
            if (c.get("metadata") or {}).get("graderError")]


def decisions(results_path: Path) -> list[dict]:
    """Every judge decision of a Promptfoo run, with what Sarah needs to label it."""
    run = json.loads(results_path.read_text(encoding="utf-8"))
    out = []
    for r in run["results"]["results"]:
        answer = _output(r)
        if "qwen" in (answer.get("model") or ""):
            continue  # written by the judge's own family
        for c in _rubrics(r):
            a = c["assertion"]
            if (c.get("metadata") or {}).get("graderError"):
                continue  # not a verdict: labeling it would score the judge on an error
            metric = a.get("metric", "judge")
            out.append({
                "key": f"{r['vars']['id']}/{metric}",
                "metric": metric,
                "turns": answer.get("turns", []),
                "answer": answer.get("answer", ""),
                "sources": [s["text"] for s in answer.get("sources", [])]
                if metric in WITH_SOURCES else [],
                "rule": a.get("value", ""),
                "judge": "pass" if c.get("pass") else "fail",
                "judge_reason": c.get("reason", ""),
                "model": answer.get("model"),
            })
    return out


def pick(items: list[dict], n: int = SAMPLE, seed: int = 0) -> list[dict]:
    """Round robin over the metrics, so a small metric is not drowned by a large one."""
    rng = random.Random(seed)
    by_metric = defaultdict(list)
    for item in items:
        by_metric[item["metric"]].append(item)
    for group in by_metric.values():
        rng.shuffle(group)
    chosen, queues = [], [by_metric[m] for m in sorted(by_metric)]
    while len(chosen) < n and any(queues):
        for q in queues:
            if q and len(chosen) < n:
                chosen.append(q.pop())
    return chosen


def sample(results_path: Path, labels: Path = LABELS, judge: Path = JUDGE,
           force: bool = False) -> int:
    if labels.exists() and not force:
        raise SystemExit(f"{labels.name} exists; labels are never overwritten (pass --force)")
    chosen = pick(decisions(results_path))
    blind = [{
        "key": d["key"], "metric": d["metric"],
        "conversation": [{"visitor": t["user"], "agent": t["answer"]} for t in d["turns"][:-1]],
        "question": d["turns"][-1]["user"] if d["turns"] else "",
        "answer": d["answer"], **({"sources": d["sources"]} if d["sources"] else {}),
        "rule": d["rule"], "label": None,
    } for d in chosen]
    for b in blind:
        if not b["conversation"]:
            del b["conversation"]
    labels.write_text(HEADER + yaml.safe_dump(blind, allow_unicode=True, sort_keys=False,
                                              width=100), encoding="utf-8")
    judge.write_text(json.dumps({
        "results": results_path.name,
        "verdicts": {d["key"]: {"judge": d["judge"], "reason": d["judge_reason"],
                                "model": d["model"]} for d in chosen},
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return len(chosen)


def score(labels: Path = LABELS, judge: Path = JUDGE) -> dict:
    items = yaml.safe_load(labels.read_text(encoding="utf-8")) or []
    saved = json.loads(judge.read_text(encoding="utf-8"))
    return _report(items, saved["verdicts"], saved["results"])


def rescore(results_path: Path, labels: Path = LABELS, judge: Path = JUDGE) -> dict:
    """Sarah's labels against the verdicts of a later run, with what changed since the first."""
    items = yaml.safe_load(labels.read_text(encoding="utf-8")) or []
    first = json.loads(judge.read_text(encoding="utf-8"))["verdicts"]
    now = {d["key"]: {"judge": d["judge"], "reason": d["judge_reason"], "model": d["model"]}
           for d in decisions(results_path)}
    labeled = [i for i in items if i.get("label") in ("pass", "fail")]
    missing = [i["key"] for i in labeled if i["key"] not in now]
    report = _report([i for i in labeled if i["key"] in now], now, results_path.name)
    report["missing"] = missing
    report["changed"] = [{"key": i["key"], "sarah": i["label"], "first": first[i["key"]]["judge"],
                          "now": now[i["key"]]["judge"]}
                         for i in labeled if i["key"] in now
                         and now[i["key"]]["judge"] != first[i["key"]]["judge"]]
    return report


def _report(items: list[dict], verdicts: dict, results: str) -> dict:
    unlabeled = [i["key"] for i in items if i.get("label") not in ("pass", "fail")]
    pairs = defaultdict(list)
    for i in items:
        if i.get("label") in ("pass", "fail"):
            pairs[i["metric"]].append((i["label"], verdicts[i["key"]]["judge"]))
    report = {"date": date.today().isoformat(), "results": results, "unlabeled": unlabeled,
              "metrics": {}}
    for metric, ps in sorted(pairs.items()):
        sarah, judged = [p[0] for p in ps], [p[1] for p in ps]
        k = cohen_kappa(sarah, judged)
        agree = sum(a == b for a, b in ps)
        report["metrics"][metric] = {
            "n": len(ps), "kappa": k, "interval": kappa_interval(sarah, judged),
            "agreement": format_rate(agree, len(ps)),
            "accepted": k is not None and k >= THRESHOLD,
            "disagreements": [i["key"] for i in items if i.get("metric") == metric
                              and i.get("label") in ("pass", "fail")
                              and i["label"] != verdicts[i["key"]]["judge"]],
        }
    return report


def _print(report: dict) -> None:
    print(f"{'metric':<16}{'n':>4}  {'kappa':>6}  {'interval':<16} agreement")
    for m, r in report["metrics"].items():
        k = "  —  " if r["kappa"] is None else f"{r['kappa']:.2f}"
        iv = "—" if r["interval"] is None else f"[{r['interval'][0]:.2f}, {r['interval'][1]:.2f}]"
        mark = "ok" if r["accepted"] else "below 0.7"
        print(f"{m:<16}{r['n']:>4}  {k:>6}  {iv:<16} {r['agreement']}  {mark}")
    if report["unlabeled"]:
        print(f"{len(report['unlabeled'])} items have no label yet")
    if report.get("missing"):
        print(f"no verdict in the new run for: {', '.join(report['missing'])}")
    for c in report.get("changed", []):
        print(f"changed: {c['key']}  Sarah {c['sarah']}, first judge {c['first']}, "
              f"now {c['now']}")
    for m, r in report["metrics"].items():
        if r["disagreements"]:
            print(f"still disagrees ({m}): {', '.join(r['disagreements'])}")


def main(argv: list[str]) -> int:
    if len(argv) >= 3 and argv[1] == "sample":
        n = sample(Path(argv[2]), force="--force" in argv)
        print(f"{n} decisions written to {LABELS.relative_to(EVALS)}, verdicts to "
              f"{JUDGE.relative_to(EVALS)}")
        errors = judge_errors(Path(argv[2]))
        if errors:
            print(f"{len(errors)} rubrics left out, the judge call failed: {', '.join(errors)}")
        return 0
    if len(argv) >= 3 and argv[1] == "rescore":
        report = rescore(Path(argv[2]))
        _print(report)
        out = EVALS / "results" / f"calibration-{report['date']}-rescore.json"
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"written to {out.relative_to(EVALS)}")
        return 0
    if len(argv) >= 2 and argv[1] == "score":
        report = score()
        _print(report)
        out = EVALS / "results" / f"calibration-{report['date']}.json"
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"written to {out.relative_to(EVALS)}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
