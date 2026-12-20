"""Reconstruct the round-5 prompt from the pre-expansion tree. Generate only on request."""
import argparse
import ast
import json
import random
import sys
import textwrap

from reliability import HERE, bounds

sys.path.insert(0, str(HERE / "support"))
from local_abc import ROOT, prepare, upstream

OUT = ROOT / "runs/td_feedback_pair"
SRC = upstream("src/civflow/aflow_mcts.py").decode()
TASKS = ast.literal_eval("{" + SRC.split("    val_task_map = {", 1)[1].split("    }", 1)[0] + "}")


def prompts():
    from civstudy.common import plain
    ns = {"__name__": "archived_search"}
    exec(compile(SRC, "aflow_mcts.py", "exec"), ns)
    nodes = [n for n in json.loads(upstream("papers/data/mcts_tree.json"))["nodes"] if n["node_id"] < 5]
    assert [n["node_id"] for n in nodes] == list(range(5))
    for n in nodes:
        for key, entries in n["experience"].items():
            n["experience"][key] = [e for e in entries if e["child_node_id"] < 5]
    parent, child = nodes[3:5]
    assert [e["child_node_id"] for e in parent["experience"]["failure"]] == [4]
    assert not parent["experience"]["success"] and child["parent_id"] == 3
    _, probs = ns["soft_mixed_select"](nodes[1:], rng=random.Random(0))
    ns.update(tree={"nodes": nodes}, parent=parent, node_id=5, sel_probs=probs,
              parent_code=upstream("papers/data/workflows/workflow_node3.py").decode())
    # Reuse the exact archived prompt builder, without running the search or reading future code.
    start = SRC.index("        parent_diag = {}")
    exec(textwrap.dedent(SRC[start:SRC.index('        print(f"[MCTS Round', start)]), ns)
    base = ns["user_prompt"]
    pl, ph = bounds(parent)
    cl, ch = bounds(child)
    extra = dict(child_node_id=4, delta_utility_bounds_at_recorded_cost=[round(cl-ph, 4), round(ch-pl, 4)],
                 note="Infrastructure errors are unresolved outcomes. Preserve task strengths while fixing regressions.",
                 by_task={})
    for t, p in parent["summary"]["by_task"].items():
        c = child["summary"]["by_task"][t]
        delta = c["native_success"] - p["native_success"]
        extra["by_task"][t] = dict(n=p["n"], parent_wins=p["native_success"], child_wins=c["native_success"],
            parent_infra=p["infrastructure_error"], child_infra=c["infrastructure_error"],
            win_delta_bounds=[delta-p["infrastructure_error"], delta+c["infrastructure_error"]])
    return ns["OPTIMIZER_SYSTEM_PROMPT"], plain(base), extra


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--generate", choices=("original", "enhanced"))
    parser.add_argument("--direct", action="store_true", help="Separate matched non-thinking generation batch")
    args = parser.parse_args()
    prepare()
    system, base, extra = prompts()
    assert sum(map(len, TASKS.values())) == 15
    print(base["selection_probabilities"], extra["delta_utility_bounds_at_recorded_cost"])
    if args.generate:
        from civflow.llm import LLMNodeClient, extract_json_object
        folder = OUT / (args.generate + ("_direct" if args.direct else ""))
        folder.mkdir(parents=True, exist_ok=False)
        if args.generate == "enhanced":
            base["per_task_experience"] = extra
        messages = [dict(role="system", content=system), dict(role="user", content=json.dumps(base, ensure_ascii=False))]
        (folder / "prompt.json").write_text(json.dumps(messages, ensure_ascii=False), encoding="utf8")
        client = LLMNodeClient(folder / "generation.jsonl", {"run_id": folder.name, "role": "rsi_meta_optimizer"}, timeout_s=240)
        for i in range(3):
            rec = client.invoke_messages(node_name=f"expand_r5_a{i}", messages=messages, thinking=not args.direct,
                reasoning_effort="low", max_tokens=16384, json_mode=True, decision_id="mcts_r5")
            try:
                proposal = extract_json_object(rec["content"])
                code = proposal["python_code"]
                compile(code, "candidate.py", "exec")
                assert any(isinstance(n, ast.ClassDef) and n.name == "EvolvedWorkflow" for n in ast.parse(code).body)
            except (SyntaxError, ValueError, KeyError, AssertionError) as e:
                messages += [dict(role="assistant", content=rec["content"]),
                             dict(role="user", content=f"Verification failed: {e}. Return complete corrected python_code in JSON.")]
                continue
            (folder / "candidate.py").write_text(code, encoding="utf8")
            print(folder.name, len(code), rec["actual_model"], rec["finish_reason"])
            break
        else:
            sys.exit("No valid candidate")
