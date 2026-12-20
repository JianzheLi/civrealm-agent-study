"""Local next-generation comparison using one frozen parent and two feedback conditions."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import random
import textwrap

from expand_pair import HERE, OUT, SRC, TASKS, prepare, upstream

DEST = OUT.parent / "td_evidence"
ARMS = ("control1", "evidence1", "control2", "evidence2")


def inputs():
    from civflow.runner import summarize_results
    from civflow.llm import extract_json_object
    from civstudy.common import plain
    ns = {"__name__": "archived_search"}
    exec(compile(SRC, "aflow_mcts.py", "exec"), ns)
    nodes = [n for n in json.loads(upstream("papers/data/mcts_tree.json"))["nodes"] if n["node_id"] < 5]
    paths = sorted((OUT / "original_json/episodes").glob("*/attempt0/result.json"))
    results = [json.loads(p.read_text(encoding="utf8")) for p in paths]
    assert {(r["task_type"], r["instance_id"]) for r in results} == {(t, i) for t in TASKS for i in TASKS[t]}
    summary = summarize_results(results)
    assert len(results) == 15 and summary["overall"]["total_success"] == 14
    source = OUT / "original_direct"
    generation = json.loads((source / "generation.jsonl").read_text(encoding="cp936"))
    proposal = extract_json_object(generation["content"])
    code = (source / "candidate.py").read_text(encoding="utf8")
    assert code == proposal["python_code"]
    parent = dict(node_id=5, parent_id=3, evaluated=True, summary=summary,
                  experience=dict(success=[], failure=[]), modification_summary=proposal["modification_summary"],
                  utility=ns["compute_utility"](summary), macro_e2e_sr=summary["overall"]["macro_e2e_success_rate"],
                  avg_cost_usd=summary["overall"]["avg_cost_usd"])
    nodes.append(parent)
    _, probs = ns["soft_mixed_select"](nodes[1:], rng=random.Random(0))
    ns.update(tree=dict(nodes=nodes), parent=parent, node_id=6, parent_code=code, sel_probs=probs)
    start = SRC.index("        parent_diag = {}")
    exec(textwrap.dedent(SRC[start:SRC.index('        print(f"[MCTS Round', start)]), ns)
    base = plain(ns["user_prompt"])
    base["runtime"] = "Cache-aligned decision messages. The shared tactical planner requests a JSON turn_plan."
    audit, = [x for x in json.loads((HERE / "planner_feedback.json").read_text(encoding="utf8"))
              if x["candidate"] == "original"]
    extra = {k: audit[k] for k in ("operator", "execution", "contribution", "gain_timing")}
    extra["measurement"] = ("off disables planning. default uses the parent. sent is an experimental delivery "
                            "condition. sent counts plans present in the current decision request. "
                            "Each condition covers the same nine eligible maps once.")
    enhanced = dict(base, execution_evidence=extra)
    assert {k: v for k, v in enhanced.items() if k != "execution_evidence"} == base
    return ns["OPTIMIZER_SYSTEM_PROMPT"], base, enhanced


def generate(arm):
    from civflow.llm import LLMNodeClient, extract_json_object
    folder = DEST / arm
    folder.mkdir(parents=True, exist_ok=False)
    prompt = enhanced if arm.startswith("evidence") else base
    messages = [dict(role="system", content=system), dict(role="user", content=json.dumps(prompt, ensure_ascii=False))]
    (folder / "prompt.json").write_text(json.dumps(messages, ensure_ascii=False), encoding="utf8")
    client = LLMNodeClient(folder / "generation.jsonl", dict(run_id=arm, role="rsi_meta_optimizer"), timeout_s=240)
    for attempt in range(3):
        rec = client.invoke_messages(node_name=f"local_r6_a{attempt}", messages=messages, thinking=False,
                                     max_tokens=16384, json_mode=True, decision_id="local_r6")
        try:
            code = extract_json_object(rec["content"])["python_code"]
            compile(code, "candidate.py", "exec")
        except (SyntaxError, ValueError, KeyError) as exc:
            messages.extend([dict(role="assistant", content=rec["content"]),
                             dict(role="user", content=f"Verification failed: {exc}. Return complete corrected JSON.")])
            continue
        (folder / "candidate.py").write_text(code, encoding="utf8")
        print(arm, len(code), rec["actual_model"], flush=True)
        return
    raise ValueError(arm)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--generate", action="store_true")
    args = parser.parse_args()
    prepare()
    system, base, enhanced = inputs()
    print(base["selection_probabilities"], enhanced["execution_evidence"]["execution"]["default"])
    if args.generate:
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(generate, ARMS))
