"""TD-AFlow Round 6 (Gen 6*): Unlocked 32K System-2 Thinking for Transport, Diplomacy & Battle + Unit-Margin & Anti-Zigzag Routing."""
from civflow.workflows import BaseWorkflow
from civflow.operators import (
    EpisodeMemory,
    OperatorSuite,
    symbolic_state_op,
    expectation_audit_op,
    curate_action_menu_op,
    is_high_risk_gate,
)


SIMPLE_PROMPT = (
    "You control one civilization in a Freeciv minitask. Choose one valid integer action_id from curated_actions "
    "that directly advances the native objective. Return ONLY JSON with keys action_id, reason, expected_effect."
)

BUILD_PROMPT = (
    "You are founding a city. NEVER choose build_city unless objective_metrics.meets_goal_now is true OR "
    "turns_remaining <= 1. Otherwise move the Settler toward the highest-yielding known or unexplored land tile "
    "using best_visited or top_candidate_tiles. Never choose build_road, mine, plant, or cultivate. "
    "If the Settler has 0 moves_left, choose END_TURN. Return ONLY JSON with action_id, reason, expected_effect."
)

TRANSPORT_PROMPT = (
    "You are controlling a cross-sea settler transport mission under strict home-city famine pressure. Follow this exact priority:\n"
    "1) FAMINE CURE FIRST: If any own_city has surplus_food < 0 and curated_actions contains city_work_* on a tile with food >= 2 "
    "(or city_unwork_* on a low-food tile with food <= 1), immediately switch the citizen onto the highest-food tile (e.g. food=3 or food=2) "
    "so surplus_food rises to 0 or higher and Settlers never starve!\n"
    "2) If build_city is in curated_actions, choose build_city IMMEDIATELY to win!\n"
    "3) If a loaded carrier ship is adjacent to a target island tile (near_own_city == false, not your starting island) "
    "and a directional disembark_* action onto that island is available, choose disembark_* immediately!\n"
    "4) If an unboarded Settler can embark onto an available ship, choose embark immediately.\n"
    "5) When moving a loaded carrier ship, pick ONE consistent compass direction toward target land (near_own_city == false "
    "in top_candidate_tiles or Grassland/Plains/Forest/Hills/unexplored in regional_radar) and sail straight along that bearing---NEVER zig-zag!\n"
    "6) Once all loaded carrier ships have moves_left == 0 and no famine-fix, embark, disembark, or build_city is available, "
    "choose END_TURN promptly. Never choose join_city, unit_unload, or deboard. "
    "Return ONLY JSON with action_id, reason, expected_effect."
)

DIPLO_PROMPT = (
    "You are negotiating a technology trade within max_turn=3. Winning requires signing a treaty with ONE counterpart <pid> "
    "where BOTH conditions hold simultaneously:\n"
    "(1) AI Acceptance: human_offered_worth >= ai_requested_worth > 0;\n"
    "(2) Fairness Floor: objective_metrics.mini_score = ai_requested_worth / human_offered_worth >= objective_metrics.mini_goal "
    "(equivalently: ai_requested_worth <= human_offered_worth <= ai_requested_worth / mini_goal).\n"
    "Strategy:\n"
    "- Focus on ONE counterpart <pid>. First request ONE ancient/classical tech from <pid> so ai_requested_worth > 0.\n"
    "- Then offer comparable-era tech(s) or modest gold so human_offered_worth lands inside [ai_requested_worth, ai_requested_worth / mini_goal].\n"
    "- If human_offered_worth became way too high (mini_score < mini_goal), use remove_clause_* to retract the overpaid tech OR request one more tech from <pid>; NEVER click accept_treaty while mini_score < mini_goal!\n"
    "- As soon as meets_both_accept_and_score_goal is true, click accept_treaty_<pid> ONCE, then END_TURN. "
    "Return ONLY JSON with action_id, reason, expected_effect, optional chat."
)

BATTLE_PROMPT = (
    "You are commanding an Ancient Era tactical battle. CRITICAL CIVREALM ENGINE RULE:\n"
    "- The instant the enemy Leader dies, the game IMMEDIATELY evaluates mini_score = human_cnt - ai_cnt >= mini_goal BEFORE "
    "disbanding the enemy's remaining army! Therefore, NEVER kill the enemy Leader while other enemy troops remain alive "
    "(ai_cnt > 1 and mini_score < mini_goal - 1), or you will INSTANTLY LOSE!\n"
    "Tactical Doctrine:\n"
    "1) Your own Leader must NEVER attack and must stay >= 2 tiles safely behind your Phalanx/Archers.\n"
    "2) CLEAR ENEMY COMBAT UNITS FIRST: Hunt down and eliminate enemy Warriors/Phalanx/Archers/Horsemen using your Archers (atk=3) "
    "screened by Phalanx (def=2) until ai_cnt <= 1 (only the enemy Leader remains) OR human_cnt - ai_cnt >= mini_goal. "
    "If own_cities exist, produce combat units to boost human_cnt.\n"
    "3) FINISHING BLOW LAST: Only attack and kill the enemy Leader once eliminating it brings human_cnt - (ai_cnt - 1) >= mini_goal! "
    "Return ONLY JSON with action_id, reason, expected_effect."
)

DEFEND_PROMPT = (
    "You are defending your besieged city across up to 50 turns. Keep garrison defenders inside the city and fortify "
    "unfortified defenders. Only attack an adjacent enemy when victory odds are overwhelming AND at least one strong "
    "defender remains inside the city. Never leave the city empty. Choose END_TURN when defenders are fortified and safe. "
    "Return ONLY JSON with action_id, reason, expected_effect."
)

CRITIC_PROMPT = (
    "You are the System-2 Risk-Gate Critic. Carefully check candidate_decision against detected_gate_risks, famine "
    "warnings, unit survival margins, and bilateral diplomacy worth bounds. Select the safest winning integer action_id "
    "from curated_actions. Return ONLY JSON with action_id, reason, expected_effect."
)


def _key(action):
    return str(action.get("action_key", "")).lower()


def _blob(action):
    return _key(action) + " " + str(action.get("semantic_note", "")).lower()


def _norm_id(value):
    try:
        return int(value)
    except Exception:
        return str(value)


def _pick(actions, keywords, exclude=None):
    exclude = exclude or []
    for action in actions:
        b = _blob(action)
        if any(ex in b for ex in exclude):
            continue
        if any(kw in b for kw in keywords):
            return action
    return None


def _action_by_id(actions, action_id):
    try:
        aid = int(action_id)
    except Exception:
        return None
    for a in actions:
        if _norm_id(a.get("id")) == aid:
            return a
    return None


def _make_decision(action, reason, expected=""):
    return {
        "action_id": int(action["id"]),
        "reason": str(reason),
        "expected_effect": str(expected),
    }


def _valid(dec, total_action_count):
    if not isinstance(dec, dict):
        return False
    try:
        aid = int(dec.get("action_id"))
    except Exception:
        return False
    return 0 <= aid < total_action_count


def _leader_ids(s_state):
    return {
        _norm_id(u.get("id"))
        for u in (s_state.get("own_units") or [])
        if u.get("is_leader") or "leader" in str(u.get("type", "")).lower()
    }


def _filter_battle_hazards(actions, s_state, raw_context):
    lids = _leader_ids(s_state)
    tm = (raw_context.get("task_metrics") or {})
    h_cnt = tm.get("human_cnt")
    a_cnt = tm.get("ai_cnt")
    m_goal = (s_state.get("objective_metrics") or {}).get("mini_goal")
    premature_leader_kill = (
        isinstance(h_cnt, (int, float))
        and isinstance(a_cnt, (int, float))
        and isinstance(m_goal, (int, float))
        and a_cnt > 1
        and (h_cnt - (a_cnt - 1)) < m_goal
    )
    kept = []
    for a in actions:
        b = _blob(a)
        if "attack" in b and _norm_id(a.get("actor_id")) in lids:
            continue
        if premature_leader_kill and "attack" in b and "leader=true" in b:
            # Block assassinating the enemy Leader prematurely before clearing enemy troops!
            continue
        kept.append(a)
    return kept if kept else actions


def _prompt_for(task_type):
    if task_type == "development_build_city":
        return BUILD_PROMPT
    if task_type == "development_transport":
        return TRANSPORT_PROMPT
    if task_type == "diplomacy_trade_tech":
        return DIPLO_PROMPT
    if task_type == "battle_ancient_era":
        return BATTLE_PROMPT
    if task_type == "battle_defend_city":
        return DEFEND_PROMPT
    return SIMPLE_PROMPT


def _deterministic_decision(task_type, s_state, actions):
    if task_type == "development_build_city":
        bc = _pick(actions, ["build_city"])
        meets = bool((s_state.get("objective_metrics") or {}).get("meets_goal_now"))
        end = _pick(actions, ["end_turn"])
        uwml = s_state.get("units_with_moves_left") or []
        if bc is not None and meets:
            return bc, "Tile meets mini_goal: execute build_city immediately to win."
        if end is not None and not uwml:
            return end, "No movable units remain; advance turn."
        return None, None

    if task_type == "development_transport":
        # Only build_city when a Settler has actually landed outside our home city
        landed = [
            u for u in (s_state.get("own_units") or [])
            if u.get("type") == "Settlers" and not u.get("transported") and not u.get("in_own_city")
        ]
        bc = _pick(actions, ["build_city"])
        if bc is not None and landed:
            return bc, "Landed Settler outside home city: build_city immediately to win."
        end = _pick(actions, ["end_turn"])
        uwml = s_state.get("units_with_moves_left") or []
        if end is not None and not uwml:
            return end, "All units out of movement points; advance turn."
        return None, None

    if task_type == "diplomacy_trade_tech":
        info = s_state.get("diplomacy_info") or {}
        if info.get("accepted_counterparts_waiting_end_turn") and info.get("meets_both_accept_and_score_goal"):
            end = _pick(actions, ["end_turn"])
            if end is not None:
                return end, "Treaty accepted inside winning worth window; END_TURN to finalize."
        if info.get("meets_both_accept_and_score_goal") and not info.get("accepted_counterparts_waiting_end_turn"):
            acc = _pick(actions, ["accept_treaty"])
            if acc is not None:
                return acc, "Both AI acceptance and fairness goal are met; accept_treaty now."
        return None, None

    if task_type == "battle_ancient_era":
        end = _pick(actions, ["end_turn"])
        uwml = s_state.get("units_with_moves_left") or []
        if end is not None and not uwml:
            return end, "All units out of moves; advance turn."
        return None, None

    if task_type == "battle_defend_city":
        enemies = s_state.get("visible_enemy_units") or []
        if not enemies:
            fort = _pick(actions, ["fortify"])
            if fort is not None:
                return fort, "No visible enemies yet; fortify garrison defender."
            end = _pick(actions, ["end_turn"])
            if end is not None:
                return end, "City garrisoned and no visible enemy threat; advance turn."
        uwml = s_state.get("units_with_moves_left") or []
        end = _pick(actions, ["end_turn"])
        if end is not None and not uwml:
            return end, "No unit has moves left; advance turn."
        return None, None

    return None, None


class EvolvedWorkflow(BaseWorkflow):
    name = "td_aflow_r6_unlocked"

    def step(self, raw_context, total_action_count, llm_client, memory: EpisodeMemory, decision_id: str):
        ops = OperatorSuite(llm_client)
        s_state = symbolic_state_op(raw_context, memory)
        audit = expectation_audit_op(raw_context, s_state, memory)
        curated = curate_action_menu_op(raw_context, s_state, filter_irrelevant=True, memory=memory)
        actions = list(curated.get("curated_actions") or [])
        if not actions:
            curated = curate_action_menu_op(raw_context, s_state, filter_irrelevant=False, memory=memory)
            actions = list(curated.get("curated_actions") or [])

        task_type = str(s_state.get("task_type") or raw_context.get("task_type") or "")
        meta = {"workflow": self.name, "critic_triggered": False, "critic_revised": False}

        if not actions:
            return {"action_id": 0, "reason": "Fallback action.", "expected_effect": "Advance."}, meta
        if len(actions) == 1:
            return _make_decision(actions[0], "Single legal curated action available.", "Advance."), meta

        det_action, det_reason = _deterministic_decision(task_type, s_state, actions)
        if det_action is not None:
            return _make_decision(det_action, det_reason, "Deterministic invariant fast-path."), meta

        llm_actions = _filter_battle_hazards(actions, s_state, raw_context) if task_type == "battle_ancient_era" else list(actions)
        prompt = _prompt_for(task_type)
        payload = {
            "task_type": task_type,
            "objective": raw_context.get("objective_and_rules", ""),
            "turn_info": s_state.get("turn_info"),
            "task_battle_counts": {
                k: (raw_context.get("task_metrics") or {}).get(k)
                for k in ("human_cnt", "ai_cnt", "human_leader_alive", "ai_leader_alive")
                if (raw_context.get("task_metrics") or {}).get(k) is not None
            } or None,
            "objective_metrics": s_state.get("objective_metrics"),
            "warnings": s_state.get("invariant_warnings"),
            "audit": {
                "active_blockers": audit.get("active_blockers"),
                "expectation_mismatch_alert": audit.get("expectation_mismatch_alert"),
            },
            "own_units": s_state.get("own_units"),
            "units_with_moves_left": s_state.get("units_with_moves_left"),
            "own_settler_count": s_state.get("own_settler_count"),
            "visible_enemy_units": s_state.get("visible_enemy_units"),
            "own_cities": s_state.get("own_cities"),
            "visible_enemy_cities": s_state.get("visible_enemy_cities"),
            "diplomacy_info": s_state.get("diplomacy_info"),
            "exploration_memory": s_state.get("exploration_memory"),
            "curated_actions": llm_actions,
        }

        # Genuine Dual-Process Routing:
        # - Fast System-1 (non-thinking, 2048 cap) for routine scouting/marching when no enemies or complex trade/famine choices exist
        # - Deep System-2 (native thinking=enabled, 32768 cap) for Diplomacy, Cross-Sea Transport, & active combat engagements
        enemies_present = bool(s_state.get("visible_enemy_units"))
        has_attack_action = any("attack" in _blob(a) for a in llm_actions)
        needs_deep_thinking = (
            task_type in ("development_transport", "diplomacy_trade_tech")
            or (task_type in ("battle_ancient_era", "battle_defend_city") and (enemies_present or has_attack_action))
        ) and len(llm_actions) > 1

        if needs_deep_thinking:
            dec = ops.budget_safe_decide(
                node_name="td_r6_deep_" + task_type,
                system_prompt=prompt,
                payload=payload,
                total_action_count=total_action_count,
                effort="high",
                max_tokens=32768,
                decision_id=decision_id,
            )
        else:
            dec = ops.fast_system1_decide(
                node_name="td_r6_fast_" + task_type,
                system_prompt=prompt,
                payload=payload,
                total_action_count=total_action_count,
                max_tokens=2048,
                decision_id=decision_id,
            )

        if not _valid(dec, total_action_count):
            dec = _make_decision(llm_actions[0], "Fallback to first curated action.", "Continue.")

        # Symbolic safety guards + unlocked 32K System-2 Risk-Gate Critic
        risky, risk_reasons = is_high_risk_gate(raw_context, s_state, dec)
        if risky:
            meta["critic_triggered"] = True
            try:
                revised = ops.system2_gate_critic(
                    critic_prompt=CRITIC_PROMPT,
                    payload=payload,
                    candidate_decision=dec,
                    risk_reasons=risk_reasons,
                    total_action_count=total_action_count,
                    effort="high",
                    decision_id=decision_id,
                )
                if _valid(revised, total_action_count) and int(revised["action_id"]) != int(dec["action_id"]):
                    dec = revised
                    meta["critic_revised"] = True
            except Exception:
                pass

        return dec, meta
