"""Validate matched inputs and summarize three local arms using archived scoring."""
import csv
import json
from expand_pair import HERE, OUT, SRC, TASKS, prepare


def save(name, rows):
    with (HERE / name).open("w", newline="", encoding="utf8") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


prepare()
from civflow.runner import summarize_results
from civflow.llm import extract_json_object

search = {"__name__": "archived_search"}
exec(compile(SRC, "aflow_mcts.py", "exec"), search)
generations = []
for suffix in ("", "_direct"):
    prompts = []
    for arm in ("original", "enhanced"):
        folder = OUT / (arm + suffix)
        messages = json.loads((folder / "prompt.json").read_text(encoding="utf8"))
        prompts.append((messages[0], json.loads(messages[1]["content"])))
        for call in map(json.loads, (folder / "generation.jsonl").open(encoding="cp936")):
            generations.append(dict(batch=folder.name, node=call["node_name"], model=call["actual_model"],
                finish=call["finish_reason"], output=call["usage"]["completion_tokens"],
                content_chars=len(call["content"] or ""), usd=call["cost_usd"]))
    extra = prompts[1][1].pop("per_task_experience")
    assert prompts[0] == prompts[1] and extra["child_node_id"] == 4
    assert [n["node_id"] for n in prompts[0][1]["global_search_archive"]] == list(range(5))
save("pair_generation.csv", generations)

rows, summaries, initial, experience = [], [], {}, []
for arm in ("parent", "original_direct", "enhanced_direct", "original_json", "enhanced_json"):
    results = []
    for task, ids in TASKS.items():
        for iid in ids:
            ep = OUT / arm / "episodes" / f"{task}-normal-{iid}"
            paths = sorted(ep.glob("attempt*/result.json"))
            assert paths, ep
            d = paths[-1].parent
            r = json.loads(paths[-1].read_text(encoding="utf8"))
            assert r.get("ended_at") and r["game_seed"] == 20261101 + iid and r["env_steps"] <= 150, ep
            metrics = json.loads((d / "initial_summary.json").read_text(encoding="utf8"))["task_metrics"]
            assert metrics == initial.setdefault((task, iid), metrics), ep
            ledger = d / "api_calls.jsonl"
            calls = list(map(json.loads, ledger.open(encoding="utf8"))) if ledger.exists() else []
            assert len(calls) == r["api_calls_total"]
            valid = [c for c in calls if not c.get("error_type")]
            errors = [c for c in calls if c.get("error_type")]
            plans = [c for c in valid if c["node_name"] == "turn_planner"]
            assert all(c["actual_model"] == "deepseek-flash" and c.get("usage") for c in valid)
            assert all(c["node_name"] == "turn_planner" and c["http_status"] == 400 for c in errors)
            results.append(r)
            rows.append(dict(arm=arm, task=task, iid=iid, attempts=len(paths), stop=r["stop_reason"],
                success=r["success"], steps=r["env_steps"], calls=len(calls), responded=len(valid),
                planner_400=len(errors), planner_responses=len(plans), usd=r["cost_usd"],
                cutoff=sum(c.get("finish_reason") == "length" for c in calls),
                reviews=r["diagnostics"].get("critic_interventions", 0)))
    summary = summarize_results(results)
    total = summary["overall"]
    summaries.append(dict(arm=arm, **{t: summary["by_task"][t]["native_success"] for t in TASKS},
                          wins=total["total_success"], macro=total["macro_e2e_success_rate"],
                          usd=total["total_cost_usd"], utility=search["compute_utility"](summary)))
    print(summaries[-1])
    if arm != "parent":
        source = OUT / arm.replace("_json", "_direct")
        log = (source / "generation.jsonl").read_text(encoding="cp936").splitlines()
        proposal = extract_json_object(json.loads(log[-1])["content"])
        assert proposal["python_code"] == (source / "candidate.py").read_text(encoding="utf8")
        delta = round(summaries[-1]["utility"] - summaries[0]["utility"], 4)
        experience.append(dict(parent_id=3, local_child=arm, label="success" if delta >= 0 else "failure",
            modification=proposal.get("modification_summary"), targeted_failure_modes=proposal.get("targeted_failure_modes"),
            delta_utility=delta, delta_macro_sr=round(summaries[-1]["macro"]-summaries[0]["macro"], 4),
            task_win_changes={t: summaries[-1][t]-summaries[0][t] for t in TASKS}))
save("pair_episodes.csv", rows)
save("pair_summary.csv", summaries)
(HERE / "pair_experience.json").write_text(json.dumps(experience, ensure_ascii=False, indent=2), encoding="utf8")
