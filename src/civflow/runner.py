"""Parallel episode evaluator and trajectory-level diagnostic extractor for TD-AFlow."""
import argparse
import concurrent.futures
import json
import os
import time
from pathlib import Path
from civstudy.common import ROOT, append_json, now, plain, read_jsonl, write_json
from civstudy.env import action_menu, changes, language_state, make_env, native_status, snapshot
from civflow.llm import LLMNodeClient, query_balance_cny
from civflow.workflows import (
    BaseWorkflow,
    FlatBaselineWorkflow,
    FormatGuardAblationWorkflow,
    OutputFailure,
    StaticMASWorkflow,
    load_code_workflow,
)

INFRA_STOPS = {"infrastructure_error", "interrupted", "running"}


def build_workflow(method_spec: str) -> BaseWorkflow:
    if method_spec == "baseline_v5":
        return FlatBaselineWorkflow(max_tokens=8192, name="baseline_v5")
    if method_spec == "baseline_32k":
        return FlatBaselineWorkflow(max_tokens=32768, name="baseline_32k")
    if method_spec == "ablation_format_only":
        return FormatGuardAblationWorkflow()
    if method_spec == "handcrafted_static_mas":
        return StaticMASWorkflow()
    if method_spec.endswith(".py") or "/" in method_spec:
        p = Path(method_spec)
        if not p.is_absolute():
            p = ROOT / p
        return load_code_workflow(p, workflow_name=p.stem)
    raise ValueError(f"Unknown workflow spec: {method_spec}")


def evaluate_single_episode(
    run_id: str,
    method_spec: str,
    task: str,
    instance: int,
    attempt_number: int,
    run_dir: Path,
    max_env_steps: int = 400,
):
    wf = build_workflow(method_spec)
    episode_id = f"{task}-normal-{instance}"
    attempt_id = f"{episode_id}-attempt{attempt_number}"
    folder = run_dir / "episodes" / episode_id / f"attempt{attempt_number}"
    folder.mkdir(parents=True, exist_ok=True)
    identity = dict(run_id=run_id, method=wf.name, episode_id=episode_id, attempt_id=attempt_id)
    game_seed = 20261101 + int(instance)

    result = dict(
        identity,
        task_type=task,
        difficulty="normal",
        instance_id=int(instance),
        game_seed=game_seed,
        started_at=now(),
        stop_reason="running",
        success=False,
        env_steps=0,
        end_turn_actions=0,
        chat_messages=0,
        initial_turn=None,
        final_turn=None,
        game_turns_elapsed=0,
        native_game_status=None,
        native_player_status=None,
        mini_score=None,
        mini_goal=None,
        native_turn_limit=None,
        trace_path=str(folder),
    )
    write_json(folder / "result.json", result)

    started = time.monotonic()
    history = []
    env = llm_client = None
    obs, info = {}, {}
    phase = "initialization"

    # Process diagnostic counters
    diag = {
        "famine_occurred": False,
        "all_settlers_lost_before_city": False,
        "low_score_founding": False,
        "pop_block_warning": False,
        "opening_loss_by_turn4": False,
        "all_attackers_lost": False,
        "dipl_clauses_added": 0,
        "dipl_treaties_accepted": 0,
        "truncation_repairs": 0,
        "critic_interventions": 0,
        "critic_revisions": 0,
        "critical_failure_snippet": None,
    }

    try:
        time.sleep((int(instance) % 6) * 0.4)
        env, obs, info = make_env(task, int(instance), game_seed, folder)
        if not info:
            raise RuntimeError("Empty reset information")
        result["initial_turn"] = info.get("turn")
        init_snap = snapshot(env, obs, info, include_messages=True)
        my_pid = init_snap["player_id"]
        init_own_cities = sum(1 for c in (obs.get("city") or {}).values() if isinstance(c, dict) and c.get("owner") == my_pid)
        had_settlers = any(
            isinstance(u, dict) and u.get("owner") == my_pid and u.get("type_rule_name") == "Settlers"
            for u in (obs.get("unit") or {}).values()
        )
        write_json(folder / "initial_summary.json", {
            "turn": init_snap["turn"],
            "player_id": my_pid,
            "task_metrics": init_snap["task_metrics"],
            "own_unit_transport": init_snap["own_unit_transport"],
        })

        message_cursor = 0
        task_specs = json.loads((ROOT / "configs/five_tasks.json").read_text())
        spec = task_specs[task]
        llm_client = LLMNodeClient(
            ledger_path=folder / "api_calls.jsonl",
            identity=identity,
            shared_ledger_path=run_dir / "shared_api_ledger.jsonl",
            cache_aligned=(os.environ.get("CIVFLOW_CACHE_ALIGNED", "1") != "0"),
        )
        memory = wf.reset_episode()

        for index in range(max_env_steps):
            native, menu = action_menu(info)
            decision_id = f"{attempt_id}-d{index:04d}"
            before = snapshot(env, obs, info)
            messages_all = env.unwrapped.civ_controller.messages
            msgs_before = list(messages_all[message_cursor:])
            message_cursor = len(messages_all)

            context = {
                "step_index": index,
                "task_type": task,
                "current_turn": info.get("turn"),
                "objective_and_rules": spec["objective"],
                "state": language_state(env, obs, info),
                "task_metrics": info.get("minitask", {}),
                "events": info.get("mini_game_messages", []),
                "legal_actions": menu,
                "native_messages": msgs_before,
                "communication_actions": plain(info.get("available_actions", {}).get("player", {})),
                "history": history[-4:],
                "resource_context": {
                    "remaining_env_steps": max_env_steps - index,
                    "api_calls_so_far": len(llm_client.calls),
                    "elapsed_s": round(time.monotonic() - started, 2),
                },
            }

            phase = "api"
            llm_client.episode_memory = memory
            llm_client.raw_context = context
            decision, wf_meta = wf.step(context, len(native), llm_client, memory, decision_id)
            if decision.get("repaired_from_truncation") or (wf_meta or {}).get("repaired"):
                diag["truncation_repairs"] += 1
            if (wf_meta or {}).get("critic_triggered"):
                diag["critic_interventions"] += 1
            if (wf_meta or {}).get("critic_revised"):
                diag["critic_revisions"] += 1

            action_id = decision["action_id"]
            action = native[action_id]
            chosen_entry = menu[action_id]
            akey = str(chosen_entry.get("action_key", ""))

            if chosen_entry.get("actor_type") == "dipl":
                if "clause" in akey:
                    diag["dipl_clauses_added"] += 1
                elif "accept_treaty" in akey:
                    diag["dipl_treaties_accepted"] += 1

            phase = "execution"
            chat = decision.get("chat")
            if chat:
                env.unwrapped.civ_controller.ws_client.send_message(str(chat))
                result["chat_messages"] += 1

            result["env_steps"] += 1
            if action is None:
                result["end_turn_actions"] += 1

            next_obs, reward, terminated, truncated, next_info = env.step(action)
            if not next_info:
                raise RuntimeError("Empty environment feedback")
            obs, info = next_obs, next_info
            after = snapshot(env, obs, info)
            st_changes = changes(before, after)

            messages_all = env.unwrapped.civ_controller.messages
            msgs_after = list(messages_all[message_cursor:])
            message_cursor = len(messages_all)

            for m_txt in msgs_before + msgs_after:
                low = str(m_txt).lower()
                if "famine" in low:
                    diag["famine_occurred"] = True
                if "population cost" in low or "can't build" in low:
                    diag["pop_block_warning"] = True

            # Check settler wipeout before new city
            if obs:
                cur_own_cities = sum(1 for c in (obs.get("city") or {}).values() if isinstance(c, dict) and c.get("owner") == my_pid)
                cur_settlers = sum(
                    1 for u in (obs.get("unit") or {}).values()
                    if isinstance(u, dict) and u.get("owner") == my_pid and u.get("type_rule_name") == "Settlers"
                )
                if had_settlers and cur_settlers == 0 and cur_own_cities <= init_own_cities:
                    if not diag["all_settlers_lost_before_city"]:
                        diag["all_settlers_lost_before_city"] = True
                        diag["critical_failure_snippet"] = {
                            "step": index,
                            "turn": info.get("turn"),
                            "event": "all_settlers_lost",
                            "last_action": akey,
                            "reason": decision.get("reason"),
                            "messages": msgs_after[-3:],
                        }
                if task == "battle_ancient_era":
                    cur_attackers = sum(
                        1 for u in (obs.get("unit") or {}).values()
                        if isinstance(u, dict) and u.get("owner") == my_pid
                        and (u.get("type_attack_strength") or 0) > 0
                        and "leader" not in str(u.get("type_rule_name", "")).lower()
                    )
                    if cur_attackers == 0:
                        diag["all_attackers_lost"] = True

            step_rec = {
                "step": index,
                "turn_before": before.get("turn"),
                "turn_after": after.get("turn"),
                "chosen_action": chosen_entry,
                "decision": decision,
                "workflow_meta": wf_meta,
                "reward": reward,
                "before_metrics": before["task_metrics"],
                "after_metrics": after["task_metrics"],
                "state_changes": st_changes,
                "native_messages_after": msgs_after,
            }
            append_json(folder / "steps.jsonl", step_rec)

            history.append({
                "native_action": plain(action),
                "reason": decision.get("reason", ""),
                "expected_effect": decision.get("expected_effect", ""),
                "before_metrics": before["task_metrics"],
                "after_metrics": after["task_metrics"],
                "state_changes": st_changes,
                "turn": info.get("turn"),
                "native_messages": msgs_after,
            })

            if terminated or info.get("minitask", {}).get("status") == 1:
                status = native_status(info)["native_player_status"]
                result["stop_reason"] = (
                    "native_success" if status == 1 else "native_failure" if status == 0 else "native_terminal_unknown"
                )
                if result["stop_reason"] == "native_failure":
                    if task == "development_build_city" and akey == "build_city":
                        diag["low_score_founding"] = True
                    t_el = (info.get("turn") or 0) - (result["initial_turn"] or 0)
                    if task == "battle_defend_city" and t_el <= 4:
                        diag["opening_loss_by_turn4"] = True
                    if diag["critical_failure_snippet"] is None:
                        diag["critical_failure_snippet"] = {
                            "step": index,
                            "turn": info.get("turn"),
                            "event": "terminal_native_failure",
                            "last_action": akey,
                            "reason": decision.get("reason"),
                            "before_metrics": before["task_metrics"],
                            "after_metrics": after["task_metrics"],
                            "messages": msgs_after[-3:],
                        }
                break
            if truncated:
                result["stop_reason"] = "infrastructure_error"
                result["error_type"] = "native_truncation_without_task_verdict"
                break
        else:
            result["stop_reason"] = "step_limit"

    except OutputFailure as err:
        result.update(stop_reason="output_failure", error_type="OutputFailure", error_msg=str(err))
        if diag["critical_failure_snippet"] is None:
            diag["critical_failure_snippet"] = {
                "step": len(history),
                "turn": info.get("turn") if info else None,
                "event": "output_truncation_or_schema_failure",
                "error": str(err),
            }
    except KeyboardInterrupt:
        result.update(stop_reason="interrupted", error_type="KeyboardInterrupt")
    except Exception as err:
        rejected = phase == "execution" and "Bad command" in str(err)
        result.update(
            stop_reason="execution_failure" if rejected else "infrastructure_error",
            error_type=type(err).__name__,
            error_phase=phase,
            error_msg=str(err)[:300],
        )
    finally:
        result.update(native_status(info))
        result["success"] = result["native_player_status"] == 1
        result["final_turn"] = info.get("turn")
        if result["initial_turn"] is not None and result["final_turn"] is not None:
            result["game_turns_elapsed"] = result["final_turn"] - result["initial_turn"]
        if env is not None:
            try:
                env.close()
            except Exception as err:
                result["close_error"] = type(err).__name__

        calls = llm_client.calls if llm_client is not None else []
        p_tok_sum = sum((c.get("usage") or {}).get("prompt_tokens") or 0 for c in calls)
        c_tok_sum = sum(
            c.get("cache_hit_tokens")
            if c.get("cache_hit_tokens") is not None
            else ((c.get("usage") or {}).get("prompt_cache_hit_tokens") or ((c.get("usage") or {}).get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
            for c in calls
        )
        result.update(
            api_calls_total=len(calls),
            api_latency_s=round(sum(c.get("latency_s", 0.0) for c in calls), 3),
            cost_usd=round(sum(c.get("cost_usd", 0.0) for c in calls), 6),
            prompt_tokens=p_tok_sum,
            completion_tokens=sum((c.get("usage") or {}).get("completion_tokens") or 0 for c in calls),
            cached_tokens=c_tok_sum,
            cache_hit_rate=round(c_tok_sum / p_tok_sum, 4) if p_tok_sum > 0 else 0.0,
            reasoning_tokens=sum(
                (((c.get("usage") or {}).get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
                for c in calls
            ),
            actual_models=sorted({c["actual_model"] for c in calls if c.get("actual_model")}),
            diagnostics=diag,
            duration_s=round(time.monotonic() - started, 3),
            ended_at=now(),
        )
        write_json(folder / "result.json", result)
        append_json(run_dir / f"results_{task}.jsonl", result)
    return result


def _worker_job(args_tuple):
    run_id, method_spec, task, instance, run_dir_str, max_env_steps = args_tuple
    run_dir = Path(run_dir_str)
    ep_dir = run_dir / "episodes" / f"{task}-normal-{instance}"
    prev_paths = sorted(ep_dir.glob("attempt*/result.json"))
    prev = [json.loads(p.read_text()) for p in prev_paths]
    for r in prev:
        if r.get("stop_reason") not in INFRA_STOPS and r.get("ended_at"):
            return r
    for attempt in range(len(prev), len(prev) + 2):
        res = evaluate_single_episode(run_id, method_spec, task, instance, attempt, run_dir, max_env_steps=max_env_steps)
        if res["stop_reason"] not in INFRA_STOPS:
            return res
        time.sleep(2)
    return res


def run_batch(
    run_id: str,
    method_spec: str,
    task_instances: dict,
    workers: int = 6,
    max_env_steps: int = 400,
):
    """Evaluate a workflow across {task: [instance_ids]} in parallel using ProcessPoolExecutor."""
    run_dir = ROOT / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    jobs = []
    for task, id_list in task_instances.items():
        for inst in id_list:
            jobs.append((run_id, method_spec, task, int(inst), str(run_dir), max_env_steps))

    results = []
    bal_before = query_balance_cny()
    print(f"[run_batch] Starting {run_id} ({method_spec}) | {len(jobs)} episodes | workers={workers} | CNY_before={bal_before}", flush=True)
    t0 = time.monotonic()
    with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(_worker_job, j) for j in jobs]
        for idx, fut in enumerate(concurrent.futures.as_completed(futs), 1):
            r = fut.result()
            results.append(r)
            if idx % 5 == 0 or idx == len(jobs):
                succ_so_far = sum(1 for x in results if x.get("success"))
                cost_so_far = sum(x.get("cost_usd", 0.0) for x in results)
                print(
                    f"  [{run_id}] {idx}/{len(jobs)} done | succ={succ_so_far}/{idx} ({succ_so_far/idx:.1%}) | "
                    f"last={r['episode_id']}:{r['stop_reason']} ({r['env_steps']} steps, ${r['cost_usd']:.4f}) | cum_usd=${cost_so_far:.3f}",
                    flush=True,
                )
    bal_after = query_balance_cny()
    summary = summarize_results(results, run_id=run_id, method_spec=method_spec, wall_s=time.monotonic() - t0,
                                balance_before_cny=bal_before, balance_after_cny=bal_after)
    write_json(run_dir / "batch_summary.json", summary)
    print(f"[run_batch] Completed {run_id} | overall_e2e={summary['overall']['e2e_success_rate']:.1%} | CNY_after={bal_after}", flush=True)
    return summary, results


def summarize_results(results, run_id="", method_spec="", wall_s=0.0, balance_before_cny=None, balance_after_cny=None):
    by_task = {}
    for r in results:
        by_task.setdefault(r["task_type"], []).append(r)

    task_stats = {}
    for task, rows in sorted(by_task.items()):
        n = len(rows)
        succ = sum(1 for r in rows if r.get("success"))
        nfail = sum(1 for r in rows if r.get("stop_reason") == "native_failure")
        ofail = sum(1 for r in rows if r.get("stop_reason") == "output_failure")
        step_lim = sum(1 for r in rows if r.get("stop_reason") == "step_limit")
        infra = sum(1 for r in rows if r.get("stop_reason") in INFRA_STOPS)
        native_fin = succ + nfail
        task_stats[task] = {
            "n": n,
            "native_success": succ,
            "native_failure": nfail,
            "output_failure": ofail,
            "step_limit": step_lim,
            "infrastructure_error": infra,
            "e2e_success_rate": round(succ / n, 4) if n else 0.0,
            "cleaned_native_success_rate": round(succ / native_fin, 4) if native_fin else 0.0,
            "avg_env_steps": round(sum(r.get("env_steps", 0) for r in rows) / n, 2) if n else 0.0,
            "avg_api_calls": round(sum(r.get("api_calls_total", 0) for r in rows) / n, 2) if n else 0.0,
            "total_cost_usd": round(sum(r.get("cost_usd", 0.0) for r in rows), 5),
            "avg_cost_usd": round(sum(r.get("cost_usd", 0.0) for r in rows) / n, 5) if n else 0.0,
            "famine_wipeouts": sum(1 for r in rows if (r.get("diagnostics") or {}).get("all_settlers_lost_before_city")),
            "low_score_foundings": sum(1 for r in rows if (r.get("diagnostics") or {}).get("low_score_founding")),
            "opening_losses_by_t4": sum(1 for r in rows if (r.get("diagnostics") or {}).get("opening_loss_by_turn4")),
            "truncation_repairs": sum((r.get("diagnostics") or {}).get("truncation_repairs", 0) for r in rows),
            "critic_interventions": sum((r.get("diagnostics") or {}).get("critic_interventions", 0) for r in rows),
            "critic_revisions": sum((r.get("diagnostics") or {}).get("critic_revisions", 0) for r in rows),
            "failure_snippets": [
                dict(episode_id=r["episode_id"], stop_reason=r["stop_reason"], snippet=(r.get("diagnostics") or {}).get("critical_failure_snippet"))
                for r in rows if not r.get("success")
            ][:5],
        }

    total_n = len(results)
    total_succ = sum(1 for r in results if r.get("success"))
    total_cost = sum(r.get("cost_usd", 0.0) for r in results)
    macro_sr = sum(v["e2e_success_rate"] for v in task_stats.values()) / len(task_stats) if task_stats else 0.0
    return {
        "run_id": run_id,
        "method_spec": method_spec,
        "wall_time_s": round(wall_s, 2),
        "balance_before_cny": balance_before_cny,
        "balance_after_cny": balance_after_cny,
        "cny_spent_observed": round(balance_before_cny - balance_after_cny, 2) if (balance_before_cny is not None and balance_after_cny is not None) else None,
        "overall": {
            "total_episodes": total_n,
            "total_success": total_succ,
            "e2e_success_rate": round(total_succ / total_n, 4) if total_n else 0.0,
            "macro_e2e_success_rate": round(macro_sr, 4),
            "total_cost_usd": round(total_cost, 5),
            "avg_cost_usd": round(total_cost / total_n, 5) if total_n else 0.0,
        },
        "by_task": task_stats,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--method", required=True)
    parser.add_argument("--split", choices=["val", "test", "cases"], default="val")
    parser.add_argument("--tasks", nargs="+", default=None)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--max-env-steps", type=int, default=300)
    args = parser.parse_args()

    manifest = json.loads((ROOT / "configs/five_task_rsi_manifest.json").read_text())
    selected_tasks = args.tasks or list(manifest.keys())
    key_name = "val_ids" if args.split == "val" else "test_ids" if args.split == "test" else "case_study_ids"
    task_map = {t: manifest[t][key_name] for t in selected_tasks if manifest[t].get(key_name)}
    run_batch(args.run_id, args.method, task_map, workers=args.workers, max_env_steps=args.max_env_steps)
