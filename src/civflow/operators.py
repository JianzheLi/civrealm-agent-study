"""Composable neuro-symbolic and LLM operators for TD-AFlow sequential workflows."""
from dataclasses import dataclass, field
import json
import re
from civstudy.common import plain
from civflow.llm import extract_json_object, validate_action_decision


UNIVERSAL_CIVREALM_SYSTEM_PREFIX = (
    "You are an expert sequential decision-making agent playing Freeciv minitasks in CivRealm using strictly "
    "player-visible observations. At every step you receive either an initial episode briefing or an incremental "
    "step update along with the current curated legal action menu.\n"
    "GLOBAL OUTPUT SCHEMA CONTRACT:\n"
    "1. Return ONLY one valid JSON object: {\"action_id\": <integer>, \"reason\": \"<concise 1-sentence tactical rationale>\", "
    "\"expected_effect\": \"<expected observable state change>\"} (plus optional \"chat\": \"<plain text>\" in diplomacy).\n"
    "2. 'action_id' MUST be the exact integer 'id' field from 'curated_actions' (NEVER output an action_key string like 'goto_0').\n"
    "UNIVERSAL FREECIV & CIVREALM INVARIANTS:\n"
    "- Terrain & City Founding: Tile candidate evaluation 'mini_score' depends on geographic resource yields, NOT worker "
    "terrain edits (build_road, mine, irrigation, plant, cultivate never increase build_city mini_score). Never execute "
    "build_city while mini_score < mini_goal if turns_remaining > 1; execute build_city immediately once meets_goal_now is true.\n"
    "- Famine & Size-1 Population Lock: A city with surplus_food < 0 and food_stock + surplus_food < 0 disbands supported "
    "Settlers at END_TURN. A size=1 city can NEVER complete producing Settlers. In naval transport, evacuate/embark Settlers "
    "promptly, sail toward distant islands (near_own_city == false), use directional disembark_* onto target shore (never "
    "unit_unload/deboard back into the starting city), and build_city immediately after landing.\n"
    "- Bilateral Diplomacy Window: A treaty succeeds ONLY when BOTH (a) human_offered_worth >= ai_requested_worth > 0 (so AI "
    "accepts) AND (b) mini_score = ai_requested_worth / human_offered_worth >= mini_goal (fairness floor). Never click "
    "accept_treaty when mini_score < mini_goal; instead remove overpaid high-era clauses or request another tech from the "
    "same counterpart. Click accept_treaty at most once per clause state, then END_TURN.\n"
    "- Tactical Combat & Garrison Safety: In Ancient Battle, NEVER attack with your own Leader; keep your Leader screened "
    "behind Phalanx/Archers and focus-fire enemy units/Leader. In Defend City, never leave your city with 0 garrison defenders.\n"
    "- Risk-Gate Self-Correction: Whenever a follow-up RISK GATE REVIEW message flags a hazard in your proposed action_id, "
    "carefully verify the cited invariant and output a safe revised JSON decision immediately."
)


DIRECTION_DELTAS = {
    "NorthWest": (-1, -1),
    "North": (0, -1),
    "NorthEast": (1, -1),
    "West": (-1, 0),
    "East": (1, 0),
    "SouthWest": (-1, 1),
    "South": (0, 1),
    "SouthEast": (1, 1),
}


@dataclass
class EpisodeMemory:
    initial_turn: int = None
    prev_turn: int = None
    visited_scores: dict = field(default_factory=dict)
    best_visited: dict = field(default_factory=dict)
    active_blockers: list = field(default_factory=list)
    last_expectation: dict = field(default_factory=dict)
    turn_plan: str = ""
    proposed_clauses: list = field(default_factory=list)
    step_count: int = 0
    same_turn_steps: int = 0
    same_turn_action_keys: list = field(default_factory=list)
    city_prod_switched_turn: set = field(default_factory=set)
    treaty_accepted_since_last_clause: set = field(default_factory=set)
    # Prefix-cache session state (append-only multi-turn delta protocol)
    pinned_task_prompt: str = ""
    session_messages: list = field(default_factory=list)
    last_llm_turn_seen: int = None
    last_logged_step: int = -1
    last_decision_id: str = ""
    known_action_notes: dict = field(default_factory=dict)


def _chebyshev(x1, y1, x2, y2):
    if None in (x1, y1, x2, y2):
        return 999
    return max(abs(int(x1) - int(x2)), abs(int(y1) - int(y2)))


def symbolic_state_op(raw_context, memory: EpisodeMemory):
    """Deterministic symbolic state distillation from player-visible observations only."""
    task = raw_context["task_type"]
    st = raw_context.get("state", {})
    metrics = raw_context.get("task_metrics", {})
    lview = st.get("language_view", {}) if isinstance(st.get("language_view"), dict) else {}
    transport_map = st.get("own_unit_transport", {}) or {}

    # Identify own player_id
    my_pid = 0
    for pid_str, pdata in (st.get("player") or {}).items():
        if isinstance(pdata, dict) and pdata.get("player_id") is not None:
            my_pid = int(pdata["player_id"])
            break

    # Turn accounting (fixes task_metrics.used_turn lag)
    cur_turn = None
    hist = raw_context.get("history") or []
    if hist and hist[-1].get("turn") is not None:
        cur_turn = int(hist[-1]["turn"])
    if cur_turn is None:
        # Fallback from player turns_alive + 1 or game
        p0 = (st.get("player") or {}).get(str(my_pid), {})
        cur_turn = int(metrics.get("used_turn") or 1)
        if isinstance(p0, dict) and p0.get("turns_alive") is not None:
            cur_turn = max(cur_turn, int(p0["turns_alive"]) + 1)
    if raw_context.get("current_turn") is not None:
        cur_turn = int(raw_context["current_turn"])

    if memory.initial_turn is None:
        memory.initial_turn = cur_turn
    max_turn = metrics.get("max_turn")
    turns_elapsed = max(0, cur_turn - memory.initial_turn)
    turns_remaining = (int(max_turn) - cur_turn + 1) if max_turn is not None else None

    # Update intra-turn anti-oscillation trackers from latest executed action
    is_new_turn = (memory.prev_turn != cur_turn)
    if is_new_turn:
        memory.same_turn_steps = 0
        memory.same_turn_action_keys = []
        memory.city_prod_switched_turn = set()
        memory.treaty_accepted_since_last_clause = set()
    else:
        memory.same_turn_steps += 1
        if hist:
            last_native = hist[-1].get("native_action")
            if isinstance(last_native, list) and len(last_native) >= 3:
                lk, la, lkey = str(last_native[0]), str(last_native[1]), str(last_native[2])
                memory.same_turn_action_keys.append(f"{lk}:{la}:{lkey}")
                if lk == "city" and lkey.startswith("produce_"):
                    memory.city_prod_switched_turn.add(la)
                elif lk == "dipl":
                    if "clause" in lkey:
                        memory.treaty_accepted_since_last_clause.discard(la)
                    elif "accept_treaty" in lkey:
                        memory.treaty_accepted_since_last_clause.add(la)
    memory.prev_turn = cur_turn

    # Parse cities first so we can check unit garrisons
    own_cities, enemy_cities = [], []
    own_city_coords = set()
    lview_cities = lview.get("city") if isinstance(lview.get("city"), dict) else {}
    for cid, c in (st.get("city") or {}).items():
        if not isinstance(c, dict):
            continue
        owner = c.get("owner")
        cx, cy = c.get("x"), c.get("y")
        if owner == my_pid:
            own_city_coords.add((cx, cy))
            lv_c = lview_cities.get(str(cid), {}) if isinstance(lview_cities, dict) else {}
            producing = lv_c.get("producing") if isinstance(lv_c, dict) else None
            food_stock = c.get("food_stock", 0)
            surplus_food = c.get("surplus_food", 0)
            size = c.get("size", 1)
            famine_now = (surplus_food < 0 and food_stock + surplus_food < 0)
            turns_to_starve = (0 if famine_now else (food_stock // abs(surplus_food) if surplus_food < 0 else None))
            own_cities.append({
                "id": int(cid) if str(cid).isdigit() else cid,
                "name": c.get("name"),
                "x": cx,
                "y": cy,
                "size": size,
                "producing": producing,
                "food_stock": food_stock,
                "surplus_food": surplus_food,
                "granary_turns": c.get("granary_turns"),
                "shield_stock": c.get("shield_stock"),
                "surplus_shield": c.get("surplus_shield"),
                "buy_cost": c.get("buy_cost"),
                "famine_imminent_on_end_turn": famine_now,
                "turns_until_starvation_loss": turns_to_starve,
                "settler_pop_blocked": bool(producing == "Settlers" and size <= 1),
            })
        else:
            enemy_cities.append({
                "id": int(cid) if str(cid).isdigit() else cid,
                "name": c.get("name"),
                "owner": owner,
                "x": cx,
                "y": cy,
                "size": c.get("size"),
            })

    # Parse units
    own_units, enemy_units = [], []
    own_leader_pos = None
    lview_units = lview.get("unit") if isinstance(lview.get("unit"), dict) else {}
    for uid, u in (st.get("unit") or {}).items():
        if not isinstance(u, dict):
            continue
        ux, uy = u.get("x"), u.get("y")
        utype = u.get("type_rule_name", "Unit")
        if u.get("owner") == my_pid:
            t_info = transport_map.get(str(uid), {})
            lv_u = lview_units.get(str(uid), {}) if isinstance(lview_units, dict) else {}
            obs_u = (lv_u.get("observations") or {}) if isinstance(lv_u, dict) else {}
            minimap = (obs_u.get("minimap") or {}) if isinstance(obs_u, dict) else {}
            upper_map = (obs_u.get("upper_map") or {}) if isinstance(obs_u, dict) else {}
            adj_summary = {}
            regional_radar = {}
            if (u.get("moves_left") or 0) > 0:
                adj_summary = {
                    k: v for k, v in minimap.items()
                    if k in ("current_tile", "tile_north_1", "tile_south_1", "tile_east_1", "tile_west_1",
                             "tile_north_1_east_1", "tile_north_1_west_1", "tile_south_1_east_1", "tile_south_1_west_1")
                }
                for bk, bv in upper_map.items():
                    if bv and bk != "current_block":
                        s_bv = str(bv)
                        # Keep directional radar concise while preserving land/ocean/unit cues
                        if any(tok in s_bv.lower() for tok in ("grass", "plain", "forest", "hill", "desert", "jungle", "swamp", "tundra", "mountain", "city", "enemy", "unit", "unexplored")):
                            regional_radar[bk] = s_bv[:140]
            is_leader = "leader" in utype.lower()
            if is_leader:
                own_leader_pos = (ux, uy)
            own_units.append({
                "id": int(uid) if str(uid).isdigit() else uid,
                "type": utype,
                "x": ux,
                "y": uy,
                "hp": u.get("health"),
                "max_hp": u.get("type_hp"),
                "moves_left": u.get("moves_left"),
                "attack": u.get("type_attack_strength"),
                "defense": u.get("type_defense_strength"),
                "upkeep_food": u.get("upkeep_food", 0),
                "can_transport": bool(u.get("type_can_transport")),
                "transported": bool(t_info.get("transported")),
                "transported_by": t_info.get("transported_by"),
                "occupied": t_info.get("occupied"),
                "in_own_city": (ux, uy) in own_city_coords,
                "is_leader": is_leader,
                "adjacent_tiles": adj_summary,
                "regional_radar": regional_radar if regional_radar else None,
            })
        else:
            enemy_units.append({
                "id": int(uid) if str(uid).isdigit() else uid,
                "owner": u.get("owner"),
                "type": utype,
                "x": ux,
                "y": uy,
                "hp": u.get("health"),
                "max_hp": u.get("type_hp"),
                "attack": u.get("type_attack_strength"),
                "defense": u.get("type_defense_strength"),
                "is_leader": "leader" in utype.lower(),
            })

    for c in own_cities:
        c["garrison_units"] = sum(1 for u in own_units if u["x"] == c["x"] and u["y"] == c["y"] and (u["defense"] or 0) > 0)

    for eu in enemy_units:
        eu["dist_to_nearest_own_city"] = min((_chebyshev(eu["x"], eu["y"], c["x"], c["y"]) for c in own_cities), default=999)
        eu["dist_to_own_leader"] = _chebyshev(eu["x"], eu["y"], *(own_leader_pos or (None, None)))

    # Track candidate site scores for development_build_city
    mini_score = metrics.get("mini_score")
    mini_goal = metrics.get("mini_goal")
    settlers = [u for u in own_units if u["type"] == "Settlers"]
    if task == "development_build_city" and len(settlers) == 1 and isinstance(mini_score, (int, float)):
        pos_key = f"({settlers[0]['x']},{settlers[0]['y']})"
        memory.visited_scores[pos_key] = round(float(mini_score), 4)
        if not memory.best_visited or float(mini_score) > memory.best_visited.get("score", -1e9):
            memory.best_visited = {"x": settlers[0]["x"], "y": settlers[0]["y"], "score": round(float(mini_score), 4)}

    # Nearby high-output known tiles for exploration guidance
    known_tiles = st.get("known_tiles") or []
    top_nearby_tiles = []
    if task in ("development_build_city", "development_transport") and settlers and known_tiles:
        sx, sy = settlers[0]["x"], settlers[0]["y"]
        max_d = 12 if task == "development_transport" else 6
        land_tiles = []
        for t in known_tiles:
            tname = str(t.get("terrain_name", ""))
            if "ocean" in tname.lower() or "deep" in tname.lower() or "lake" in tname.lower():
                continue
            out_arr = t.get("output") or [0, 0, 0]
            total_yield = sum(int(v) for v in out_arr[:3]) if isinstance(out_arr, list) else 0
            tx, ty = t.get("x"), t.get("y")
            dist = _chebyshev(sx, sy, tx, ty)
            if 0 < dist <= max_d:
                pos_k = f"({tx},{ty})"
                near_home = any(_chebyshev(tx, ty, c["x"], c["y"]) <= 2 for c in own_cities)
                land_tiles.append({
                    "x": tx,
                    "y": ty,
                    "dist": dist,
                    "near_own_city": near_home,
                    "terrain": tname,
                    "food_shield_trade": out_arr[:3] if isinstance(out_arr, list) else out_arr,
                    "total_yield": total_yield,
                    "visited_score": memory.visited_scores.get(pos_k),
                })
        if task == "development_transport":
            # Prioritize distant target islands (near_own_city == False) first
            land_tiles.sort(key=lambda item: (item["near_own_city"], item["dist"], -item["total_yield"]))
        else:
            land_tiles.sort(key=lambda item: (-item["total_yield"], item["dist"]))
        top_nearby_tiles = land_tiles[:12]

    # Diplomacy state distillation
    diplomacy_info = None
    if task == "diplomacy_trade_tech" or any(a.get("actor_type") == "dipl" for a in raw_context.get("legal_actions", [])):
        tech_dict = st.get("tech") or {}
        known_techs = [
            {"id": int(tid) if str(tid).isdigit() else tid, "name": t.get("name")}
            for tid, t in tech_dict.items()
            if isinstance(t, dict) and t.get("inv_state") == 2
        ]
        p_own = (st.get("player") or {}).get(str(my_pid), {})
        h_worth = metrics.get("human_worth")
        a_worth = metrics.get("ai_worth")
        accept_ok = (h_worth >= a_worth and a_worth > 0) if isinstance(h_worth, (int, float)) and isinstance(a_worth, (int, float)) else None
        score_ok = (
            bool(mini_score + 1e-4 >= mini_goal)
            if isinstance(mini_score, (int, float)) and isinstance(mini_goal, (int, float)) and (a_worth or 0) > 0
            else False
        )
        diplomacy_info = {
            "my_player_id": my_pid,
            "own_gold": p_own.get("gold") if isinstance(p_own, dict) else None,
            "own_known_techs": known_techs,
            "human_offered_worth": h_worth,
            "ai_requested_worth": a_worth,
            "worth_balance_ok_for_ai_accept": accept_ok,
            "score_ratio_meets_goal": score_ok,
            "meets_both_accept_and_score_goal": bool(accept_ok and score_ok),
            "accepted_counterparts_waiting_end_turn": sorted(memory.treaty_accepted_since_last_clause),
            "dipl_states": st.get("dipl"),
            "events": raw_context.get("events", [])[-4:],
        }

    # Explicit invariant warnings
    warnings = []
    if task == "development_build_city" and isinstance(mini_score, (int, float)) and isinstance(mini_goal, (int, float)):
        if mini_score + 1e-4 < mini_goal:
            warnings.append(
                f"CRITICAL_SCORE_GATE: Current settler tile mini_score={mini_score:.3f} is BELOW mini_goal={mini_goal:.3f}. "
                f"Executing build_city right now IMMEDIATELY ENDS THE EPISODE IN NATIVE FAILURE."
            )
        else:
            warnings.append(
                f"GOAL_MET_READY_TO_FOUND: Current settler tile mini_score={mini_score:.3f} >= mini_goal={mini_goal:.3f}! "
                f"If build_city is in legal_actions, execute build_city immediately to WIN! If moves_left==0, END_TURN once then build_city."
            )
    for c in own_cities:
        if c["famine_imminent_on_end_turn"]:
            warnings.append(
                f"IMMINENT_FAMINE_LOSS: City {c['name']} (id={c['id']}) has food_stock={c['food_stock']} and surplus_food={c['surplus_food']}. "
                f"Ending the turn in this state disbands a supported Settler! Prioritize completing boarding/sailing/landing/founding or working higher-food tiles before END_TURN."
            )
        if c["settler_pop_blocked"]:
            warnings.append(
                f"SETTLER_POPULATION_BLOCKED: City {c['name']} has size={c['size']}; Freeciv CANNOT finish producing Settlers at size 1 (costs 1 population and cannot disband city unless allowed, growth granary_turns={c['granary_turns']}). Buying shields will NOT bypass size=1."
            )
        if task == "battle_defend_city" and c["garrison_units"] == 0:
            warnings.append(
                f"UNDEFENDED_CITY_ALERT: City {c['name']} at ({c['x']},{c['y']}) has 0 garrison defenders! Move a defender inside before END_TURN."
            )
    if task == "development_transport":
        landed_settlers = [u for u in settlers if not u["transported"] and not u["in_own_city"]]
        can_build_ids = [
            a["id"] for a in raw_context.get("legal_actions", [])
            if a.get("action_key") == "build_city"
        ]
        if can_build_ids and landed_settlers:
            warnings.append(
                f"TRANSPORT_CITY_READY: Settler is on land and build_city (action_id={can_build_ids}) is available. Founding a city triggers native completion!"
            )
    if task == "diplomacy_trade_tech" and diplomacy_info:
        hw, aw = diplomacy_info.get("human_offered_worth"), diplomacy_info.get("ai_requested_worth")
        if isinstance(hw, (int, float)) and isinstance(aw, (int, float)):
            if aw == 0:
                warnings.append(
                    "DIPLOMACY_STEP1: Pick ONE counterpart player <pid>. Request a counterpart technology (Player <pid> -> US clause) "
                    "AND offer a comparable-era technology/gold (US -> Player <pid>, prefer smaller tech id or modest gold so mini_score >= mini_goal)."
                )
            elif hw < aw:
                warnings.append(
                    f"DIPLOMACY_UNBALANCED: human_offered_worth ({hw}) < ai_requested_worth ({aw}). "
                    f"AI will REJECT unless you add a modest tech/gold offer to the SAME counterpart until {aw} <= human_offered_worth <= {aw / max(float(mini_goal or 0.5), 0.1):.0f} (keeping mini_score >= {mini_goal})."
                )
            elif isinstance(mini_score, (int, float)) and isinstance(mini_goal, (int, float)) and mini_score + 1e-4 < mini_goal:
                warnings.append(
                    f"DIPLOMACY_OVERPAID_RATIO_LOW: human_offered_worth ({hw}) is too high relative to ai_requested_worth ({aw}), so mini_score={mini_score:.3f} < mini_goal={mini_goal:.3f}! "
                    f"DO NOT click accept_treaty yet (instant native failure!). Request an additional technology/gold from the SAME counterpart to raise ai_requested_worth until mini_score >= {mini_goal:.3f} while keeping human_offered_worth >= ai_requested_worth!"
                )
            elif diplomacy_info["accepted_counterparts_waiting_end_turn"]:
                warnings.append(
                    f"DIPLOMACY_READY_END_TURN: Both conditions met (hw={hw} >= aw={aw} and mini_score={mini_score} >= {mini_goal}) and accept_treaty already sent for {diplomacy_info['accepted_counterparts_waiting_end_turn']}. "
                    f"Select END_TURN now (do NOT click accept_treaty again or it un-accepts)!"
                )
            else:
                warnings.append(
                    f"DIPLOMACY_READY_ACCEPT: WINNING WINDOW MET (hw={hw} >= aw={aw} AND mini_score={mini_score} >= {mini_goal})! "
                    f"Click accept_treaty_<pid> ONCE now for the negotiated counterpart, then END_TURN on the next step."
                )
    if memory.same_turn_steps >= 14:
        warnings.append(f"INTRA_TURN_LOOP_GUARD: Already took {memory.same_turn_steps} actions on turn {cur_turn}. Avoid toggling production/clauses; finish unit moves or choose END_TURN!")

    units_with_moves = [u["id"] for u in own_units if (u.get("moves_left") or 0) > 0]

    return {
        "task_type": task,
        "my_player_id": my_pid,
        "turn_info": {
            "initial_turn": memory.initial_turn,
            "current_turn": cur_turn,
            "turns_elapsed": turns_elapsed,
            "max_turn": max_turn,
            "turns_remaining": turns_remaining,
            "is_new_turn": is_new_turn,
            "same_turn_steps": memory.same_turn_steps,
        },
        "_anti_oscillation": {
            "same_turn_steps": memory.same_turn_steps,
            "same_turn_action_keys": list(memory.same_turn_action_keys),
            "city_prod_switched_turn": sorted(memory.city_prod_switched_turn),
            "treaty_accepted_since_last_clause": sorted(memory.treaty_accepted_since_last_clause),
        },
        "objective_metrics": {
            "mini_score": mini_score,
            "mini_goal": mini_goal,
            "meets_goal_now": (
                bool(mini_score + 1e-4 >= mini_goal)
                if isinstance(mini_score, (int, float)) and isinstance(mini_goal, (int, float))
                else None
            ),
        },
        "own_units": own_units,
        "units_with_moves_left": units_with_moves,
        "own_settler_count": len(settlers),
        "visible_enemy_units": enemy_units,
        "own_cities": own_cities,
        "visible_enemy_cities": enemy_cities,
        "exploration_memory": {
            "visited_scores": memory.visited_scores,
            "best_visited": memory.best_visited,
            "top_nearby_known_land_tiles": top_nearby_tiles,
        } if task in ("development_build_city", "development_transport") else None,
        "diplomacy_info": diplomacy_info,
        "native_messages_this_step": raw_context.get("native_messages", []),
        "invariant_warnings": warnings,
    }


def expectation_audit_op(raw_context, symbolic_state, memory: EpisodeMemory):
    """Compare prior step's expected outcome with observed state transitions and server messages."""
    hist = raw_context.get("history") or []
    new_msgs = list(raw_context.get("native_messages") or [])
    if hist:
        last = hist[-1]
        for msg in (last.get("native_messages") or []):
            if msg not in new_msgs:
                new_msgs.append(msg)

    # Detect explicit server blocker notifications
    blocker_patterns = [
        r"can't build .* yet",
        r"population cost",
        r"famine",
        r"lost .* to famine",
        r"no moves left",
        r"cannot",
        r"failed",
    ]
    for msg in new_msgs:
        low = str(msg).lower()
        if any(re.search(pat, low) for pat in blocker_patterns):
            entry = f"Turn {symbolic_state['turn_info']['current_turn']}: {msg}"
            if entry not in memory.active_blockers:
                memory.active_blockers.append(entry)
    memory.active_blockers = memory.active_blockers[-6:]

    mismatch = None
    if hist:
        last = hist[-1]
        act = last.get("native_action")
        act_name = act[2] if isinstance(act, list) and len(act) >= 3 else str(act)
        b_score = (last.get("before_metrics") or {}).get("mini_score")
        a_score = (last.get("after_metrics") or {}).get("mini_score")
        if act_name in ("build_road", "mine", "irrigation", "cultivate", "plant") and b_score == a_score:
            mismatch = (
                f"Action '{act_name}' did NOT change mini_score (stayed {a_score}). "
                f"Site evaluation score in development_build_city depends on tile location, NOT terrain improvements! Move the Settler to explore higher-scoring coordinates."
            )
        if act_name == "plant" and "build" in str(last.get("reason", "")).lower():
            mismatch = "Action 'plant' plants forest; it NEVER founds a city. Only 'build_city' founds a city."

    return {
        "recent_actions_tail": hist[-4:],
        "active_blockers": list(memory.active_blockers),
        "expectation_mismatch_alert": mismatch,
    }


def curate_action_menu_op(raw_context, symbolic_state, filter_irrelevant=True, memory: EpisodeMemory = None):
    """Annotate legal actions with domain semantics and anti-oscillation guards while preserving exact action_id indices."""
    task = raw_context["task_type"]
    st = raw_context.get("state", {})
    tech_map = {
        str(k): v.get("name", f"tech_{k}")
        for k, v in (st.get("tech") or {}).items()
        if isinstance(v, dict)
    }
    my_pid = symbolic_state["my_player_id"]
    own_unit_by_id = {str(u["id"]): u for u in symbolic_state["own_units"]}
    own_city_by_id = {str(c["id"]): c for c in symbolic_state["own_cities"]}
    enemy_by_pos = {(u["x"], u["y"]): u for u in symbolic_state["visible_enemy_units"]}
    visible_tile_by_pos = {
        (t.get("x"), t.get("y")): t
        for t in (st.get("known_tiles") or [])
        if isinstance(t, dict)
    }
    any_famine_city = any(c.get("famine_imminent_on_end_turn") or (c.get("surplus_food") or 0) < 0 for c in symbolic_state["own_cities"])

    ao = symbolic_state.get("_anti_oscillation") or {}
    already_taken_keys = set(memory.same_turn_action_keys) if memory else set(ao.get("same_turn_action_keys", []))
    prod_locked_cities = set(memory.city_prod_switched_turn) if memory else set(ao.get("city_prod_switched_turn", []))
    accepted_peers = set(memory.treaty_accepted_since_last_clause) if memory else set(ao.get("treaty_accepted_since_last_clause", []))
    st_steps = memory.same_turn_steps if memory else ao.get("same_turn_steps", 0)
    force_end_turn = bool(st_steps >= 20)

    curated = []
    omitted_counts = {}
    keep_types = {"unit", "city", "dipl", None}
    if task == "diplomacy_trade_tech":
        keep_types = {"dipl", None}
    elif task == "development_build_city":
        keep_types = {"unit", None}
    elif task == "development_transport":
        keep_types = {"unit", "city", None} if any_famine_city else {"unit", None}
    elif task == "battle_ancient_era":
        keep_types = {"unit", "city", None}

    for entry in raw_context.get("legal_actions", []):
        aid = entry["id"]
        atype = entry.get("actor_type")
        actor_str = str(entry.get("actor_id", ""))
        akey = str(entry.get("action_key", ""))
        sig = f"{atype}:{actor_str}:{akey}"

        if force_end_turn and akey not in ("END_TURN", "build_city") and not akey.startswith("disembark_") and not akey.startswith("attack_"):
            omitted_counts["loop_guard"] = omitted_counts.get("loop_guard", 0) + 1
            continue

        if filter_irrelevant and atype not in keep_types and akey != "END_TURN":
            omitted_counts[atype] = omitted_counts.get(atype, 0) + 1
            continue

        # Intra-turn zero-move oscillation guards
        if filter_irrelevant and (memory is not None or ao):
            if atype == "city":
                if task == "development_transport":
                    # In transport, only expose city_unwork / high-food city_work when fixing negative surplus_food!
                    c_obj = own_city_by_id.get(actor_str) or {}
                    if (c_obj.get("surplus_food") or 0) >= 0:
                        omitted_counts["city_famine_resolved"] = omitted_counts.get("city_famine_resolved", 0) + 1
                        continue
                    if not (akey.startswith("city_unwork_") or akey.startswith("city_work_")):
                        omitted_counts["city_irrelevant_transport"] = omitted_counts.get("city_irrelevant_transport", 0) + 1
                        continue
                    if akey.startswith("city_work_"):
                        parts = akey.split("_")
                        if len(parts) >= 5:
                            dx, dy = int(parts[-2]), int(parts[-1])
                            vt = visible_tile_by_pos.get(((c_obj.get("x") or 0) + dx, (c_obj.get("y") or 0) + dy)) or {}
                            food_y = ((vt.get("output") or [0])[0]) if isinstance(vt.get("output"), list) else 0
                            if food_y < 2:
                                omitted_counts["low_food_city_work"] = omitted_counts.get("low_food_city_work", 0) + 1
                                continue
                if akey.startswith("produce_") and (actor_str in prod_locked_cities or sig in already_taken_keys):
                    omitted_counts["city_repeat_guard"] = omitted_counts.get("city_repeat_guard", 0) + 1
                    continue
                if (akey.startswith("city_unwork_") or akey.startswith("city_work_")) and sig in already_taken_keys:
                    omitted_counts["city_tile_repeat_guard"] = omitted_counts.get("city_tile_repeat_guard", 0) + 1
                    continue
            if atype == "dipl":
                if task == "diplomacy_trade_tech" and any(bad in akey for bad in ("TradeCity", "ShareMap", "GiveEmbassy", "SharedVision", "Pact")):
                    omitted_counts["non_tech_clause_guard"] = omitted_counts.get("non_tech_clause_guard", 0) + 1
                    continue
                if "accept_treaty" in akey and actor_str in accepted_peers:
                    omitted_counts["accept_toggle_guard"] = omitted_counts.get("accept_toggle_guard", 0) + 1
                    continue
                if "clause" in akey and sig in already_taken_keys:
                    omitted_counts["clause_repeat_guard"] = omitted_counts.get("clause_repeat_guard", 0) + 1
                    continue
            if atype == "unit" and akey in ("keep_activity", "fortify") and sig in already_taken_keys:
                omitted_counts["unit_idle_repeat_guard"] = omitted_counts.get("unit_idle_repeat_guard", 0) + 1
                continue

        item = dict(entry)
        # Semantic enrichment
        if akey == "build_city":
            ms = symbolic_state["objective_metrics"]["mini_score"]
            mg = symbolic_state["objective_metrics"]["mini_goal"]
            if task == "development_build_city" and isinstance(ms, (int, float)) and isinstance(mg, (int, float)):
                status_tag = "WINNING_FOUND" if ms + 1e-4 >= mg else f"FAILS_GOAL ({ms:.2f} < {mg:.2f})"
                item["semantic_note"] = f"Found city on current tile [{status_tag}]"
            else:
                item["semantic_note"] = "Found city on current tile (WINNING goal in transport!)"
        elif akey in ("unit_unload", "deboard"):
            item["semantic_note"] = "Unload inside current city (WARNING: drops settler back into home city instead of sailing to target land!)"
        elif akey == "plant":
            item["semantic_note"] = "Forestry action (DOES NOT found a city)"
        elif akey == "cultivate":
            item["semantic_note"] = "Terrain cultivation (DOES NOT found a city)"
        elif akey.startswith("embark_"):
            parts = akey.split("_")
            ship_id = parts[-1] if len(parts) >= 3 else "?"
            item["semantic_note"] = f"Board carrier ship {ship_id} ({entry.get('direction', '')})"
        elif akey.startswith("disembark_"):
            item["semantic_note"] = f"Land settler from ship onto shore tile ({entry.get('direction', '')})"
        elif atype == "city" and (akey.startswith("city_unwork_") or akey.startswith("city_work_")):
            c_obj = own_city_by_id.get(actor_str) or {}
            parts = akey.split("_")
            if len(parts) >= 5 and c_obj:
                dx, dy = int(parts[-2]), int(parts[-1])
                tx, ty = (c_obj.get("x") or 0) + dx, (c_obj.get("y") or 0) + dy
                vt = visible_tile_by_pos.get((tx, ty)) or {}
                outs = vt.get("output") or [0, 0, 0]
                tname = vt.get("terrain_name", "tile")
                if akey.startswith("city_unwork_"):
                    item["semantic_note"] = (
                        f"Unassign citizen from {tname} ({tx},{ty}) [food={outs[0]},shield={outs[1]}] in {c_obj.get('name')} "
                        f"(use when surplus_food={c_obj.get('surplus_food')} < 0 so you can immediately assign a higher-food tile next step!)"
                    )
                else:
                    item["semantic_note"] = (
                        f"Assign citizen in {c_obj.get('name')} to work {tname} ({tx},{ty}) [food={outs[0]},shield={outs[1]},trade={outs[2]}] "
                        f"(reduces famine deficit!)"
                    )
        elif akey.startswith("attack_") and entry.get("direction"):
            u = own_unit_by_id.get(str(entry.get("actor_id")))
            dx, dy = DIRECTION_DELTAS.get(entry["direction"], (0, 0))
            if u:
                target = enemy_by_pos.get((u["x"] + dx, u["y"] + dy))
                if target:
                    item["semantic_note"] = (
                        f"{u['type']}(hp={u['hp']},atk={u['attack']}) attacks enemy "
                        f"{target['type']}(hp={target['hp']},def={target['defense']},leader={target['is_leader']}) at ({target['x']},{target['y']})"
                    )
        elif akey.startswith("goto_") and entry.get("direction"):
            u = own_unit_by_id.get(str(entry.get("actor_id")))
            dx, dy = DIRECTION_DELTAS.get(entry["direction"], (0, 0))
            if u:
                nx, ny = u["x"] + dx, u["y"] + dy
                pos_k = f"({nx},{ny})"
                seen_sc = (symbolic_state.get("exploration_memory") or {}).get("visited_scores", {}).get(pos_k)
                note = f"Move {u['type']} (carrier={u['can_transport']},loaded={bool(u['occupied'])}) to ({nx},{ny})"
                if seen_sc is not None:
                    note += f" [visited score={seen_sc}]"
                item["semantic_note"] = note
        elif atype == "dipl":
            m_tech = re.match(r"trade_tech_clause_(?:Advance_)?(\d+)_(\d+)_(\d+)", akey)
            m_gold = re.match(r"trade_gold_clause_(?:Gold_)?(\d+)_(\d+)_(\d+)", akey)
            if m_tech:
                tid, giver, recv = m_tech.groups()
                tname = tech_map.get(tid, f"Tech#{tid}")
                if int(giver) == my_pid:
                    item["semantic_note"] = f"OFFER OUR tech '{tname}' (id={tid}) from US({giver}) -> Player {recv} (increases human_offered_worth)"
                else:
                    item["semantic_note"] = f"REQUEST counterpart tech '{tname}' (id={tid}) from Player {giver} -> US({recv}) (increases ai_requested_worth)"
            elif m_gold:
                amt, giver, recv = m_gold.groups()
                if int(giver) == my_pid:
                    item["semantic_note"] = f"OFFER {amt} gold from US({giver}) -> Player {recv} (increases human_offered_worth)"
                else:
                    item["semantic_note"] = f"REQUEST {amt} gold from Player {giver} -> US({recv})"
            elif "accept_treaty" in akey:
                item["semantic_note"] = f"Accept current treaty with Player {actor_str} (click ONCE after human_offered_worth >= ai_requested_worth > 0)"
            elif "cancel_treaty" in akey or "stop_negotiation" in akey:
                item["semantic_note"] = "WARNING: Cancels/aborts active negotiation"
        curated.append(item)

    if not curated:
        # Safety fallback: never return an empty menu
        curated = list(raw_context.get("legal_actions", []))
        omitted_counts = {}

    return {
        "curated_actions": curated,
        "omitted_irrelevant_action_counts": omitted_counts,
        "total_native_action_count": len(raw_context.get("legal_actions", [])),
    }


def is_high_risk_gate(raw_context, symbolic_state, candidate_decision):
    """MaAS/Dual-Process style conditional edge predicate detecting high-stakes or risky actions."""
    task = raw_context["task_type"]
    aid = candidate_decision["action_id"]
    legal = raw_context.get("legal_actions", [])
    chosen = legal[aid] if 0 <= aid < len(legal) else {}
    akey = str(chosen.get("action_key", ""))
    reasons = []

    if task == "development_build_city":
        ms = symbolic_state["objective_metrics"]["mini_score"]
        mg = symbolic_state["objective_metrics"]["mini_goal"]
        rem = symbolic_state["turn_info"]["turns_remaining"]
        if akey == "build_city" and isinstance(ms, (int, float)) and isinstance(mg, (int, float)):
            if ms + 1e-4 < mg and (rem is None or rem > 1):
                reasons.append(f"Proposed build_city at score {ms:.3f} < goal {mg:.3f} with {rem} turns remaining (guaranteed instant failure!).")
        if akey != "build_city" and symbolic_state["objective_metrics"]["meets_goal_now"]:
            build_ids = [a["id"] for a in legal if a.get("action_key") == "build_city"]
            if build_ids:
                reasons.append(f"Goal score is ALREADY MET ({ms:.3f} >= {mg:.3f}) and build_city {build_ids} is legal, yet candidate chose {akey} instead of winning immediately!")

    if akey in ("plant", "cultivate", "build_road", "mine", "irrigation") and task in ("development_build_city", "development_transport"):
        reasons.append(f"Proposed terrain worker action '{akey}' in a settlement minitask where worker terrain edits waste turns and do not found cities or raise precomputed site scores.")
    if akey in ("unit_unload", "deboard") and task == "development_transport":
        reasons.append(f"Proposed '{akey}' which unloads the settler back into the starting city instead of sailing to new shore and using directional disembark!")

    if akey == "END_TURN":
        movable = symbolic_state.get("units_with_moves_left") or []
        famine_cities = [c["name"] for c in symbolic_state["own_cities"] if c["famine_imminent_on_end_turn"]]
        if task == "development_transport":
            # Only block END_TURN for famine if a Settler or a LOADED ship still has moves (empty ships cannot prevent famine)
            rel_movable = [
                u["id"] for u in symbolic_state["own_units"]
                if (u.get("moves_left") or 0) > 0 and (u.get("type") == "Settlers" or bool(u.get("occupied")))
            ]
            if famine_cities and rel_movable:
                reasons.append(f"Proposed END_TURN while famine disbandment is imminent in {famine_cities} AND Settlers/loaded carriers {rel_movable} still have moves_left > 0!")
        elif famine_cities and movable:
            reasons.append(f"Proposed END_TURN while famine disbandment is imminent in {famine_cities} AND units {movable} still have moves_left > 0!")
        if task == "development_transport":
            build_ids = [a["id"] for a in legal if a.get("action_key") == "build_city"]
            landed = [u["id"] for u in symbolic_state["own_units"] if u["type"] == "Settlers" and not u["transported"] and not u["in_own_city"]]
            if build_ids and landed:
                reasons.append(f"Landed settler {landed} can already execute build_city {build_ids} now, yet END_TURN was selected (risking starvation loss)!")
        if task == "battle_defend_city":
            undefended = [c["name"] for c in symbolic_state["own_cities"] if c["garrison_units"] == 0]
            if undefended and movable:
                reasons.append(f"Proposed END_TURN while city {undefended} has 0 garrison defenders and units {movable} still have moves!")

    if task == "battle_defend_city" and akey.startswith("goto_"):
        actor_id = str(chosen.get("actor_id"))
        for c in symbolic_state["own_cities"]:
            if c["garrison_units"] == 1:
                for u in symbolic_state["own_units"]:
                    if str(u["id"]) == actor_id and u["x"] == c["x"] and u["y"] == c["y"]:
                        reasons.append(f"Moving the LAST garrison defender {actor_id} out of city {c['name']} leaves the city completely undefended!")

    if task == "diplomacy_trade_tech":
        if "cancel_treaty" in akey or "stop_negotiation" in akey:
            reasons.append(f"Proposed '{akey}' which aborts diplomacy before reaching tech goal.")
        if "accept_treaty" in akey:
            dinfo = symbolic_state.get("diplomacy_info") or {}
            hw = dinfo.get("human_offered_worth") or 0
            aw = dinfo.get("ai_requested_worth") or 0
            ms = symbolic_state["objective_metrics"]["mini_score"]
            mg = symbolic_state["objective_metrics"]["mini_goal"]
            if aw <= 0 or hw < aw:
                reasons.append(f"Proposed '{akey}' while human_offered_worth ({hw}) < ai_requested_worth ({aw}) or ai_requested_worth == 0 (AI will reject!).")
            elif isinstance(ms, (int, float)) and isinstance(mg, (int, float)) and ms + 1e-4 < mg:
                reasons.append(f"Proposed '{akey}' while mini_score={ms:.3f} < mini_goal={mg:.3f} (overpaid treaty causes instant native failure! Request an extra counterpart tech first).")

    if task == "battle_ancient_era" and akey.startswith("attack_"):
        actor_id = str(chosen.get("actor_id"))
        for u in symbolic_state["own_units"]:
            if str(u["id"]) == actor_id and u.get("is_leader"):
                reasons.append("Proposed attacking with our OWN Leader unit! Losing our Leader loses the battle immediately.")

    return bool(reasons), reasons


def _compact_actions(actions, known_notes=None, is_delta=False):
    out = []
    many = len(actions or []) > 20
    for a in (actions or []):
        if not isinstance(a, dict):
            continue
        akey = a.get("action_key")
        note = a.get("semantic_note")
        sig = f"{a.get('actor_id')}:{akey}"
        item = {"id": a.get("id"), "key": akey}
        if a.get("actor_id") is not None:
            item["actor"] = a.get("actor_id")
        if a.get("direction"):
            item["dir"] = a.get("direction")
        if note:
            if known_notes is not None and not is_delta:
                known_notes[sig] = note
                item["note"] = note
            elif is_delta and many and known_notes and known_notes.get(sig) == note:
                # Omit verbatim repeated note already present in Step 0 briefing
                pass
            else:
                if known_notes is not None:
                    known_notes[sig] = note
                item["note"] = note
        out.append(item)
    return out


def _compact_diplomacy_live(dinfo):
    if not isinstance(dinfo, dict):
        return None
    return {
        "my_player_id": dinfo.get("my_player_id"),
        "own_gold": dinfo.get("own_gold"),
        "human_offered_worth": dinfo.get("human_offered_worth"),
        "ai_requested_worth": dinfo.get("ai_requested_worth"),
        "worth_balance_ok_for_ai_accept": dinfo.get("worth_balance_ok_for_ai_accept"),
        "score_ratio_meets_goal": dinfo.get("score_ratio_meets_goal"),
        "meets_both_accept_and_score_goal": dinfo.get("meets_both_accept_and_score_goal"),
        "accepted_counterparts_waiting_end_turn": dinfo.get("accepted_counterparts_waiting_end_turn"),
        "events": dinfo.get("events"),
    }


class OperatorSuite:
    """Reusable LLM + Symbolic Operators available to workflows in TD-AFlow."""

    MAX_SESSION_MESSAGES = 49  # Checkpoint cleanly after 24 user-assistant turns to bound context length

    def __init__(self, llm_client):
        self.llm = llm_client

    def _build_step_messages(self, system_prompt, payload, decision_id):
        """Construct append-only multi-turn prefix-cache-aligned messages when cache_aligned is enabled."""
        mem = getattr(self.llm, "episode_memory", None)
        raw_ctx = getattr(self.llm, "raw_context", None) or {}
        if not getattr(self.llm, "cache_aligned", True) or mem is None or not isinstance(payload, dict):
            user_str = payload if isinstance(payload, str) else json.dumps(plain(payload), ensure_ascii=False)
            return [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_str}], False

        # Checkpoint window if episode is very long (>24 LLM turns) or context grows large
        if len(mem.session_messages) >= self.MAX_SESSION_MESSAGES:
            mem.session_messages = []
            mem.known_action_notes = {}

        t_info = payload.get("turn_info") or (payload.get("symbolic_state") or {}).get("turn_info") or {}
        cur_turn = t_info.get("current_turn")
        cur_step = raw_ctx.get("step_index")
        actions_raw = payload.get("curated_actions") or payload.get("legal_actions") or []
        dinfo = payload.get("diplomacy_info") or (payload.get("symbolic_state") or {}).get("diplomacy_info")
        expl = payload.get("exploration_memory") or (payload.get("symbolic_state") or {}).get("exploration_memory") or {}
        audit = payload.get("audit") or payload.get("audit_report") or {}

        if not mem.session_messages:
            mem.pinned_task_prompt = system_prompt
            st = raw_ctx.get("state") or {}
            init_tiles = []
            for t in sorted((st.get("known_tiles") or []), key=lambda item: (item.get("x", 0), item.get("y", 0)))[:80]:
                tname = str(t.get("terrain_name", ""))
                if "ocean" not in tname.lower() and "deep" not in tname.lower():
                    init_tiles.append({
                        "xy": [t.get("x"), t.get("y")],
                        "t": tname,
                        "y": (t.get("output") or [])[:3],
                    })
            static_briefing = {
                "task_type": payload.get("task_type") or raw_ctx.get("task_type"),
                "objective": payload.get("objective") or raw_ctx.get("objective_and_rules"),
                "task_strategy_rules": mem.pinned_task_prompt,
                "initial_turn_info": t_info,
                "initial_own_cities": payload.get("own_cities") or (payload.get("symbolic_state") or {}).get("own_cities"),
                "initial_known_land_catalog": init_tiles if init_tiles else None,
                "diplomacy_static_catalog": {
                    "my_player_id": dinfo.get("my_player_id"),
                    "own_known_techs": dinfo.get("own_known_techs"),
                } if isinstance(dinfo, dict) else None,
            }
            live_step0 = {
                "step": cur_step if cur_step is not None else 0,
                "objective_metrics": payload.get("objective_metrics") or (payload.get("symbolic_state") or {}).get("objective_metrics"),
                "warnings": payload.get("warnings") or (payload.get("symbolic_state") or {}).get("invariant_warnings"),
                "own_units": payload.get("own_units") or (payload.get("symbolic_state") or {}).get("own_units"),
                "units_with_moves_left": payload.get("units_with_moves_left"),
                "visible_enemy_units": payload.get("visible_enemy_units") or (payload.get("symbolic_state") or {}).get("visible_enemy_units"),
                "top_candidate_tiles": (expl.get("top_nearby_known_land_tiles") or [])[:8] or None,
                "diplomacy_live": _compact_diplomacy_live(dinfo),
                "curated_actions": _compact_actions(actions_raw, known_notes=mem.known_action_notes, is_delta=False),
            }
            user_text = (
                "=== EPISODE STATIC BRIEFING ===\n"
                + json.dumps(plain(static_briefing), ensure_ascii=False, separators=(",", ":"))
                + "\n=== STEP 0 LIVE OBSERVATION ===\n"
                + json.dumps(plain({k: v for k, v in live_step0.items() if v is not None}), ensure_ascii=False, separators=(",", ":"))
            )
            base_msgs = [{"role": "system", "content": UNIVERSAL_CIVREALM_SYSTEM_PREFIX}]
            mem.last_llm_turn_seen = cur_turn
            if isinstance(cur_step, int):
                mem.last_logged_step = cur_step
            return base_msgs + [{"role": "user", "content": user_text}], True

        # Incremental step delta (strictly appended after mem.session_messages -> 100% prefix match on all prior turns!)
        turn_changed = (cur_turn != mem.last_llm_turn_seen)
        mem.last_llm_turn_seen = cur_turn
        auto_steps = []
        for h in (raw_ctx.get("history") or []):
            # Summarize any intermediate deterministic steps
            act = h.get("native_action")
            act_s = act[2] if isinstance(act, list) and len(act) >= 3 else ("END_TURN" if act is None else str(act))
            after_sc = (h.get("after_metrics") or {}).get("mini_score")
            auto_steps.append(f"T{h.get('turn')}:{act_s}->score={after_sc}")
        delta = {
            "step": cur_step,
            "turn_info": t_info,
            "recent_transitions": auto_steps[-2:] if auto_steps else None,
            "step_special_directive": (system_prompt if system_prompt != mem.pinned_task_prompt else None),
            "objective_metrics": payload.get("objective_metrics") or (payload.get("symbolic_state") or {}).get("objective_metrics"),
            "warnings": payload.get("warnings") or (payload.get("symbolic_state") or {}).get("invariant_warnings"),
            "audit_alerts": {
                "active_blockers": audit.get("active_blockers"),
                "mismatch": audit.get("expectation_mismatch_alert"),
            } if (audit.get("active_blockers") or audit.get("expectation_mismatch_alert")) else None,
            "own_cities_update": (payload.get("own_cities") if turn_changed else None),
            "own_units": payload.get("own_units") or (payload.get("symbolic_state") or {}).get("own_units"),
            "units_with_moves_left": payload.get("units_with_moves_left"),
            "visible_enemy_units": payload.get("visible_enemy_units") or (payload.get("symbolic_state") or {}).get("visible_enemy_units"),
            "best_visited": expl.get("best_visited"),
            "top_candidate_tiles": (expl.get("top_nearby_known_land_tiles") or [])[:8] or None,
            "diplomacy_live": _compact_diplomacy_live(dinfo),
            "curated_actions": _compact_actions(actions_raw, known_notes=mem.known_action_notes, is_delta=True),
        }
        if isinstance(cur_step, int):
            mem.last_logged_step = cur_step
        user_delta = "=== STEP DELTA ===\n" + json.dumps(
            plain({k: v for k, v in delta.items() if v is not None and v != [] and v != {}}),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return list(mem.session_messages) + [{"role": "user", "content": user_delta}], True

    def _commit_session_turn(self, sent_messages, assistant_content, decision_id):
        mem = getattr(self.llm, "episode_memory", None)
        if mem is not None and getattr(self.llm, "cache_aligned", True):
            mem.session_messages = list(sent_messages) + [{"role": "assistant", "content": assistant_content or "{}"}]
            mem.last_decision_id = decision_id

    def fast_system1_decide(
        self,
        node_name,
        system_prompt,
        payload,
        total_action_count,
        *,
        max_tokens=2048,
        decision_id="step",
    ):
        """System-1 intuitive fast operator (thinking=False) with append-only prefix caching and range-safe repair."""
        legal_menu = (payload.get("curated_actions") or payload.get("legal_actions")) if isinstance(payload, dict) else None
        msgs, aligned = self._build_step_messages(system_prompt, payload, decision_id)
        rec = self.llm.invoke_messages(
            node_name=node_name,
            messages=msgs,
            thinking=False,
            max_tokens=max(max_tokens, 1024),
            json_mode=True,
            decision_id=decision_id,
        )
        try:
            obj = validate_action_decision(extract_json_object(rec["content"]), total_action_count, legal_menu=legal_menu)
            if aligned:
                self._commit_session_turn(msgs, rec.get("content"), decision_id)
            return obj
        except Exception as err:
            repair_msgs = list(msgs) + [
                {"role": "assistant", "content": (rec.get("content") or "{}")[:300]},
                {
                    "role": "user",
                    "content": (
                        f"RANGE/FORMAT FIX: {err}. Pick a valid integer 'id' strictly from the current step's curated_actions "
                        f"(valid range 0..{total_action_count - 1}). Output ONLY JSON {{\"action_id\": <int>, \"reason\": \"<brief>\", \"expected_effect\": \"<brief>\"}}."
                    ),
                },
            ]
            rec2 = self.llm.invoke_messages(
                node_name=node_name + "_fast_repair",
                messages=repair_msgs,
                thinking=False,
                max_tokens=1024,
                json_mode=True,
                decision_id=decision_id,
            )
            obj2 = validate_action_decision(extract_json_object(rec2["content"]), total_action_count, legal_menu=legal_menu)
            if aligned:
                self._commit_session_turn(repair_msgs, rec2.get("content"), decision_id)
            obj2["repaired_from_truncation"] = True
            return obj2

    def budget_safe_decide(
        self,
        node_name,
        system_prompt,
        payload,
        total_action_count,
        valid_ids=None,
        *,
        effort="high",
        max_tokens=32768,
        decision_id="step",
    ):
        """Primary System-2 deliberative node with unlocked 32K thinking budget and same-prefix fallback."""
        use_thinking = (effort in ("medium", "high"))
        legal_menu = (payload.get("curated_actions") or payload.get("legal_actions")) if isinstance(payload, dict) else None
        eff_sys = (
            system_prompt + "\nDeliberate concisely in 1-2 sentences inside 'reason' before selecting 'action_id'."
            if (not use_thinking and not getattr(self.llm, "cache_aligned", True))
            else system_prompt
        )
        eff_max_toks = max(max_tokens, 32768) if use_thinking else max(max_tokens, 4096)
        msgs, aligned = self._build_step_messages(eff_sys, payload, decision_id)
        rec = self.llm.invoke_messages(
            node_name=node_name,
            messages=msgs,
            thinking=use_thinking,
            reasoning_effort=("high" if effort == "high" else "medium") if use_thinking else "low",
            max_tokens=eff_max_toks,
            json_mode=True,
            decision_id=decision_id,
        )
        try:
            obj = validate_action_decision(extract_json_object(rec["content"]), total_action_count, legal_menu=legal_menu)
            if aligned:
                self._commit_session_turn(msgs, rec.get("content"), decision_id)
            return obj
        except Exception as first_err:
            # Same-prefix continuation repair (preserves 98%+ of the warm KV cache!)
            if aligned and not use_thinking:
                repair_msgs = list(msgs) + [
                    {"role": "assistant", "content": (rec.get("content") or "{}")[:400]},
                    {
                        "role": "user",
                        "content": (
                            f"FORMAT REPAIR REQUIRED: {first_err} (finish_reason={rec.get('finish_reason')}). "
                            f"Output ONLY valid JSON {{\"action_id\": <integer 0..{total_action_count - 1}>, \"reason\": \"<brief>\", \"expected_effect\": \"<brief>\"}}."
                        ),
                    },
                ]
                rec2 = self.llm.invoke_messages(
                    node_name=node_name + "_fast_repair",
                    messages=repair_msgs,
                    thinking=False,
                    max_tokens=512,
                    json_mode=True,
                    decision_id=decision_id,
                )
                obj2 = validate_action_decision(extract_json_object(rec2["content"]), total_action_count, legal_menu=legal_menu)
                self._commit_session_turn(repair_msgs, rec2.get("content"), decision_id)
                obj2["repaired_from_truncation"] = True
                return obj2

            compact_menu = (payload.get("legal_actions") or payload.get("curated_actions") or []) if isinstance(payload, dict) else []
            repair_sys = (
                "You are a fast action-selection fallback formatter for a Freeciv agent. "
                "Output ONLY a valid JSON object: {\"action_id\": <int>, \"reason\": \"<brief string>\", \"expected_effect\": \"<brief string>\"}. "
                "Choose the single best action_id from the provided legal menu."
            )
            repair_payload = {
                "previous_error_or_truncation": f"{first_err} (finish_reason={rec.get('finish_reason')})",
                "task_type": payload.get("task_type") if isinstance(payload, dict) else None,
                "legal_menu": compact_menu[:60],
            }
            rec2 = self.llm.invoke_node(
                node_name=node_name + "_fast_repair",
                system_prompt=repair_sys,
                user_payload=repair_payload,
                thinking=False,
                max_tokens=512,
                json_mode=True,
                decision_id=decision_id,
            )
            obj2 = validate_action_decision(extract_json_object(rec2["content"]), total_action_count, legal_menu=legal_menu)
            obj2["repaired_from_truncation"] = True
            return obj2

    def tactical_turn_planner(self, system_prompt, symbolic_state=None, audit_report=None, objective="", decision_id="step", **kwargs):
        """Generate a concise turn-level coordination plan at the start of a new turn."""
        s_st = symbolic_state if symbolic_state is not None else kwargs.get("s_state")
        aud = audit_report if audit_report is not None else kwargs.get("audit")
        rec = self.llm.invoke_node(
            node_name="turn_planner",
            system_prompt=system_prompt,
            user_payload={
                "objective": objective,
                "symbolic_state": s_st,
                "audit_report": aud,
            },
            thinking=False,
            max_tokens=300,
            json_mode=True,
            decision_id=decision_id,
        )
        try:
            obj = extract_json_object(rec["content"])
            return str(obj.get("turn_plan") or obj.get("plan") or "")[:400]
        except Exception:
            return ""

    def system2_gate_critic(
        self,
        critic_prompt,
        payload,
        candidate_decision,
        risk_reasons,
        total_action_count,
        *,
        effort="high",
        decision_id="step",
    ):
        """Review & Revise operator with unlocked 32K thinking and same-prefix continuation."""
        mem = getattr(self.llm, "episode_memory", None)
        use_thinking = (effort in ("medium", "high"))
        legal_menu = (payload.get("curated_actions") or payload.get("legal_actions")) if isinstance(payload, dict) else None
        if getattr(self.llm, "cache_aligned", True) and mem is not None and mem.session_messages and mem.last_decision_id == decision_id:
            critic_turn = (
                "=== RISK GATE REVIEW TRIGGERED ===\n"
                + json.dumps(
                    plain({
                        "critic_role": critic_prompt,
                        "candidate_decision": candidate_decision,
                        "detected_gate_risks": risk_reasons,
                        "instruction": f"Verify detected_gate_risks against curated_actions above and return a safe revised JSON action_id (0..{total_action_count - 1}).",
                    }),
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )
            critic_msgs = list(mem.session_messages) + [{"role": "user", "content": critic_turn}]
            rec = self.llm.invoke_messages(
                node_name="system2_critic",
                messages=critic_msgs,
                thinking=use_thinking,
                reasoning_effort="high" if use_thinking else "low",
                max_tokens=32768 if use_thinking else 4096,
                json_mode=True,
                decision_id=decision_id,
            )
            obj = validate_action_decision(extract_json_object(rec["content"]), total_action_count, legal_menu=legal_menu)
            self._commit_session_turn(critic_msgs, rec.get("content"), decision_id)
            return obj

        critic_input = {
            "task_type": payload.get("task_type"),
            "objective": payload.get("objective"),
            "symbolic_state": payload.get("symbolic_state"),
            "audit_report": payload.get("audit_report"),
            "candidate_decision": candidate_decision,
            "detected_gate_risks": risk_reasons,
            "curated_actions": payload.get("curated_actions"),
        }
        return self.budget_safe_decide(
            node_name="system2_critic",
            system_prompt=critic_prompt,
            payload=critic_input,
            total_action_count=total_action_count,
            effort=effort,
            max_tokens=4096,
            decision_id=decision_id,
        )

    def sc_ensemble_decide(
        self,
        prompts_list,
        payload,
        total_action_count,
        *,
        effort="low",
        decision_id="step",
    ):
        """AFlow-style Self-Consistency Ensemble operator over diverse tactical perspectives."""
        candidates = []
        votes = {}
        for idx, sys_p in enumerate(prompts_list):
            cand = self.budget_safe_decide(
                node_name=f"ensemble_m{idx}",
                system_prompt=sys_p,
                payload=payload,
                total_action_count=total_action_count,
                effort=effort,
                max_tokens=2048,
                decision_id=decision_id,
            )
            candidates.append(cand)
            aid = cand["action_id"]
            votes[aid] = votes.get(aid, 0) + 1
        # Majority vote; tie-break by first candidate
        best_aid = max(votes.items(), key=lambda kv: kv[1])[0]
        for c in candidates:
            if c["action_id"] == best_aid:
                c["ensemble_votes"] = votes
                return c
        return candidates[0]
