"""Check the published tables without game logs, API credentials or third-party packages."""
import csv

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
