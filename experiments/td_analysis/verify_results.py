"""Check the published tables without game logs, API credentials or third-party packages."""
import csv
import json

from holdout_report import verify_policy
from prune_report import ACTIVE, ARMS, HERE, MODES, TASKS, choose


def load(name):
    with (HERE / name).open(encoding="utf8", newline="") as f:
        return list(csv.DictReader(f))


def key(row):
    return row["arm"], row["task"], int(row["iid"])


pairs = load("prune_pairs.csv")
expected = {(a, t, i) for a in ARMS for t in ACTIVE for i in TASKS[t]}
assert len(pairs) == len(expected) and set(map(key, pairs)) == expected
for row in pairs:
    arm, task, iid = key(row)
    others = [{m: dict(success=int(r[m + "_wins"]), cost_usd=float(r[m + "_usd"]))
               for m in MODES} for r in pairs if key(r)[:2] == (arm, task) and key(r)[2] != iid]
    assert row["replay"] == choose(others), key(row)
    assert row["pruned_plans"] == row["pruned_sent"] == "0"

summary = load("prune_summary.csv")
for mode in (*MODES, "replay"):
    total = 0
    for arm in ARMS:
        group = [r for r in pairs if r["arm"] == arm]
        wins = sum(int(r[(r["replay"] if mode == "replay" else mode) + "_wins"]) for r in group)
        [saved] = [r for r in summary if r["mode"] == mode and r["arm"] == arm]
        assert wins == int(saved["wins9"])
        total += wins
    print(mode, total, "/", len(pairs))

repeats = load("prune_repeats.csv")
assert len(repeats) == 9
for row in repeats:
    [original] = [r for r in pairs if key(r) == key(row)]
    assert row["replay"] == original["replay"]
    for m in MODES:
        assert row[m + "_original_wins"] == original[m + "_wins"]
print("Repeat pairs checked:", len(repeats))

planner = load("planner_episodes.csv")
assert len(planner) == 45
for mode, wins in (("off", 10), ("default", 9), ("sent", 13)):
    group = [r for r in planner if r["mode"] == mode]
    assert len(group) == 15 and sum(int(r["wins"]) for r in group) == wins

before = load("evidence_episodes.csv")
after = load("repair_episodes.csv")
maps = {(a, t, i) for a in ARMS for t in TASKS for i in TASKS[t]}
for stage, data, win in (("evidence", before, "success"), ("repair", after, "after")):
    assert len(data) == len(maps) and set(map(key, data)) == maps
    for saved in load(stage + "_summary.csv"):
        group = [r for r in data if r["arm"] == saved["arm"]]
        for field in (win, "calls", "plans", "parsed", "sent"):
            assert sum(int(r[field]) for r in group) == int(saved[field])
assert {key(r): r["success"] for r in before} == {key(r): r["before"] for r in after}

manifest = json.loads((HERE.parents[1] / "configs/five_task_rsi_manifest.json").read_text(encoding="utf8"))
policy = {r["task"]: r for r in verify_policy()}
holdout = load("holdout_pairs.csv")
expected = {(n, a, t, i) for n in ("1", "2") for a in ARMS for t in ACTIVE
            for i in manifest[t]["test_ids"][:2]}
assert len(holdout) == len(expected) and {(r["run"], *key(r)) for r in holdout} == expected
for row in holdout:
    rule = policy[row["task"]]
    assert row["iid"] in (rule["map1"], rule["map2"])
    assert row["selected"] == rule[row["arm"]]
    assert row["pruned_plans"] == row["pruned_sent"] == "0"
totals = load("holdout_summary.csv")
assert len(totals) == 36
for saved in totals:
    group = [r for r in holdout if saved["task"] in ("all", r["task"]) and saved["run"] in ("0", r["run"])]
    assert len(group) == int(saved["n"])
    for field in ("wins", "calls", "plans", "sent", "usd", "cutoff"):
        total = sum(float(r[(r["selected"] if saved["mode"] == "selected" else saved["mode"]) + "_" + field])
                    for r in group)
        assert round(total, 7) == float(saved[field]), (saved, field)
    if saved["task"] == "all" and saved["run"] == "0":
        print("Holdout", saved["mode"], saved["wins"], "/", saved["n"], "USD", saved["usd"])
print("Episodes:", len(planner) + len(before) + len(after) + 2 * (len(pairs) + len(repeats) + len(holdout)))
