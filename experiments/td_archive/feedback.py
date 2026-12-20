"""Replay archived parent feedback. Bound missing outcomes at fixed recorded costs."""
import csv
import json
import subprocess

from reliability import HERE, REV, bounds

tree = json.loads(subprocess.check_output(["git", "show", f"{REV}:papers/data/mcts_tree.json"], cwd=HERE))
nodes = {n["node_id"]: n for n in tree["nodes"]}
rows = []
for pid, parent in nodes.items():
    for label, entries in parent["experience"].items():
        for entry in entries:
            cid = entry["child_node_id"]
            child = nodes[cid]
            assert child["parent_id"] == pid
            delta = round(child["utility"] - parent["utility"], 4)
            assert delta == entry["delta_utility"]
            assert label == ("success" if delta >= 0 else "failure")
            pl, ph = bounds(parent)
            cl, ch = bounds(child)
            lo, hi = round(cl - ph, 4), round(ch - pl, 4)
            assert lo <= delta <= hi
            verdict = "success" if lo >= 0 else "failure" if hi < 0 else "uncertain"
            print(pid, cid, label, delta, lo, hi, verdict)
            for task, p in parent["summary"]["by_task"].items():
                c = child["summary"]["by_task"][task]
                assert p["n"] == c["n"]
                wins = c["native_success"] - p["native_success"]
                low = wins - p["infrastructure_error"]
                high = wins + c["infrastructure_error"]
                change = ("gain" if low > 0 else "loss" if high < 0 else
                          "same" if low == high == 0 else "uncertain")
                rows.append(dict(parent=pid, child=cid, archived_label=label, delta=delta,
                                 delta_low=lo, delta_high=hi, bounded_label=verdict,
                                 task=task, n=p["n"], parent_wins=p["native_success"],
                                 child_wins=c["native_success"], wins_low=low,
                                 wins_high=high, task_change=change))
assert len(rows) == 20
with (HERE / "feedback.csv").open("w", newline="", encoding="utf8") as f:
    writer = csv.DictWriter(f, fieldnames=rows[0])
    writer.writeheader()
    writer.writerows(rows)
