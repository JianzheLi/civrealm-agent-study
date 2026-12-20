"""Offline replay of the archived TD-AFlow scores, never executes workflow code."""
import ast
import csv
import json
import math
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent
REV = "0621512dce076b34ca5b01e7e7386b9f3ea3f79a"


def read(path):
    return subprocess.check_output(["git", "show", f"{REV}:papers/data/{path}"], cwd=HERE)


def save(name, rows):
    with (HERE / name).open("w", newline="", encoding="utf8") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def probabilities(scores):
    # Mirror soft_mixed_select including the seed's re-entry outside the top three.
    pool = sorted(scores, key=scores.get, reverse=True)[:3]
    if 1 not in pool:
        pool.append(1)
    weights = {i: math.exp(.35 * (scores[i] - scores[pool[0]])) for i in pool}
    return {str(i): round(.25 / len(pool) + .75 * w / sum(weights.values()), 4)
            for i, w in weights.items()}


tree = json.loads(read("mcts_tree.json"))
nodes = {n["node_id"]: n for n in tree["nodes"]}
data = json.loads(read("compiled_evaluation.json"))
arch = data["five_task_architectures"]
tasks = list(arch["node6"]["by_task"])
scores, rows, reviews, stress = {}, [], [], []
for i in range(7):
    a = arch[f"node{i}"]
    n = nodes.get(i, {})
    summary = n.get("summary", {})
    by_task = summary.get("by_task", a["by_task"])
    infra = sum(t.get("infrastructure_error", 0) for t in by_task.values())
    assert sum(t["n"] for t in by_task.values()) == 15 == a["overall_counts"]["n"] + infra
    assert round(sum(t["native_success"] / t["n"] for t in by_task.values()) / 5, 4) == a["macro_e2e_sr"]
    if 2 <= i <= 5:
        assert probabilities(scores) == n["selection_probs"]
    if i in nodes:
        assert round(100 * a["macro_e2e_sr"] - 4 * a["avg_cost_usd"], 4) == n["utility"]
        if i:
            scores[i] = n["utility"]
        for task, d in by_task.items():
            reviews.append(dict(node=i, task=task, n=d["n"], triggered=d["critic_interventions"],
                                revised=d["critic_revisions"]))
            for x in d["failure_snippets"]:
                if x["stop_reason"] != "infrastructure_error":
                    continue
                for recovered in (0, 1):
                    macro = round(sum((v["native_success"] + int(k == task) * recovered) / v["n"]
                                      for k, v in by_task.items()) / len(tasks), 4)
                    u = round(100 * macro - 4 * a["avg_cost_usd"], 4)
                    stress.append(dict(node=i, episode=x["episode_id"], hypothetical_win=recovered,
                                       macro=macro, fixed_cost_utility=u,
                                       margin_vs_node5=round(u - nodes[5]["utility"], 4)))
    calls = []
    if i:
        code = ast.parse(read(f"workflows/workflow_node{i}.py"))
        calls = [x for x in ast.walk(code) if isinstance(x, ast.Call)
                 and ast.unparse(x.func).startswith("ops.")]
    rows.append(dict(node=i, parent=n.get("parent_id"), recorded_in_tree=bool(n),
                     wins=a["overall_counts"]["native_success"], infra=infra,
                     macro=a["macro_e2e_sr"], usd=a["avg_cost_usd"],
                     operators=" ".join(x.func.attr for x in calls),
                     token_caps=" ".join(ast.unparse(k.value) for x in calls
                                         for k in x.keywords if k.arg == "max_tokens"),
                     **{k: by_task[k]["native_success"] for k in tasks}))
assert max(scores, key=scores.get) == tree["best_node_id"]
save("workflows.csv", rows)
save("critic_history.csv", reviews)
save("infra_sensitivity.csv", stress)

ranking = []
for label, ids in [("tree", range(1, 6)), ("rounds_2_5", range(2, 6)),
                   ("rounds_2_5_no_infra", [4, 5]), ("later_32k", ["base32k", 6])]:
    points = {i: arch[f"node{i}" if isinstance(i, int) else i] for i in ids}
    for weight in (0, 1, 4, 10, 20, 50, 90, 100):
        u = {i: round(100 * v["macro_e2e_sr"] - weight * v["avg_cost_usd"], 4)
             for i, v in points.items()}
        probs = probabilities(u) if label == "tree" else {}
        for rank, i in enumerate(sorted(u, key=u.get, reverse=True), 1):
            s, c = points[i]["macro_e2e_sr"], points[i]["avg_cost_usd"]
            dominated = any(v["macro_e2e_sr"] >= s and v["avg_cost_usd"] <= c
                            and (v["macro_e2e_sr"] > s or v["avg_cost_usd"] < c)
                            for v in points.values())
            ranking.append(dict(group=label, weight=weight, node=i, rank=rank, utility=u[i],
                                pareto=not dominated, next_parent_p=probs.get(str(i), "")))
save("rankings.csv", ranking)

gaps = []
for task in tasks:
    val = arch["node6"]["by_task"][task]
    test = data["ours_unseen90_full"]["by_task"][task]
    gap = test["native_success"] / test["n"] - val["native_success"] / val["n"]
    gaps.append(dict(task=task, val_wins=val["native_success"], val_n=val["n"],
                     eval_wins=test["native_success"], eval_n=test["n"],
                     macro_gap_pp=round(20 * gap, 4), val_flip_pp=round(20 / val["n"], 4)))
assert sum(r["macro_gap_pp"] for r in gaps) == -18
save("validation.csv", gaps)
print("Verified four archived selections and six utilities. Wrote five CSVs.")
