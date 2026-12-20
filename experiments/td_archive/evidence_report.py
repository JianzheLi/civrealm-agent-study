"""Validate the two prompt conditions and audit every locally generated child."""
import csv
import json

from evolve_evidence import ARMS, DEST, HERE, SRC, TASKS, prepare


def save(name, rows):
    with (HERE / name).open("w", newline="", encoding="utf8") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


prepare()
from civflow.llm import extract_json_object
from civflow.runner import summarize_results

ns = {"__name__": "archived_search"}
exec(compile(SRC, "aflow_mcts.py", "exec"), ns)
preflight = {r["candidate"]: r for r in csv.DictReader((HERE / "evidence_preflight.csv").open())}
metrics, prompts, rows, summaries, feedback = {}, [], [], [], []
for arm in ARMS:
    folder = DEST / arm
    system, user = json.loads((folder / "prompt.json").read_text(encoding="utf8"))
    prompt = json.loads(user["content"])
    if arm.startswith("evidence"):
        evidence = prompt.pop("execution_evidence")
        assert evidence["execution"]["default"]["sent"] == 0
        assert "optimizer_note" not in evidence
    prompts.append((system, prompt))
    assert prompts[-1] == prompts[0]
    generation = list(map(json.loads, (folder / "generation.jsonl").open(encoding="cp936")))
    proposal = extract_json_object(generation[-1]["content"])
    assert proposal["python_code"] == (folder / "candidate.py").read_text(encoding="utf8")
    results = []
    for task, ids in TASKS.items():
        for iid in ids:
            ep = folder / "episodes" / f"{task}-normal-{iid}"
            d = ep / "attempt1"
            r = json.loads((d / "result.json").read_text(encoding="utf8"))
            assert r.get("ended_at") and r["game_seed"] == 20261101 + iid and r["env_steps"] <= 150, ep
            initial = json.loads((d / "initial_summary.json").read_text(encoding="utf8"))["task_metrics"]
            assert metrics.setdefault((task, iid), initial) == initial, ep
            f = d / "api_calls.jsonl"
            calls = list(map(json.loads, f.open(encoding="utf8"))) if f.exists() else []
            assert all(c["actual_model"] == "deepseek-flash" and c["usage"] for c in calls)
            assert len(calls) == r["api_calls_total"]
            events = json.loads((ep / "planner.json").read_text(encoding="utf8"))
            plans = [c for c in calls if c["node_name"] == "turn_planner"]
            assert [e["decision"] for e in events] == [c["decision_id"] for c in plans]
            downstream = {c["decision_id"] for c in calls if c["node_name"].startswith("td_r6_")}
            assert all(e["decision"] in downstream for e in events)
            diagnosis = r["stop_reason"]
            if diagnosis == "infrastructure_error" and r.get("error_msg") == preflight[arm]["attack"]:
                diagnosis = "reproduced_candidate_error"
            rows.append(dict(arm=arm, task=task, iid=iid, stop=r["stop_reason"], diagnosis=diagnosis,
                success=int(bool(r["success"])), steps=r["env_steps"], calls=len(calls), plans=len(plans),
                **{k: sum(e[k] for e in events) for k in ("parsed", "payload", "sent")},
                plan_usd=sum(c["cost_usd"] for c in plans), usd=r["cost_usd"],
                cutoff=sum(c["finish_reason"] == "length" for c in calls)))
            results.append(r)
    s = summarize_results(results)
    group = [r for r in rows if r["arm"] == arm]
    totals = {k: round(sum(r[k] for r in group), 7) for k in
              ("success", "calls", "plans", "parsed", "payload", "sent", "plan_usd", "usd", "cutoff")}
    summaries.append(dict(arm=arm, **{t: s["by_task"][t]["native_success"] for t in TASKS},
        macro=s["overall"]["macro_e2e_success_rate"], utility=ns["compute_utility"](s),
        generation_usd=sum(c["cost_usd"] for c in generation), **totals))
    feedback.append(dict(candidate=arm, modification=proposal["modification_summary"], execution=totals,
        delivery_verified=bool(totals["plans"] and totals["sent"] == totals["plans"]),
        offline_checks=preflight[arm], failures=[dict(task=r["task"], iid=r["iid"], reason=r["diagnosis"])
        for r in group if not r["success"]]))
save("evidence_episodes.csv", rows)
save("evidence_summary.csv", summaries)
(HERE / "evidence_children.json").write_text(json.dumps(feedback, ensure_ascii=False, indent=2), encoding="utf8")
