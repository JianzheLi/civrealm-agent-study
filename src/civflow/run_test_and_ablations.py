"""Run strictly held-out 5-task test suite, ablations, and landmark case comparisons after MCTS."""
import argparse
import json
from pathlib import Path
from civstudy.common import ROOT, plain, read_jsonl, write_json
from civflow.llm import query_balance_cny
from civflow.runner import run_batch, summarize_results


def load_precomputed_dev_baseline(task: str, id_list: list[int]) -> list[dict]:
    v5_dir = ROOT / "runs/development-baseline-v5-20261101"
    wanted = set(int(x) for x in id_list)
    attempts = read_jsonl(v5_dir / f"attempts_{task}.jsonl")
    # Also cross-check common_failure_patterns.csv if transport
    famine_wipeout_ids = set()
    cf_csv = ROOT / "reports/failure_diagnosis/common_failure_patterns.csv"
    if task == "development_transport" and cf_csv.exists():
        import csv
        for row in csv.DictReader(cf_csv.open()):
            if str(row.get("lost_all_settlers_before_city", "")).lower() in ("true", "1"):
                famine_wipeout_ids.add(int(row["instance_id"]))

    by_inst = {}
    for r in attempts:
        iid = int(r["instance_id"])
        if iid in wanted and r.get("stop_reason") not in ("infrastructure_error", "interrupted", "running"):
            by_inst[iid] = {
                "task_type": task,
                "instance_id": iid,
                "episode_id": r["episode_id"],
                "stop_reason": r["stop_reason"],
                "success": bool(r["success"]),
                "env_steps": r.get("env_steps", 0),
                "api_calls_total": r.get("api_calls_total", 0),
                "cost_usd": r.get("cost_usd_known", 0.0) or 0.0,
                "duration_s": r.get("duration_s", 0.0) or 0.0,
                "diagnostics": {
                    "all_settlers_lost_before_city": (iid in famine_wipeout_ids),
                    "low_score_founding": (r["stop_reason"] == "native_failure" and task == "development_build_city"),
                    "opening_loss_by_t4": False,
                    "truncation_repairs": 0,
                    "critic_interventions": 0,
                    "critic_revisions": 0,
                },
            }
    return [by_inst[i] for i in id_list if i in by_inst]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mcts-exp", default="td_aflow_mcts_20261130")
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()

    tree_path = ROOT / "runs" / args.mcts_exp / "mcts_tree.json"
    tree = json.loads(tree_path.read_text())
    best_id = tree["best_node_id"]
    best_node = next(n for n in tree["nodes"] if n["node_id"] == best_id)
    best_wf_path = str(ROOT / best_node["code_path"])
    seed_node = next(n for n in tree["nodes"] if n["node_id"] == 1)
    seed_wf_path = str(ROOT / seed_node["code_path"])
    print(f"[Held-Out Suite] Best MCTS Workflow: Node {best_id} ({best_node['name']}) -> {best_wf_path}", flush=True)

    manifest = json.loads((ROOT / "configs/five_task_rsi_manifest.json").read_text())
    dev_full_manifest = json.loads((ROOT / "configs/development_instances.json").read_text())

    # Strictly disjoint Held-Out Test Set D_T (zero overlap with D_V = search_val_subset.json!)
    heldout_test_map = {
        "development_build_city": dev_full_manifest["development_build_city"]["instance_ids"][40:70],   # N=30 paired (includes 349)
        "development_transport": dev_full_manifest["development_transport"]["instance_ids"][70:100],    # N=30 paired (includes 329, 351)
        "diplomacy_trade_tech": [630, 198, 166, 136, 835] + manifest["diplomacy_trade_tech"]["test_ids"][:3],  # N=8 (5 paired + 3 expanded)
        "battle_ancient_era": [330, 758, 379] + manifest["battle_ancient_era"]["test_ids"][:3],         # N=6 (3 paired + 3 expanded)
        "battle_defend_city": [131, 819, 697] + manifest["battle_defend_city"]["test_ids"][:3],         # N=6 (3 paired + 3 expanded)
    }
    suite_dir = ROOT / "runs/heldout_evaluation_20261130"
    suite_dir.mkdir(parents=True, exist_ok=True)
    write_json(suite_dir / "heldout_test_manifest.json", heldout_test_map)

    # 1. Evaluate Champion TD-AFlow* across ALL 80 Held-Out Test Episodes + Landmark Qualitative Cases!
    test_plus_cases = {k: list(v) for k, v in heldout_test_map.items()}
    for extra_t, extra_ids in [
        ("development_build_city", [93]),
        ("development_transport", [631]),
    ]:
        for eid in extra_ids:
            if eid not in test_plus_cases[extra_t]:
                test_plus_cases[extra_t].append(eid)

    run_batch(
        "heldout_evaluation_20261130/td_aflow_champion",
        best_wf_path,
        test_plus_cases,
        workers=args.workers,
        max_env_steps=115,
    )

    # 2. Strictly 1-to-1 Paired 25-episode 5-task Ablation Subset D_abl (100% paired with baseline_v5 & TD-AFlow*!)
    ablation_map = {
        "development_build_city": heldout_test_map["development_build_city"][:7],
        "development_transport": heldout_test_map["development_transport"][:7],
        "diplomacy_trade_tech": [630, 198, 166, 136, 835],
        "battle_ancient_era": [330, 758, 379],
        "battle_defend_city": [131, 819, 697],
    }
    write_json(suite_dir / "ablation_subset_manifest.json", ablation_map)

    # 2a. Seed Neuro-Symbolic Workflow (Node 1: SymbolicState + MenuCurator + System-1, w/o MCTS evolution)
    if (query_balance_cny() or 99.0) >= 0.15:
        run_batch(
            "heldout_evaluation_20261130/ablation_seed_node1",
            seed_wf_path,
            ablation_map,
            workers=args.workers,
            max_env_steps=90,
        )

    # 2b. Create and evaluate w/o Conditional System-2 Critic/Gate ablation from Champion
    if (query_balance_cny() or 99.0) >= 0.15:
        no_critic_path = suite_dir / "workflow_champion_no_critic.py"
        champ_code = Path(best_wf_path).read_text()
        patched_code = champ_code + (
            "\n\n# Ablation wrapper disabling System-2 gate critic\n"
            "_OrigEvolved = EvolvedWorkflow\n"
            "import civflow.operators as _ops_mod\n"
            "class EvolvedWorkflow(_OrigEvolved):\n"
            "    name = 'ablation_no_gate_critic'\n"
            "    def step(self, raw_context, total_action_count, llm_client, memory, decision_id):\n"
            "        orig_fn = getattr(self.__class__.__mro__[1], 'step')\n"
            "        g = orig_fn.__globals__\n"
            "        prev = g.get('is_high_risk_gate')\n"
            "        g['is_high_risk_gate'] = lambda *a, **kw: (False, [])\n"
            "        try:\n"
            "            return orig_fn(self, raw_context, total_action_count, llm_client, memory, decision_id)\n"
            "        finally:\n"
            "            if prev is not None:\n"
            "                g['is_high_risk_gate'] = prev\n"
        )
        no_critic_path.write_text(patched_code)
        run_batch(
            "heldout_evaluation_20261130/ablation_no_gate_critic",
            str(no_critic_path),
            ablation_map,
            workers=args.workers,
            max_env_steps=100,
        )

    # 2c. Hand-crafted 3-Node Static Multi-Agent System (Planner -> Actor -> Critic on EVERY step)
    if (query_balance_cny() or 99.0) >= 0.25:
        run_batch(
            "heldout_evaluation_20261130/ablation_static_mas",
            "handcrafted_static_mas",
            ablation_map,
            workers=args.workers,
            max_env_steps=80,
        )

    print(f"[Held-Out Suite COMPLETE] Final CNY balance: {query_balance_cny()}", flush=True)


if __name__ == "__main__":
    main()
