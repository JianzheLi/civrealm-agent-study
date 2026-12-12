"""Probe all five CivRealm tasks on msfm (zero LLM API calls) to verify native rules and schemas."""
import json
from pathlib import Path
from civstudy.common import ROOT, now, plain, write_json
from civstudy.env import action_menu, language_state, make_env, snapshot

ALL_FIVE_TASKS = [
    "development_build_city",
    "development_transport",
    "battle_ancient_era",
    "battle_defend_city",
    "diplomacy_trade_tech",
]


def main():
    out_dir = ROOT / "runs/preflight/five_task_probe_20261130"
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = {}
    for idx, task in enumerate(ALL_FIVE_TASKS):
        instance = 0
        seed = 20261130 + idx
        task_dir = out_dir / task
        task_dir.mkdir(parents=True, exist_ok=True)
        env, obs, info = make_env(task, instance, seed, task_dir)
        try:
            native, menu = action_menu(info)
            lstate = language_state(env, obs, info)
            snap = snapshot(env, obs, info, include_messages=True)
            actor_counts = {}
            sample_by_actor = {}
            for entry in menu:
                at = entry.get("actor_type") or "END_TURN"
                actor_counts[at] = actor_counts.get(at, 0) + 1
                sample_by_actor.setdefault(at, [])
                if len(sample_by_actor[at]) < 8:
                    sample_by_actor[at].append(entry)
            my_pid = snap["player_id"]
            own_u = [u for u in obs.get("unit", {}).values() if u.get("owner") == my_pid]
            enemy_u = [u for u in obs.get("unit", {}).values() if u.get("owner") != my_pid]
            own_c = [c for c in obs.get("city", {}).values() if c.get("owner") == my_pid]
            enemy_c = [c for c in obs.get("city", {}).values() if c.get("owner") != my_pid]
            task_info = {
                "checked_at": now(),
                "task": task,
                "instance_id": instance,
                "my_player_id": my_pid,
                "initial_turn": info.get("turn"),
                "minitask_metrics": plain(info.get("minitask", {})),
                "mini_game_messages": plain(info.get("mini_game_messages", [])),
                "own_unit_count": len(own_u),
                "visible_enemy_unit_count": len(enemy_u),
                "own_unit_types": sorted({u.get("type_rule_name", "?") for u in own_u}),
                "own_city_count": len(own_c),
                "visible_enemy_city_count": len(enemy_c),
                "dipl_keys": plain(obs.get("dipl", {})),
                "actor_counts": actor_counts,
                "sample_actions_by_actor": sample_by_actor,
            }
            write_json(task_dir / "probe_summary.json", task_info)
            write_json(task_dir / "initial_snapshot.json", snap)
            write_json(task_dir / "language_state_sample.json", {
                "language_view": lstate.get("language_view"),
                "own_unit_transport": lstate.get("own_unit_transport"),
            })
            summary[task] = task_info
            print(json.dumps({
                "task": task,
                "turn": task_info["initial_turn"],
                "metrics": task_info["minitask_metrics"],
                "own_units": task_info["own_unit_count"],
                "own_types": task_info["own_unit_types"],
                "enemy_units": task_info["visible_enemy_unit_count"],
                "own_cities": task_info["own_city_count"],
                "actor_counts": actor_counts,
            }, ensure_ascii=False), flush=True)
        finally:
            env.close()
    write_json(out_dir / "all_five_summary.json", summary)


if __name__ == "__main__":
    main()
