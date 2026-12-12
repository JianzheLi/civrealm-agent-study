"""Run large-sample 5-task unseen test suite (N=90 paired unseen maps) + Gen 6* (32K Dual-Process) & Baseline-32K."""
import argparse
import json
from pathlib import Path
from civstudy.common import ROOT, write_json
from civflow.llm import query_balance_cny
from civflow.runner import run_batch


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=12)
    args = parser.parse_args()

    manifest = json.loads((ROOT / "configs/five_task_rsi_manifest.json").read_text())
    dev_manifest = json.loads((ROOT / "configs/development_instances.json").read_text())
    val_subset = json.loads((ROOT / "runs/td_aflow_mcts_20261130/search_val_subset.json").read_text())

    wf_node6 = str(ROOT / "runs/td_aflow_mcts_20261130/workflows/workflow_node6.py")
    suite_dir = ROOT / "runs/expanded_5task_suite_20261130"
    suite_dir.mkdir(parents=True, exist_ok=True)

    # 1. Evaluate Gen 6* (32K Unlocked Dual-Process TD-AFlow) on the 15-episode 5-task validation set D_V
    print("=== [Stage 1/4] Evaluating Gen 6* (32K Dual-Process) on 15-game 5-task validation set D_V ===", flush=True)
    run_batch(
        "expanded_5task_suite_20261130/eval_node6_val",
        wf_node6,
        val_subset,
        workers=args.workers,
        max_env_steps=220,
    )

    # 2. Strictly disjoint 90-map 5-task Unseen Test Benchmark D_T (zero overlap with D_V!)
    heldout_90_map = {
        "development_build_city": dev_manifest["development_build_city"]["instance_ids"][40:70],      # N = 30
        "development_transport": dev_manifest["development_transport"]["instance_ids"][70:95],       # N = 25
        "diplomacy_trade_tech": [630, 198, 166, 136, 835] + manifest["diplomacy_trade_tech"]["test_ids"][:10],  # N = 15
        "battle_ancient_era": [330, 758, 379] + manifest["battle_ancient_era"]["test_ids"][:7],      # N = 10
        "battle_defend_city": [131, 819, 697] + manifest["battle_defend_city"]["test_ids"][:7],      # N = 10
    }
    write_json(suite_dir / "heldout_90_manifest.json", heldout_90_map)

    print("=== [Stage 2/4] Evaluating Gen 6* (32K Dual-Process) across ALL 90 Unseen 5-Task Test Maps ===", flush=True)
    run_batch(
        "expanded_5task_suite_20261130/ours_node6_unseen90",
        wf_node6,
        heldout_90_map,
        workers=args.workers,
        max_env_steps=220,
    )

    # 3. Run missing Baseline (baseline_v5) episodes on the 24 newly added Diplomacy/Battle/Defend unseen test maps
    # (30 Build City + 25 Transport + 5 Diplo + 3 Battle + 3 Defend = 66 unseen baseline maps are ALREADY precomputed!)
    missing_base_map = {
        "diplomacy_trade_tech": manifest["diplomacy_trade_tech"]["test_ids"][:10],  # 10 new
        "battle_ancient_era": manifest["battle_ancient_era"]["test_ids"][:7],       # 7 new
        "battle_defend_city": manifest["battle_defend_city"]["test_ids"][:7],       # 7 new
    }
    print("=== [Stage 3/4] Running missing Single-Step Baseline episodes to complete 90/90 1-to-1 Unseen Pairs ===", flush=True)
    run_batch(
        "expanded_5task_suite_20261130/base_v5_missing24",
        "baseline_v5",
        missing_base_map,
        workers=args.workers,
        max_env_steps=220,
    )

    # 4. Controlled 32K Single-Step Baseline Ablation (baseline_32k on D_V, N=15) if balance allows
    bal = query_balance_cny()
    print(f"=== [Stage 4/4] Checking CNY balance ({bal}) for Baseline-32K 5-task ablation ===", flush=True)
    if bal is None or bal >= 4.0:
        run_batch(
            "expanded_5task_suite_20261130/eval_base32k_val",
            "baseline_32k",
            val_subset,
            workers=args.workers,
            max_env_steps=220,
        )

    print(f"=== [ALL STAGES COMPLETE] Final CNY Balance: {query_balance_cny()} ===", flush=True)


if __name__ == "__main__":
    main()
