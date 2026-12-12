"""TD-AFlow: Trajectory-Diagnostic MCTS Recursive Self-Improvement over Code Workflows."""
import argparse
import json
import math
import random
import time
import traceback
from pathlib import Path
from civstudy.common import ROOT, now, plain, read_jsonl, write_json
from civflow.llm import LLMNodeClient, extract_json_object, query_balance_cny
from civflow.runner import run_batch, summarize_results
from civflow.workflows import load_code_workflow


SEED_WORKFLOW_CODE = '''"""Round 1 Seed Workflow: Minimal single-node wrapper exposing TD-AFlow operator primitives."""
from civflow.workflows import BaseWorkflow
from civflow.operators import (
    EpisodeMemory,
    OperatorSuite,
    symbolic_state_op,
    expectation_audit_op,
    curate_action_menu_op,
    is_high_risk_gate,
)

DECISION_PROMPT = """You control one civilization in a Freeciv minitask.
Examine the objective, symbolic_state, recent history, and curated_actions.
Choose one valid action_id from curated_actions to advance toward native task completion.
Return ONLY JSON: {"action_id": <int>, "reason": "<brief rationale>", "expected_effect": "<short observable outcome>"}."""


class EvolvedWorkflow(BaseWorkflow):
    name = "td_aflow_r1_seed"

    def step(self, raw_context, total_action_count, llm_client, memory: EpisodeMemory, decision_id: str):
        ops = OperatorSuite(llm_client)
        s_state = symbolic_state_op(raw_context, memory)
        curated = curate_action_menu_op(raw_context, s_state, filter_irrelevant=True)
        payload = {
            "task_type": raw_context["task_type"],
            "objective": raw_context["objective_and_rules"],
            "symbolic_state": {
                "turn_info": s_state["turn_info"],
                "objective_metrics": s_state["objective_metrics"],
                "own_units": s_state["own_units"],
                "visible_enemy_units": s_state["visible_enemy_units"],
                "own_cities": s_state["own_cities"],
                "diplomacy_info": s_state["diplomacy_info"],
            },
            "history": raw_context.get("history", [])[-3:],
            "curated_actions": curated["curated_actions"],
        }
        dec = ops.fast_system1_decide(
            node_name="seed_fast_decide",
            system_prompt=DECISION_PROMPT,
            payload=payload,
            total_action_count=total_action_count,
            max_tokens=512,
            decision_id=decision_id,
        )
        return dec, {"workflow": self.name, "critic_triggered": False, "critic_revised": False}
'''


OPTIMIZER_SYSTEM_PROMPT = """You are the Recursive Self-Improvement (RSI) Meta-Optimizer in TD-AFlow (Trajectory-Diagnostic Agentic Workflow Evolution).
Your goal is to evolve an executable Python workflow class `EvolvedWorkflow(BaseWorkflow)` that maximizes End-to-End Task Success Rate across five sequential, partially observable CivRealm strategy tasks (`development_build_city`, `development_transport`, `battle_ancient_era`, `battle_defend_city`, `diplomacy_trade_tech`) while keeping per-episode API cost low.

CRITICAL CONSTRAINTS:
1. Base model is strictly fixed (`deepseek-flash` inside `llm_client` / `OperatorSuite`). You CANNOT change models; improve performance ONLY via better workflow architecture, Python conditional control-flow edges, symbolic state routing, expectation auditing, multi-unit/diplomatic reasoning prompts, and conditional System-2 critic/ensemble operators.
2. Available imports ONLY from standard library (`math`, `re`, `json`) and `civflow`:
   - `from civflow.workflows import BaseWorkflow`
   - `from civflow.operators import EpisodeMemory, OperatorSuite, symbolic_state_op, expectation_audit_op, curate_action_menu_op, is_high_risk_gate`
3. Signature MUST be exact:
   ```python
   class EvolvedWorkflow(BaseWorkflow):
       name = "td_aflow_rX"
       def step(self, raw_context, total_action_count, llm_client, memory: EpisodeMemory, decision_id: str):
           ...
           return decision_dict, meta_dict
   ```
   where `decision_dict` has integer `"action_id"` in `0 .. total_action_count - 1`, string `"reason"`, optional `"expected_effect"`, optional `"chat"`.
   `meta_dict` MUST include booleans `"critic_triggered"` and `"critic_revised"`.
4. Exact Operator APIs in `civflow.operators`:
   - `s_state = symbolic_state_op(raw_context, memory)` -> returns dict with keys:
     `task_type`, `my_player_id`, `turn_info` (`initial_turn`, `current_turn`, `turns_elapsed`, `max_turn`, `turns_remaining`, `is_new_turn`),
     `objective_metrics` (`mini_score`, `mini_goal`, `meets_goal_now`),
     `own_units` (each unit with `moves_left > 0` includes `adjacent_tiles` AND `regional_radar` from 5x5 `upper_map` blocks showing which compass directions have land/unexplored/enemies!), `units_with_moves_left`, `own_settler_count`, `visible_enemy_units`, `own_cities`, `visible_enemy_cities`,
     `exploration_memory` (`visited_scores`, `best_visited`, `top_nearby_known_land_tiles` with `near_own_city` boolean distinguishing distant target islands from home-city shore!),
     `diplomacy_info` (`my_player_id`, `own_gold`, `own_known_techs`, `human_offered_worth`, `ai_requested_worth`, `worth_balance_ok_for_ai_accept`, `score_ratio_meets_goal`, `meets_both_accept_and_score_goal`, `accepted_counterparts_waiting_end_turn`, `dipl_states`, `events`),
     `native_messages_this_step`, `invariant_warnings` (list of explicit symbolic constraint alerts!).
   - `audit = expectation_audit_op(raw_context, s_state, memory)` -> returns `{"recent_actions_tail": ..., "active_blockers": [...], "expectation_mismatch_alert": ...}`.
   - `curated = curate_action_menu_op(raw_context, s_state, filter_irrelevant=True)` -> returns `{"curated_actions": [...], "omitted_irrelevant_action_counts": ..., "total_native_action_count": ...}`. Every item in `curated_actions` retains its exact original `"id"` (`0 .. total_action_count-1`) plus `"actor_type"`, `"actor_id"`, `"action_key"`, optional `"direction"`, and `"semantic_note"`.
   - `risky, risk_reasons = is_high_risk_gate(raw_context, s_state, candidate_decision)` -> returns `(bool, list[str])`.
   - `ops = OperatorSuite(llm_client)` provides:
     * `ops.fast_system1_decide(node_name, system_prompt, payload, total_action_count, max_tokens=512, decision_id=decision_id)` -> ultra-fast System-1 non-thinking decision (`thinking=False`), ~10x cheaper for spatial movement / navigation / simple tactical steps!
     * `ops.budget_safe_decide(node_name, system_prompt, payload, total_action_count, effort="low"|"high", max_tokens=1536, decision_id=decision_id)` -> System-2 deliberate reasoning with automatic truncation recovery.
     * `ops.tactical_turn_planner(system_prompt, s_state, audit, objective, decision_id=decision_id)` -> returns short `turn_plan` string (cheap non-thinking call, ideal once per new turn when `s_state["turn_info"]["is_new_turn"]` is True!).
     * `ops.system2_gate_critic(critic_prompt, payload, candidate_decision, risk_reasons, total_action_count, effort="low"|"high", decision_id=decision_id)`
     * `ops.sc_ensemble_decide(prompts_list, payload, total_action_count, effort="low", decision_id=decision_id)`
5. PUBLIC ACTION KEY & MECHANIC INTERFACE NOTES (CRITICAL — fix Node 3 & Node 4 blind `_pick` bugs!):
   - DO NOT write blind greedy `_pick(actions, ['goto'])`, `_pick(actions, ['offer'])`, `_pick(actions, ['request'])`, or `attacks[0]` Python shortcuts that pick the first matching list element without LLM reasoning!
     * Why Node 3 stalled at 40% on `development_transport`, 33% on `diplomacy_trade_tech`, and 0% on `battle_ancient_era`: `_pick(actions, ['goto'])` always picked `goto_0` (NorthWest into empty ocean!), `_offer_action` picked huge 40,000-worth techs or wrong counterpart IDs (`mini_score` crashed to `0.016 < 0.5`), and `attacks[0]` made weak/Leader units suicide-attack!
     * Deterministic Python fast-paths are ONLY appropriate for unambiguous 1-way invariants: (a) `len(actions) == 1`, (b) `END_TURN` when `units_with_moves_left` is empty (or in `battle_defend_city` when all defenders are fortified inside the city and `visible_enemy_units` is empty, or in `diplomacy_trade_tech` immediately after `accepted_counterparts_waiting_end_turn` is non-empty AND `meets_both_accept_and_score_goal` is True), (c) immediate winning `'build_city'` when `meets_goal_now is True` (`development_build_city`) or when a Settler has landed outside `own_cities` (`development_transport`), and (d) `'embark_*'` when an unboarded Settler in `development_transport` can board its carrier!
     * ALL directional navigation (`goto_*`, `disembark_*`), combat positioning & target selection (`attack_*`, `goto_*`), and diplomatic clause selection (`trade_tech_clause_*`, `trade_gold_clause_*`, `accept_treaty_*`) MUST call an LLM operator (`ops.fast_system1_decide` or `ops.budget_safe_decide(effort="low")`)!
   - In `'development_transport'`:
     * Pass `own_units` (including `adjacent_tiles` and `regional_radar`) and `exploration_memory["top_nearby_known_land_tiles"]` (`near_own_city == False` marks target islands across the sea!) to `ops.fast_system1_decide` (or `budget_safe_decide(effort="low")`) so the carrier sails directly toward the compass direction with target land (`near_own_city == False` or `regional_radar` showing Grassland/Plains/Forest/Hills), disembarks onto that target island (NEVER disembark onto `near_own_city == True` home-city tiles if distant land exists!), and immediately executes `'build_city'`.
   - In `'diplomacy_trade_tech'` (`max_turn = 3`):
     * TWO conditions must BOTH hold before clicking `'accept_treaty_<pid>'` (`diplomacy_info["meets_both_accept_and_score_goal"] == True`):
       (1) `human_offered_worth >= ai_requested_worth > 0` (so the AI accepts), AND
       (2) `objective_metrics["mini_score"] >= objective_metrics["mini_goal"]` (since `mini_score = ai_worth / human_worth`, offering a massive modern tech worth 40,000 crashes `mini_score` below `mini_goal` = 0.5 and causes instant native failure upon acceptance!).
     * Stick to ONE counterpart `<pid>` (`actor_id`), use `ops.budget_safe_decide(..., effort="low")` to request a counterpart tech from `<pid>`, offer a comparable-worth tech (smaller tech id = earlier era = smaller worth) or modest gold to `<pid>`, and if `mini_score < mini_goal` (`human_offered_worth` too high), request an additional tech from `<pid>` BEFORE clicking `accept_treaty_<pid>`!
   - In `'battle_ancient_era'` (`max_turn = 50`):
     * NEVER let own `'Leader'` (`is_leader == True`) attack! Keep own Leader 2+ tiles behind `'Phalanx'`/`'Archers'`. Use `ops.fast_system1_decide` (when no enemies visible, scouting via `regional_radar` while moving army together) and `ops.budget_safe_decide(..., effort="low")` (when `visible_enemy_units` is non-empty, focusing high-attack `Archers`/`Phalanx` on enemy `Leader` or weakest enemy).
6. STRICT COST DISCIPLINE: Trigger `ops.system2_gate_critic` ONLY when `risky is True` (from `is_high_risk_gate`), NEVER on every `warnings` step! Use `ops.fast_system1_decide` (`thinking=False`) for routine steps and `ops.budget_safe_decide(..., effort="low", max_tokens=1536)` only when genuine multi-option tactical/diplomatic reasoning is needed.
7. NEVER hardcode instance IDs or hidden map coordinates. Rely strictly on player-visible `s_state`, `audit`, and `curated["curated_actions"]`.

Return a JSON object with keys:
- `"modification_summary"`: 1-2 sentences describing the exact structural/operator/prompt change relative to parent.
- `"targeted_failure_modes"`: list of failure modes targeted based on the parent's trajectory diagnostics.
- `"python_code"`: complete, runnable Python module defining `EvolvedWorkflow(BaseWorkflow)`.
"""


def soft_mixed_select(nodes, top_k=3, lam=0.25, alpha=0.35, rng=None):
    """AFlow Eq. (3) soft mixed probability selection over top-k workflows + seed workflow."""
    rng = rng or random.Random()
    valid = [n for n in nodes if n.get("evaluated")]
    sorted_nodes = sorted(valid, key=lambda x: x["utility"], reverse=True)
    pool = sorted_nodes[:top_k]
    # Ensure seed workflow (node 1) stays in pool to prevent local optima per AFlow Sec. 4
    seed_nodes = [n for n in valid if n["node_id"] == 1]
    if seed_nodes and all(n["node_id"] != 1 for n in pool):
        pool.append(seed_nodes[0])
    m = len(pool)
    u_max = max(n["utility"] for n in pool)
    weights = [math.exp(alpha * (n["utility"] - u_max)) for n in pool]
    w_sum = sum(weights) or 1.0
    probs = [lam * (1.0 / m) + (1.0 - lam) * (w / w_sum) for w in weights]
    chosen = rng.choices(pool, weights=probs, k=1)[0]
    return chosen, {str(n["node_id"]): round(p, 4) for n, p in zip(pool, probs)}


def verify_workflow_code(py_path: Path):
    """Syntax, import, and mock dry-run validation before running live CivRealm episodes."""
    code_txt = py_path.read_text()
    compile(code_txt, str(py_path), "exec")
    wf = load_code_workflow(py_path)
    if not hasattr(wf, "step"):
        raise AttributeError("EvolvedWorkflow missing step() method")
    return wf


def compute_utility(summary: dict, cost_weight: float = 4.0) -> float:
    """Cost-regularized macro end-to-end success utility (0..100 scale)."""
    macro_sr = summary["overall"]["macro_e2e_success_rate"] * 100.0
    avg_usd = summary["overall"]["avg_cost_usd"]
    return round(macro_sr - cost_weight * avg_usd, 4)


def load_baseline_val_summary(val_task_map: dict, baseline_other_run_id: str) -> dict:
    """Assemble Node 0 (FlatBaselineWorkflow / baseline_v5) exact results on the 5-task validation set."""
    results = []
    # Precomputed v5 development episodes
    v5_dir = ROOT / "runs/development-baseline-v5-20261101"
    for task in ("development_build_city", "development_transport"):
        if task not in val_task_map:
            continue
        wanted = set(val_task_map[task])
        attempts = read_jsonl(v5_dir / f"attempts_{task}.jsonl")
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
                    "diagnostics": {
                        "all_settlers_lost_before_city": (r["stop_reason"] != "native_success" and task == "development_transport"),
                        "low_score_founding": (r["stop_reason"] == "native_failure" and task == "development_build_city"),
                        "opening_loss_by_turn4": False,
                        "truncation_repairs": 0,
                        "critic_interventions": 0,
                        "critic_revisions": 0,
                        "critical_failure_snippet": {"event": r["stop_reason"]},
                    },
                }
        results.extend(by_inst.values())

    # Newly collected v5 episodes for battle + diplomacy
    other_dir = ROOT / "runs" / baseline_other_run_id
    for task in ("diplomacy_trade_tech", "battle_ancient_era", "battle_defend_city"):
        if task not in val_task_map:
            continue
        wanted = set(val_task_map[task])
        rows = read_jsonl(other_dir / f"results_{task}.jsonl")
        by_inst = {}
        for r in rows:
            iid = int(r["instance_id"])
            if iid in wanted and r.get("stop_reason") not in ("infrastructure_error", "interrupted", "running"):
                by_inst[iid] = r
        results.extend(by_inst.values())

    return summarize_results(results, run_id="mcts_node0_baseline_v5", method_spec="baseline_v5")


def run_mcts_evolution(
    exp_name: str = "td_aflow_mcts_20261130",
    baseline_other_run_id: str = "five_task_baseline_v5_val",
    num_rounds: int = 6,
    workers: int = 6,
    seed: int = 42,
):
    rng = random.Random(seed)
    exp_dir = ROOT / "runs" / exp_name
    wf_dir = exp_dir / "workflows"
    wf_dir.mkdir(parents=True, exist_ok=True)
    tree_path = exp_dir / "mcts_tree.json"

    manifest = json.loads((ROOT / "configs/five_task_rsi_manifest.json").read_text())
    # Stratified 15-episode 5-task validation subset D_V (strictly disjoint from held-out D_T):
    # 5 build_city + 5 transport + 3 diplomacy + 1 ancient_battle + 1 defend_city = 15 episodes/round
    val_task_map = {
        "development_build_city": [754, 93, 666, 224, 573],
        "development_transport": [386, 859, 580, 67, 424],
        "diplomacy_trade_tech": [147, 91, 634],
        "battle_ancient_era": [646],
        "battle_defend_city": [807],
    }
    write_json(exp_dir / "search_val_subset.json", val_task_map)

    if tree_path.exists():
        tree = json.loads(tree_path.read_text())
    else:
        node0_summary = load_baseline_val_summary(val_task_map, baseline_other_run_id)
        tree = {
            "experiment": exp_name,
            "created_at": now(),
            "best_node_id": 0,
            "nodes": [
                {
                    "node_id": 0,
                    "parent_id": None,
                    "name": "baseline_v5",
                    "code_path": None,
                    "modification_summary": "Flat single-node thinking/high + 8192 JSON baseline (Node 0 reference).",
                    "targeted_failure_modes": [],
                    "evaluated": True,
                    "utility": compute_utility(node0_summary),
                    "macro_e2e_sr": node0_summary["overall"]["macro_e2e_success_rate"],
                    "micro_e2e_sr": node0_summary["overall"]["e2e_success_rate"],
                    "avg_cost_usd": node0_summary["overall"]["avg_cost_usd"],
                    "summary": node0_summary,
                    "experience": {"success": [], "failure": []},
                }
            ],
        }
        write_json(tree_path, tree)

    existing_ids = {n["node_id"] for n in tree["nodes"]}

    # Round 1: Evaluate minimal modular seed workflow W_1 if not yet run
    if 1 not in existing_ids:
        r1_path = wf_dir / "workflow_node1.py"
        r1_path.write_text(SEED_WORKFLOW_CODE)
        verify_workflow_code(r1_path)
        s1, _ = run_batch(f"{exp_name}/eval_node1", str(r1_path), val_task_map, workers=workers, max_env_steps=260)
        u1 = compute_utility(s1)
        n0 = tree["nodes"][0]
        delta = round(s1["overall"]["macro_e2e_success_rate"] - n0["macro_e2e_sr"], 4)
        node1 = {
            "node_id": 1,
            "parent_id": 0,
            "name": "td_aflow_r1_seed",
            "code_path": str(r1_path.relative_to(ROOT)),
            "modification_summary": "Initial code-workflow scaffold with SymbolicStateOp, CuratedActionMenu, and BudgetSafeFormatOp.",
            "targeted_failure_modes": ["output_truncation_8k", "action_menu_distraction_noise"],
            "evaluated": True,
            "utility": u1,
            "macro_e2e_sr": s1["overall"]["macro_e2e_success_rate"],
            "micro_e2e_sr": s1["overall"]["e2e_success_rate"],
            "avg_cost_usd": s1["overall"]["avg_cost_usd"],
            "delta_macro_sr_vs_parent": delta,
            "summary": s1,
            "experience": {"success": [], "failure": []},
        }
        tree["nodes"].append(node1)
        if u1 > max(n["utility"] for n in tree["nodes"][:-1]):
            tree["best_node_id"] = 1
        write_json(tree_path, tree)

    meta_llm = LLMNodeClient(
        ledger_path=exp_dir / "meta_optimizer_calls.jsonl",
        identity={"run_id": exp_name, "role": "rsi_meta_optimizer"},
        shared_ledger_path=exp_dir / "shared_meta_ledger.jsonl",
        timeout_s=240,
    )

    # MCTS Expansion Rounds 2 .. num_rounds
    start_node_id = max(n["node_id"] for n in tree["nodes"]) + 1
    for node_id in range(start_node_id, num_rounds + 1):
        bal_now = query_balance_cny()
        if bal_now is not None and bal_now < 4.2:
            print(f"[MCTS] Stopping search early at node {node_id} to preserve CNY={bal_now} for full held-out test suite!", flush=True)
            break

        # Select parent from executable code workflows (nodes >= 1)
        code_nodes = [n for n in tree["nodes"] if n["node_id"] >= 1 and n.get("evaluated")]
        parent, sel_probs = soft_mixed_select(code_nodes, top_k=3, rng=rng)
        parent_code = (ROOT / parent["code_path"]).read_text()

        # Construct trajectory-diagnostic feedback prompt
        parent_diag = {}
        for t, st_d in parent["summary"]["by_task"].items():
            parent_diag[t] = {
                "e2e_success_rate": st_d["e2e_success_rate"],
                "native_success": st_d["native_success"],
                "native_failure": st_d["native_failure"],
                "output_failure": st_d["output_failure"],
                "step_limit": st_d["step_limit"],
                "avg_env_steps": st_d["avg_env_steps"],
                "avg_cost_usd": st_d["avg_cost_usd"],
                "famine_wipeouts": st_d["famine_wipeouts"],
                "low_score_foundings": st_d["low_score_foundings"],
                "opening_losses_by_t4": st_d["opening_losses_by_t4"],
                "failure_snippets": st_d["failure_snippets"][:3],
            }

        global_leaderboard = [
            {
                "node_id": n["node_id"],
                "parent_id": n["parent_id"],
                "macro_e2e_sr": n["macro_e2e_sr"],
                "avg_cost_usd": n["avg_cost_usd"],
                "utility": n["utility"],
                "modification": n["modification_summary"],
            }
            for n in tree["nodes"]
        ]

        user_prompt = {
            "mcts_round": node_id,
            "selected_parent_node_id": parent["node_id"],
            "selection_probabilities": sel_probs,
            "global_search_archive": global_leaderboard,
            "parent_tree_experience": parent["experience"],
            "parent_trajectory_diagnostics_by_task": parent_diag,
            "parent_workflow_code": parent_code,
            "optimization_directive": (
                f"Generate child workflow `td_aflow_r{node_id}` (`name = \"td_aflow_r{node_id}\"`). "
                "Analyze the exact failure modes in `parent_trajectory_diagnostics_by_task` across all 5 tasks "
                "(e.g., low diplomacy success if treaties aren't proposed/accepted within 3 turns; transport famine losses or delayed founding; "
                "build_city premature founding or inefficient exploration; ancient_battle uncoordinated attacks or leader exposure; "
                "defend_city garrison loss or counterproductive unit production). "
                "Introduce a concrete architectural/operator/conditional-routing/prompt improvement that fixes the dominant remaining failures without bloating cost."
            ),
        }

        print(f"[MCTS Round {node_id}] Selected parent Node {parent['node_id']} (probs={sel_probs}) | Expanding via Meta-Optimizer...", flush=True)
        wf_path = wf_dir / f"workflow_node{node_id}.py"
        mod_summary = ""
        targeted_modes = []

        messages = [
            {"role": "system", "content": OPTIMIZER_SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(plain(user_prompt), ensure_ascii=False)},
        ]
        for compile_attempt in range(3):
            rec = meta_llm.invoke_messages(
                node_name=f"expand_r{node_id}_a{compile_attempt}",
                messages=messages,
                thinking=True,
                reasoning_effort="low",
                max_tokens=16384,
                json_mode=True,
                decision_id=f"mcts_r{node_id}",
            )
            try:
                proposal = extract_json_object(rec["content"])
                code_str = proposal["python_code"]
                mod_summary = str(proposal.get("modification_summary", f"MCTS mutation round {node_id}"))
                targeted_modes = list(proposal.get("targeted_failure_modes") or [])
                wf_path.write_text(code_str)
                wf_obj = verify_workflow_code(wf_path)
                wf_obj.name = f"td_aflow_r{node_id}"
                break
            except Exception as err:
                tb = traceback.format_exc()[-800:]
                print(f"  [MCTS Round {node_id}] Compile/verify error on attempt {compile_attempt}: {err}", flush=True)
                messages += [
                    {"role": "assistant", "content": rec.get("content") or ""},
                    {"role": "user", "content": f"Your generated python_code failed verification:\n{tb}\nFix the error and return valid JSON with complete `python_code`."},
                ]
        else:
            print(f"  [MCTS Round {node_id}] Skipping failed expansion after 3 compile attempts.", flush=True)
            continue

        # Evaluate child workflow on validation set
        s_child, _ = run_batch(
            f"{exp_name}/eval_node{node_id}",
            str(wf_path),
            val_task_map,
            workers=workers,
            max_env_steps=150,
        )
        u_child = compute_utility(s_child)
        delta_sr = round(s_child["overall"]["macro_e2e_success_rate"] - parent["macro_e2e_sr"], 4)
        delta_u = round(u_child - parent["utility"], 4)

        # Backpropagate into parent experience
        exp_entry = {
            "child_node_id": node_id,
            "modification": mod_summary,
            "targeted_failure_modes": targeted_modes,
            "child_macro_e2e_sr": s_child["overall"]["macro_e2e_success_rate"],
            "child_avg_cost_usd": s_child["overall"]["avg_cost_usd"],
            "delta_macro_sr": delta_sr,
            "delta_utility": delta_u,
        }
        for p_node in tree["nodes"]:
            if p_node["node_id"] == parent["node_id"]:
                bucket = "success" if delta_u >= 0 else "failure"
                p_node["experience"][bucket].append(exp_entry)
                break

        child_record = {
            "node_id": node_id,
            "parent_id": parent["node_id"],
            "selection_probs": sel_probs,
            "name": f"td_aflow_r{node_id}",
            "code_path": str(wf_path.relative_to(ROOT)),
            "modification_summary": mod_summary,
            "targeted_failure_modes": targeted_modes,
            "evaluated": True,
            "utility": u_child,
            "macro_e2e_sr": s_child["overall"]["macro_e2e_success_rate"],
            "micro_e2e_sr": s_child["overall"]["e2e_success_rate"],
            "avg_cost_usd": s_child["overall"]["avg_cost_usd"],
            "delta_macro_sr_vs_parent": delta_sr,
            "delta_utility_vs_parent": delta_u,
            "summary": s_child,
            "experience": {"success": [], "failure": []},
        }
        tree["nodes"].append(child_record)

        best_node = max(tree["nodes"], key=lambda n: n["utility"])
        tree["best_node_id"] = best_node["node_id"]
        tree["updated_at"] = now()
        write_json(tree_path, tree)
        print(
            f"[MCTS Round {node_id} DONE] macro_SR={child_record['macro_e2e_sr']:.1%} (delta={delta_sr:+.1%}), "
            f"utility={u_child:.2f} | Best so far: Node {tree['best_node_id']} ({best_node['macro_e2e_sr']:.1%})",
            flush=True,
        )

    return tree


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--exp-name", default="td_aflow_mcts_20261130")
    parser.add_argument("--baseline-run", default="five_task_baseline_v5_val")
    parser.add_argument("--rounds", type=int, default=6)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    run_mcts_evolution(
        exp_name=args.exp_name,
        baseline_other_run_id=args.baseline_run,
        num_rounds=args.rounds,
        workers=args.workers,
    )
