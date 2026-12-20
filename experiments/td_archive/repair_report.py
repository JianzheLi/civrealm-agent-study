"""Audit matched games and summarize the guided TD repair experiment offline."""
import csv
import json

from evolve_evidence import ARMS, DEST, HERE, SRC, TASKS, prepare
from repair_loop import ROOT


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def save(name, rows):
    with (HERE / name).open("w", newline="", encoding="utf8") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


prepare()
from civflow.runner import summarize_results

ns = {"__name__": "archived_search"}
exec(compile(SRC, "aflow_mcts.py", "exec"), ns)
rows, summaries = [], []
for arm in ARMS:
    folder = ROOT / arm
    checks = read(folder / "checks.json")
    accepted = checks["accepted"]
    assert (folder / "candidate.py").read_bytes() == (folder / accepted / "candidate.py").read_bytes()
    repairs = [json.loads(line) for f in folder.glob("try*/generation.jsonl")
               for line in f.read_text(encoding="cp936").splitlines()]
    results = []
    for task, ids in TASKS.items():
        for iid in ids:
            rel = f"episodes/{task}-normal-{iid}/attempt1"
            old, new = DEST / arm / rel, folder / rel
            before, after = [read(p / "result.json") for p in (old, new)]
            assert before["game_seed"] == after["game_seed"] == 20261101 + iid
            assert after["ended_at"] and after["env_steps"] <= 150
            assert (read(old / "initial_summary.json")["task_metrics"] ==
                    read(new / "initial_summary.json")["task_metrics"]), new
            log = new / "api_calls.jsonl"
            calls = list(map(json.loads, log.read_text(encoding="utf8").splitlines())) if log.exists() else []
            assert len(calls) == after["api_calls_total"]
            assert all(c["actual_model"] == "deepseek-flash" and c["usage"] for c in calls)
            events = read(new.parent / "planner.json")
            plans = [c for c in calls if c["node_name"] == "turn_planner"]
            assert [e["decision"] for e in events] == [c["decision_id"] for c in plans]
            downstream = {c["decision_id"] for c in calls if c["node_name"].startswith("td_r6_")}
            assert all(e["decision"] in downstream for e in events)
            left, right = [[json.loads(line)["chosen_action"] for line in
                            (p / "steps.jsonl").read_text(encoding="utf8").splitlines()] for p in (old, new)]
            assert len(right) == after["env_steps"]
            diff = next((i for i, (a, b) in enumerate(zip(left, right)) if a != b), None)
            first = next((int(e["decision"].split("-d")[-1]) for e in events if e["sent"]), None)
            rows.append(dict(arm=arm, task=task, iid=iid, old_stop=before["stop_reason"],
                stop=after["stop_reason"], before=int(bool(before["success"])), after=int(bool(after["success"])),
                first_diff=diff, first_sent=first,
                steps=after["env_steps"], calls=len(calls), plans=len(plans),
                **{key: sum(e[key] for e in events) for key in ("parsed", "payload", "sent")},
                usd=after["cost_usd"], cutoff=sum(c["finish_reason"] == "length" for c in calls)))
            results.append(after)
    s = summarize_results(results)
    group = [r for r in rows if r["arm"] == arm]
    totals = {k: round(sum(r[k] for r in group), 7) for k in
              ("before", "after", "calls", "plans", "parsed", "payload", "sent", "usd", "cutoff")}
    summaries.append(dict(arm=arm, accepted=accepted, repair_calls=len(repairs),
        repair_usd=round(sum(c["cost_usd"] for c in repairs), 7),
        gained=sum(r["after"] > r["before"] for r in group),
        lost=sum(r["after"] < r["before"] for r in group),
        macro=s["overall"]["macro_e2e_success_rate"], utility=ns["compute_utility"](s), **totals))
save("repair_episodes.csv", rows)
save("repair_summary.csv", summaries)
