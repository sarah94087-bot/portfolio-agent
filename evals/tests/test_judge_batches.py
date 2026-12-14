"""ADR-0028: judging saved answers in batches, and merging the batch files."""

import json

import pytest

from answers import judge_batches as jb


def results(ids, ok, eval_id="e", tokens=100):
    return {
        "evalId": eval_id,
        "results": {
            "results": [{"testCase": {"description": i}, "success": s, "error": None}
                        for i, s in zip(ids, ok, strict=True)],
            "stats": {"successes": 0, "failures": 0, "errors": 0, "durationMs": 10,
                      "tokenUsage": {"assertions": {"total": tokens, "prompt": tokens,
                                                    "completion": 0, "cached": 0,
                                                    "numRequests": 2}}},
        },
        "metadata": {},
    }


IDS = [f"d1-{n:03d}" for n in (3, 6, 9, 13, 16)]


def test_split_makes_near_equal_batches_in_order():
    assert jb.split(IDS, 2) == ["^(d1-003|d1-006|d1-009)$", "^(d1-013|d1-016)$"]
    assert jb.split(IDS[:1], 2) == ["^(d1-003)$"]  # never an empty batch
    assert jb.split(IDS, 1) == ["^(" + "|".join(IDS) + ")$"]


def test_case_ids_refuses_anything_that_is_not_a_case_id():
    assert jb.case_ids(results(IDS, [True] * 5)) == IDS
    with pytest.raises(ValueError):
        jb.case_ids(results(["d1-003|.*"], [True]))


def test_merge_joins_the_results_and_adds_up_the_judge(tmp_path):
    a, b = results(IDS[:3], [True, False, True], "a"), results(IDS[3:], [True, True], "b", 50)
    merged = jb.merge([a, b])
    assert [r["testCase"]["description"] for r in merged["results"]["results"]] == IDS
    stats = merged["results"]["stats"]
    assert (stats["successes"], stats["failures"], stats["errors"]) == (4, 1, 0)
    assert stats["tokenUsage"]["assertions"]["total"] == 150 and stats["durationMs"] == 20
    assert merged["metadata"]["batches"] == ["a", "b"]
    assert a["results"]["results"][0]["testCase"]["description"] == "d1-003"  # inputs untouched


def test_main_merges_the_batches_that_finished(tmp_path, capsys):
    one = tmp_path / "1.json"
    one.write_text(json.dumps(results(IDS[:3], [True] * 3)))
    out = tmp_path / "out.json"
    assert jb.main(["merge", str(out), str(one), str(tmp_path / "2.json")]) == 0
    assert "merged 1 of 2 batches, 3 cases" in capsys.readouterr().out
    assert len(json.loads(out.read_text())["results"]["results"]) == 3
    assert jb.main(["merge", str(out), str(tmp_path / "none.json")]) == 1
