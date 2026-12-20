"""Audit plan delivery, then compare outcomes on matched eligible tasks only."""
import csv
import json
from collections import Counter

from ablate import ROOT, TASK_MAP, TASKS, MODES
from expand_pair import HERE


def save(name, rows):
    with (HERE / name).open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def read_episode(candidate, mode, task, iid):
    ep = ROOT / candidate / mode / "episodes" / f"{task}-normal-{iid}"
    d = ep / "attempt1"
    result = json.loads((d / "result.json").read_text(encoding="utf8"))
    assert result.get("ended_at") and result["game_seed"] == 20261101 + iid, ep
    assert result["stop_reason"] in ("native_success", "native_failure", "step_limit"), ep
    metrics = json.loads((d / "initial_summary.json").read_text(encoding="utf8"))["task_metrics"]
    assert metrics == initial.setdefault((task, iid), metrics), ep
    events = json.loads((ep / "planner.json").read_text(encoding="utf8"))
    with (d / "steps.jsonl").open(encoding="utf8") as f:
        steps = list(map(json.loads, f))
    with (d / "api_calls.jsonl").open(encoding="utf8") as f:
        calls = list(map(json.loads, f))
    assert len(steps) == result["env_steps"] <= 150 and len(calls) == result["api_calls_total"]
    assert all(c["actual_model"] == "deepseek-flash" and c["usage"] for c in calls)
    plans = [c for c in calls if c["node_name"] == "turn_planner"]
    assert [c["decision_id"] for c in plans] == ([] if mode == "off" else [e["decision"] for e in events])
    decisions = {c["decision_id"] for c in calls if c["node_name"].startswith("td_r5_")}
    assert all(e["decision"] in decisions for e in events)
    counts = {key: sum(e[key] for e in events) for key in ("parsed", "payload", "sent")}
    assert counts["sent"] <= counts["payload"] <= counts["parsed"] <= len(plans)
    traces[candidate, mode, task, iid] = [s["chosen_action"] for s in steps]
    first = next((int(e["decision"].split("-d")[-1]) for e in events if e["sent"]), None)
    return dict(candidate=candidate, mode=mode, task=task, iid=iid, stop=result["stop_reason"],
                wins=int(bool(result["success"])), steps=len(steps), triggers=len(events),
                requests=len(plans), **counts, first_sent=first, calls=len(calls),
                cutoffs=sum(c["finish_reason"] == "length" for c in calls),
                plan_usd=round(sum(c["cost_usd"] for c in plans), 8), usd=result["cost_usd"])


initial, traces = {}, {}
rows, feedback, differences = [], [], []
for candidate, tasks in TASK_MAP.items():
    for mode in MODES:
        for task in tasks:
            for iid in TASKS[task]:
                rows.append(read_episode(candidate, mode, task, iid))
    subset = [r for r in rows if r["candidate"] == candidate]
    by_mode = {}
    for mode in MODES:
        group = [r for r in subset if r["mode"] == mode]
        totals = Counter()
        for r in group:
            totals.update({k: v for k, v in r.items() if k not in ("iid", "first_sent") and isinstance(v, (float, int))})
        totals["episodes"] = len(group)
        totals["exposed_episodes"] = sum(r["sent"] > 0 for r in group)
        totals["usd"] = round(totals["usd"], 6)
        totals["plan_usd"] = round(totals["plan_usd"], 6)
        totals["status"] = ("disabled" if mode == "off" else "not_triggered" if not totals["triggers"]
                            else "not_delivered" if not totals["sent"] else
                            "delivered" if totals["sent"] == totals["triggers"] else "partial")
        by_mode[mode] = dict(totals)
        print(candidate, mode, dict(totals))
    contrasts = {}
    for new, old in (("default", "off"), ("sent", "off"), ("sent", "default")):
        pairs = {}
        for task in tasks:
            for iid in TASKS[task]:
                pair = {r["mode"]: r for r in subset if r["task"] == task and r["iid"] == iid}
                pairs[f"{task}-{iid}"] = pair[new]["wins"] - pair[old]["wins"]
                left, right = (traces[candidate, arm, task, iid] for arm in (old, new))
                diff = next((j for j, (a, b) in enumerate(zip(left, right)) if a != b), None)
                first = pair[new]["first_sent"]
                differences.append(dict(candidate=candidate, task=task, iid=iid, contrast=f"{new}_vs_{old}",
                    win_delta=pair[new]["wins"] - pair[old]["wins"], first_diff=diff, first_sent=first,
                    old_action=left[diff] if diff is not None else None,
                    new_action=right[diff] if diff is not None else None,
                    delivered_by_diff=first is not None and diff is not None and first <= diff))
        contrasts[f"{new}_vs_{old}"] = dict(gains=[k for k, v in pairs.items() if v > 0],
                                           losses=[k for k, v in pairs.items() if v < 0])
    gains = [d for d in differences if d["candidate"] == candidate and d["contrast"] == "sent_vs_off"
             and d["win_delta"] == 1]
    feedback.append(dict(candidate=candidate, operator="turn_planner", execution=by_mode,
                         paired_changes=contrasts, contribution="unconfirmed_single_trial",
                         gain_timing=[dict(iid=d["iid"], first_diff=d["first_diff"], first_sent=d["first_sent"])
                                      for d in gains],
                         optimizer_note="Do not credit the planner for workflow-level gains without "
                                        "matched-state evidence. Check plan delivery in cached messages."))
save("planner_episodes.csv", rows)
save("planner_differences.csv", differences)
(HERE / "planner_feedback.json").write_text(json.dumps(feedback, indent=2), encoding="utf8")
