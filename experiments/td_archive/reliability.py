"""Audit final best-node selection at fixed archived costs. No model or game calls."""
import csv
import json
from copy import deepcopy
from itertools import product
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent
REV = "0621512dce076b34ca5b01e7e7386b9f3ea3f79a"


def bounds(node):
    tasks = node["summary"]["by_task"].values()
    def utility(fill):
        rate = sum((t["native_success"] + fill * t["infrastructure_error"]) / t["n"]
                   for t in tasks) / len(tasks)
        return round(100 * round(rate, 4) - 4 * node["avg_cost_usd"], 4)
    return utility(0), utility(1)


def select(nodes):
    """Return a guaranteed winner or the unresolved contenders to check first."""
    scores = {i: bounds(n) for i, n in nodes.items()}
    # max() in the archived search keeps the first inserted node on ties.
    leader = max(scores, key=lambda i: scores[i][0])
    possible = []
    for i, (lo, hi) in scores.items():
        if hi > lo and max(scores, key=lambda j: hi if j == i else scores[j][0]) == i:
            possible.append(i)
    if not any(i != leader for i in possible):
        return leader, []
    return None, sorted(possible, key=lambda i: scores[i][1], reverse=True)


def mask_check(nodes):
    # Only 4 and 5 have complete results under the same 150-step search protocol.
    clean = {i: nodes[i] for i in (4, 5)}
    assert all(bounds(n)[0] == bounds(n)[1] for n in clean.values())
    truth = max(clean, key=lambda i: clean[i]["utility"])
    choices = []
    for n in clean.values():
        slots = [None]
        for task, t in n["summary"]["by_task"].items():
            slots.extend((task, int(k < t["native_success"])) for k in range(t["n"]))
        choices.append(slots)
    counts = {1: [0, 0, 0, 0], 2: [0, 0, 0, 0]}
    for pair in product(*choices):
        hidden = {i: slot for i, slot in zip(clean, pair) if slot is not None}
        if not hidden:
            continue
        trial = deepcopy(clean)
        for i, (task, win) in hidden.items():
            t = trial[i]["summary"]["by_task"][task]
            t["native_success"] -= win
            t["infrastructure_error"] += 1
        row = counts[len(hidden)]
        row[0] += 1
        row[1] += max(trial, key=lambda i: bounds(trial[i])[0]) != truth
        row[2] += len(hidden)
        winner, queue = select(trial)
        while queue:
            i = queue[0]
            assert i in hidden
            trial[i] = clean[i]  # uncover exactly one archived label
            row[3] += 1
            winner, queue = select(trial)
        assert winner == truth
    return counts


if __name__ == "__main__":
    tree = json.loads(subprocess.check_output(
        ["git", "show", f"{REV}:papers/data/mcts_tree.json"], cwd=HERE))
    nodes = {n["node_id"]: n for n in tree["nodes"]}
    assert all(bounds(n)[0] == n["utility"] for n in nodes.values())
    winner, queue = select(nodes)
    print("Confirmed winner:", winner, "priority nodes:", queue)
    with (HERE / "recheck.csv").open("w", newline="", encoding="utf8") as f:
        writer = csv.writer(f)
        writer.writerow(["node", "lower", "upper", "unknown", "priority"])
        for i, n in nodes.items():
            unknown = [x["episode_id"] for t in n["summary"]["by_task"].values()
                       for x in t["failure_snippets"] if x["stop_reason"] == "infrastructure_error"]
            writer.writerow([i, *bounds(n), " ".join(unknown), i in queue])
    with (HERE / "mask_check.csv").open("w", newline="", encoding="utf8") as f:
        writer = csv.writer(f)
        writer.writerow(["hidden", "scenarios", "zero_fill_wrong", "all_reveals", "selective_reveals"])
        for hidden, counts in mask_check(nodes).items():
            print(hidden, counts)
            writer.writerow([hidden, *counts])
