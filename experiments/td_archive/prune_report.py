"""Paired planner ablation and leave-one-map-out replay on frozen repaired workflows."""
import csv
import json

from evolve_evidence import ARMS, HERE, SRC, TASKS, prepare
from repair_loop import ROOT

PAIR = ROOT.parent / "td_prune_pair"
MODES = ("default", "pruned")
ACTIVE = ("battle_ancient_era", "development_transport", "diplomacy_trade_tech")


def save(name, rows):
    with (HERE / name).open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def choose(others):
    # max keeps default on an exact tie, including an empty training fold.
    return max(MODES, key=lambda m: (sum(p[m]["success"] for p in others),
                                     -sum(p[m]["cost_usd"] for p in others)))


def audit(folder, task, iid, mode):
    ep = folder / "episodes" / f"{task}-normal-{iid}"
    d = ep / "attempt1"
    r = read(d / "result.json")
    assert r["ended_at"] and r["game_seed"] == 20261101 + iid and r["env_steps"] <= 150, ep
    if r["stop_reason"] == "infrastructure_error":
        assert (folder, task, iid, r["error_type"]) == (
            PAIR / "evidence1/default", "diplomacy_trade_tech", 91, "IndexError")
        assert not r["success"]
    else:
        assert r["stop_reason"] in ("native_success", "native_failure", "step_limit"), ep
    metrics = read(d / "initial_summary.json")["task_metrics"]
    assert initial.setdefault((task, iid), metrics) == metrics, ep
    events = read(ep / "planner.json")
    if mode == "shared":
        assert not events
        return r
    calls = list(map(json.loads, (d / "api_calls.jsonl").read_text(encoding="utf8").splitlines()))
    assert len(calls) == r["api_calls_total"]
    assert all(c["actual_model"] == "deepseek-flash" and c["usage"] and not c.get("error_type") for c in calls)
    plans = [c for c in calls if c["node_name"] == "turn_planner"]
    assert [c["decision_id"] for c in plans] == ([] if mode == "pruned" else [e["decision"] for e in events])
    decisions = {c["decision_id"] for c in calls if c["node_name"].startswith("td_r6_")}
    assert all(e["decision"] in decisions for e in events)
    sent = sum(e["sent"] for e in events)
    assert sent <= sum(e["parsed"] for e in events) <= len(plans)
    return r, dict(stop=r["stop_reason"], wins=int(r["success"]), steps=r["env_steps"],
                   calls=len(calls), triggers=len(events), plans=len(plans), sent=sent,
                   plan_usd=sum(c["cost_usd"] for c in plans), usd=r["cost_usd"],
                   cutoff=sum(c["finish_reason"] == "length" for c in calls))


if __name__ == "__main__":
    prepare()
    from civflow.runner import summarize_results

    ns = {"__name__": "archived_search"}
    exec(compile(SRC, "aflow_mcts.py", "exec"), ns)
    initial, rows, summaries = {}, [], []
    for arm in ARMS:
        shared = [audit(ROOT / arm, task, i, "shared") for task in TASKS if task not in ACTIVE for i in TASKS[task]]
        groups = {m: [] for m in (*MODES, "replay")}
        for task in ACTIVE:
            pairs = {}
            for iid in TASKS[task]:
                row = dict(arm=arm, task=task, iid=iid)
                pairs[iid] = {}
                for m in MODES:
                    result, stats = audit(PAIR / arm / m, task, iid, m)
                    pairs[iid][m] = result
                    groups[m].append(result)
                    row.update({f"{m}_{k}": v for k, v in stats.items()})
                rows.append(row)
            for row in rows[-len(pairs):]:
                iid = row["iid"]
                mode = choose([p for i, p in pairs.items() if i != iid])
                row["replay"] = mode
                groups["replay"].append(pairs[iid][mode])
        for mode, active in groups.items():
            s = summarize_results(active + shared)
            summaries.append(dict(arm=arm, mode=mode, wins9=sum(r["success"] for r in active),
                calls9=sum(r["api_calls_total"] for r in active), usd9=round(sum(r["cost_usd"] for r in active), 7),
                wins15=sum(r["success"] for r in active + shared),
                macro15=s["overall"]["macro_e2e_success_rate"], utility15=ns["compute_utility"](s)))
    save("prune_pairs.csv", rows)
    save("prune_summary.csv", summaries)
    repeats = []
    for row in rows:
        arm, task, iid = row["arm"], row["task"], row["iid"]
        if not ((task == "development_transport" and iid in (386, 859)) or
                (arm == "evidence1" and task == "diplomacy_trade_tech" and iid == 91)):
            continue
        repeat = dict(arm=arm, task=task, iid=iid, replay=row["replay"])
        for m in MODES:
            _, stats = audit(ROOT.parent / "td_prune_repeat" / arm / m, task, iid, m)
            repeat[m + "_original_wins"] = row[m + "_wins"]
            repeat.update({f"{m}_{k}": v for k, v in stats.items()})
        repeats.append(repeat)
    save("prune_repeats.csv", repeats)
