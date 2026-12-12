"""Run Single-Step Deep-Reasoning Baseline unlocked to 32,768 max_tokens (baseline_32k) in parallel on D_V (15) + D_T (90)."""
import argparse
import json
from civstudy.common import ROOT
from civflow.llm import query_balance_cny
from civflow.runner import run_batch


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=12)
    args = parser.parse_args()

    manifest = json.loads((ROOT / "configs/five_task_rsi_manifest.json").read_text())
    dev_manifest = json.loads((ROOT / "configs/development_instances.json").read_text())
    val_subset = json.loads((ROOT / "runs/td_aflow_mcts_20261130/search_val_subset.json").read_text())

    # 1. Evaluate Baseline-32K on the exact 15-episode 5-task validation set D_V
    print("=== [Baseline-32K 1/2] Evaluating baseline_32k on 15-game 5-task validation set D_V ===", flush=True)
    run_batch(
        "expanded_5task_suite_20261130/eval_base32k_val",
        "baseline_32k",
        val_subset,
        workers=args.workers,
        max_env_steps=220,
    )

    # 2. Evaluate Baseline-32K across ALL 90 Unseen 5-Task Test Maps D_T (exact 1-to-1 match with ours_node6_unseen90!)
    heldout_90_map = {
        "development_build_city": dev_manifest["development_build_city"]["instance_ids"][40:70],      # N = 30
        "development_transport": dev_manifest["development_transport"]["instance_ids"][70:95],       # N = 25
        "diplomacy_trade_tech": [630, 198, 166, 136, 835] + manifest["diplomacy_trade_tech"]["test_ids"][:10],  # N = 15
        "battle_ancient_era": [330, 758, 379] + manifest["battle_ancient_era"]["test_ids"][:7],      # N = 10
        "battle_defend_city": [131, 819, 697] + manifest["battle_defend_city"]["test_ids"][:7],      # N = 10
    }
    print("=== [Baseline-32K 2/2] Evaluating baseline_32k across ALL 90 Unseen 5-Task Test Maps D_T ===", flush=True)
    run_batch(
        "expanded_5task_suite_20261130/base_32k_unseen90",
        "baseline_32k",
        heldout_90_map,
        workers=args.workers,
        max_env_steps=220,
    )

    print(f"=== [Baseline-32K ALL COMPLETE] Final CNY Balance: {query_balance_cny()} ===", flush=True)


if __name__ == "__main__":
    main()
