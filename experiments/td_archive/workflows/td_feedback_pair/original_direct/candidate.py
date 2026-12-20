'''TD-AFlow Round 5: LLM-driven navigation/combat/diplomacy selection with radar-aware payloads, famine-safe Settler evacuation, and worth-balanced diplomacy gating.'''
from civflow.workflows import BaseWorkflow
from civflow.operators import (
    EpisodeMemory,
    OperatorSuite,
    symbolic_state_op,
    expectation_audit_op,
    curate_action_menu_op,
    is_high_risk_gate,
)


SIMPLE_PROMPT = '''You control one civilization in a Freeciv minitask. Choose one valid action_id from curated_actions. Prefer actions that directly advance the native objective; do not waste moves. Return ONLY JSON with keys action_id, reason, expected_effect.'''

BUILD_PROMPT = '''You are founding a city. NEVER choose build_city unless objective_metrics.meets_goal_now is true OR turns_remaining <= 1. Otherwise move the Settler toward the highest-scoring known/unexplored tile using exploration_memory.best_visited or exploration_memory.top_nearby_known_land_tiles. Do not choose build_road, mine, plant, or cultivate. If the Settler has no moves, choose END_TURN. Return ONLY JSON with action_id, reason, expected_effect.'''

TRANSPORT_PROMPT = '''You are controlling a settler-transport mission. The Settler is in a home city and will die from famine if it stays too long, so you MUST get it out immediately by any means: (a) if build_city is available (Settler is outside own_cities), choose it immediately to win; (b) if an unboarded Settler has an embark action, choose embark; (c) if a Settler in the home city can make a one-tile move toward coast/land, move it away from the home city; (d) else sail the carrier with goto toward a target island where exploration_memory.top_nearby_known_land_tiles contains entries with near_own_city == False OR regional_radar where units show unexplored/distant land compass blocks. NEVER choose join_city, unit_unload, or deboard when it would consume the last Settler. NEVER disembark onto a near_own_city == True tile if distant land exists. Once the Settler is transported and disembark actions exist near a distant target island, choose disembark. If no unit has moves, END_TURN. Return ONLY JSON with action_id, reason, expected_effect.'''

DIPLO_PROMPT = '''You are controlling a diplomacy/tech-trade minitask with max_turn=3. A treaty is accepted ONLY when diplomacy_info.meets_both_accept_and_score_goal is true (human_offered_worth >= ai_requested_worth > 0 AND mini_score >= mini_goal). NEVER accept if human_offered_worth is much larger than ai_requested_worth (that crashes mini_score below 0.5 and fails natively). Correct order: 1) if accepted_counterparts_waiting_end_turn is non-empty -> END_TURN so the AI executes the accepted treaty; 2) pick ONE counterpart player id from diplomacy_info.dipl_states and stick to it; 3) if ai_requested_worth == 0, choose a request-type action (trade_tech_clause with direction=request or equivalent) targeting that same counterpart; 4) if human_offered_worth < ai_requested_worth, choose an offer action for an early-era (smaller tech id) tech so worth is comparable to ai_requested_worth, never a huge modern tech; 5) if mini_score < mini_goal because human_offered_worth is too high, request an ADDITIONAL counterpart tech from the same counterpart before accepting; 6) once meets_both_accept_and_score_goal is true, choose accept_treaty_<pid> ONCE; 7) immediately after acceptance choose END_TURN. Return ONLY JSON with action_id, reason, expected_effect, optional chat.'''

BATTLE_PROMPT = '''You are controlling combat in a Freeciv battle minitask (max_turn=50). Use every unit that has moves each turn. Rules: (1) NEVER move or attack with your own Leader-exposing units unless safe; keep own Leader 2+ tiles behind Phalanx/Archers and do not select an attack with own Leader as actor. (2) If visible_enemy_units is non-empty, focus-fire the enemy Leader with high-attack Archers/Phalanx if they are adjacent/close; otherwise concentrate attacks with Phalanx and Archers together to kill weakest enemy unit first. (3) If no enemies are visible, scout toward the compass direction from regional_radar where unexplored/distant land or enemies exist while keeping the army grouped. (4) If no attack or useful move exists, END_TURN. Return ONLY JSON with action_id, reason, expected_effect.'''

DEFEND_PROMPT = '''You are defending your city. Keep defenders inside the city. Fortify any unfortified garrison unit. Only attack an adjacent besieger when safe and the city remains garrisoned. If all defenders are fortified and no immediate threat exists, choose END_TURN immediately to avoid wasting calls. Return ONLY JSON with action_id, reason, expected_effect.'''

TURN_PLAN_PROMPT = '''Give a 1-sentence tactical plan for this turn given objective, turn_info, own_units, visible_enemy_units, and diplomacy_info. Focus on the single highest-value move (e.g., take the enemy Leader, land the Settler on a distant shore, balance the trade worth). Return ONLY one sentence of plain text.'''

CRITIC_PROMPT = '''You are a risk critic. Compare candidate_decision to symbolic_state and audit. If it violates a warning, consumes the last Settler, crashes mini_score (human_offered_worth >> ai_requested_worth), ends diplomacy prematurely, exposes the Leader, or leaves the city undefended, choose a better valid action_id from curated_actions. Return ONLY JSON with action_id, reason, expected_effect.'''


def _key(action):
    return str(action.get('action_key', '')).lower()


def _note(action):
    return str(action.get('semantic_note', '')).lower()


def _blob(action):
    return _key(action) + ' ' + _note(action)


def _pick(actions, keywords, exclude=None):
    exclude = exclude or []
    for action in actions:
        blob = _blob(action)
        if any(ex in blob for ex in exclude):
            continue
        if any(kw in blob for kw in keywords):
            return action
    return None


def _action_by_id(actions, action_id):
    try:
        aid = int(action_id)
    except Exception:
        return None
    for action in actions:
        try:
            if int(action.get('id')) == aid:
                return action
        except Exception:
            continue
    return None


def _make_decision(action, reason, expected=''):
    return {
        'action_id': int(action['id']),
        'reason': str(reason),
        'expected_effect': str(expected),
    }


def _valid(dec, total_action_count):
    if not isinstance(dec, dict):
        return False
    try:
        aid = int(dec.get('action_id'))
    except Exception:
        return False
    return 0 <= aid < total_action_count


def _prompt_for(task_type):
    if task_type == 'development_build_city':
        return BUILD_PROMPT
    if task_type == 'development_transport':
        return TRANSPORT_PROMPT
    if task_type == 'diplomacy_trade_tech':
        return DIPLO_PROMPT
    if task_type == 'battle_ancient_era':
        return BATTLE_PROMPT
    if task_type == 'battle_defend_city':
        return DEFEND_PROMPT
    return SIMPLE_PROMPT


def _select_embark_action(actions):
    return _pick(actions, ['embark'], exclude=['disembark'])


def _select_disembark_action(actions):
    return _pick(actions, ['disembark'])


def _select_build_city(actions):
    return _pick(actions, ['build_city'])


def _select_end_turn(actions):
    return _pick(actions, ['end_turn'])


def _select_join_city(actions):
    return _pick(actions, ['join_city', 'join city'])


def _deterministic_decision(task_type, s_state, actions):
    '''Only unambiguous one-way invariants belong here. Directional navigation,
    combat targeting, and diplomacy clause selection are delegated to LLMs.'''
    end_turn = _select_end_turn(actions)
    uwml = s_state.get('units_with_moves_left') or []

    if task_type == 'development_build_city':
        bc = _select_build_city(actions)
        metrics = s_state.get('objective_metrics') or {}
        meets = bool(metrics.get('meets_goal_now'))
        tr = (s_state.get('turn_info') or {}).get('turns_remaining')
        try:
            tr = int(tr)
        except Exception:
            tr = 99
        if bc is not None and (meets or tr <= 1):
            return bc, 'Objective already met or final turn: choose build_city now.'
        if end_turn is not None and not uwml:
            return end_turn, 'No unit has moves left; end turn to refresh.'
        return None, None

    if task_type == 'development_transport':
        bc = _select_build_city(actions)
        if bc is not None:
            # Settler has landed outside own_cities -> founding is strictly dominant.
            return bc, 'Settler has landed outside the home city: choose build_city immediately to win.'
        # Famine-safe evacuation: board an unboarded Settler at once.
        emb = _select_embark_action(actions)
        if emb is not None:
            return emb, 'Embark the unboarded Settler at once to stop the famine clock.'
        # If a Settler is inside a home city and an adjacent one-tile settler move exists,
        # the LLM should pick which direction; but when no disembark/goto applies and
        # only a settler move is possible, deterministic move is safer than idling.
        joins = _select_join_city(actions)
        if joins is not None:
            # Hard-block join_city when it would consume the last Settler.
            own_settlers = s_state.get('own_settler_count') or 0
            if own_settlers <= 1:
                # skip join_city and fall through to LLM or end_turn
                pass
        if end_turn is not None and not uwml:
            return end_turn, 'No moves left; end turn.'
        return None, None

    if task_type == 'diplomacy_trade_tech':
        info = s_state.get('diplomacy_info') or {}
        accepted = info.get('accepted_counterparts_waiting_end_turn')
        meets_both = bool(info.get('meets_both_accept_and_score_goal'))
        if accepted and meets_both and end_turn is not None:
            return end_turn, 'Treaty accepted with balanced worth; END_TURN so the AI executes it.'
        return None, None

    if task_type == 'battle_defend_city':
        fort = _pick(actions, ['fortify'])
        if fort is not None:
            return fort, 'Fortify an unfortified garrison defender.'
        enemies = s_state.get('visible_enemy_units') or []
        if end_turn is not None and not enemies:
            return end_turn, 'No enemy threat and garrison is fortified; end turn cheaply.'
        if end_turn is not None and not uwml:
            return end_turn, 'No moves left; end turn.'
        return None, None

    if task_type == 'battle_ancient_era':
        # Only END_TURN deterministically when nothing to do at all.
        enemies = s_state.get('visible_enemy_units') or []
        if end_turn is not None and not enemies and not uwml:
            return end_turn, 'No enemies visible and no moves left; end turn.'
        return None, None

    return None, None


def _postprocess_decision(task_type, s_state, actions, dec):
    '''Guardrail-level rewrites only for catastrophic directionality-free errors
    (e.g., premature build_city, join_city consuming the last Settler). Directional
    selection (goto/disembark/attack/diplomacy clause) stays LLM-driven.'''
    chosen = _action_by_id(actions, dec.get('action_id'))
    if chosen is None:
        return dec

    if task_type == 'development_build_city':
        metrics = s_state.get('objective_metrics') or {}
        meets = bool(metrics.get('meets_goal_now'))
        tr = (s_state.get('turn_info') or {}).get('turns_remaining')
        try:
            tr = int(tr)
        except Exception:
            tr = 99
        if 'build_city' in _key(chosen) and not meets and tr > 1:
            alt = _pick(actions, ['goto', 'move', 'explore'])
            if alt is None:
                alt = next((a for a in actions if 'end_turn' not in _key(a) and 'build_city' not in _key(a)), None)
            if alt is not None:
                dec = _make_decision(alt, 'Blocked premature build_city because objective is not met yet; reposition the Settler toward a higher-yield site.', 'Move toward a better city site.')
        return dec

    if task_type == 'development_transport':
        if 'join_city' in _key(chosen) or 'join city' in _blob(chosen):
            own_settlers = s_state.get('own_settler_count') or 0
            if own_settlers <= 1:
                bc = _select_build_city(actions)
                if bc is not None:
                    return _make_decision(bc, 'Never consume the last Settler with join_city; choose build_city instead.', 'New city founded.')
                emb = _select_embark_action(actions)
                if emb is not None:
                    return _make_decision(emb, 'Never consume the last Settler; embark to evacuate from home city.', 'Settler boards transport.')
                alt = next((a for a in actions if 'end_turn' not in _key(a) and 'join_city' not in _key(a)), None)
                if alt is not None:
                    return _make_decision(alt, 'Blocked join_city that would consume the last Settler.', 'Preserve last Settler.')
        return dec

    if task_type == 'diplomacy_trade_tech':
        info = s_state.get('diplomacy_info') or {}
        meets_both = bool(info.get('meets_both_accept_and_score_goal'))
        if 'accept_treaty' in _key(chosen) and not meets_both:
            try:
                hw = float(info.get('human_offered_worth') or 0)
                aw = float(info.get('ai_requested_worth') or 0)
            except Exception:
                hw, aw = 0.0, 0.0
            # If ai_requested_worth is 0, we must request a counterpart tech first.
            if aw <= 0:
                req = _pick(actions, ['request'])
                if req is not None:
                    return _make_decision(req, 'Cannot accept an unbalanced 0-request treaty; request a counterpart tech first.', 'Raise ai_requested_worth.')
            # If human_offered_worth too high relative to ai_requested_worth, request more from AI.
            if aw > 0 and hw > 2.0 * aw:
                req = _pick(actions, ['request'])
                if req is not None:
                    return _make_decision(req, 'Offer is too lopsided (would crash mini_score); request an additional counterpart tech from the same partner.', 'Balance trade worth.')
            # Otherwise defer to LLM for non-accept action; if nothing else exists, END_TURN is bad.
            alt = next((a for a in actions if 'accept_treaty' not in _key(a) and 'end_turn' not in _key(a)), None)
            if alt is not None:
                return _make_decision(alt, 'Blocked premature/or-unbalanced treaty acceptance; choose a diplomacy action instead.', 'Keep balancing trade.')
        return dec

    if task_type == 'battle_ancient_era':
        # Weak guardrail: never let own Leader be the attacker if a non-leader attacker exists.
        if 'attack' in _key(chosen) and 'leader' in _note(chosen):
            # Heuristic: if note says own leader is actor, swap.
            actor_type = str(chosen.get('actor_type', '')).lower()
            if 'leader' in actor_type:
                alt = next((a for a in actions if 'attack' in _key(a) and str(a.get('actor_type', '')).lower() != 'leader'), None)
                if alt is not None:
                    return _make_decision(alt, 'Own Leader should not expose itself; use a Phalanx/Archer attacker instead.', 'Preserve the Leader.')
        return dec

    return dec


class EvolvedWorkflow(BaseWorkflow):
    name = 'td_aflow_r5'

    def step(self, raw_context, total_action_count, llm_client, memory: EpisodeMemory, decision_id: str):
        ops = OperatorSuite(llm_client)
        s_state = symbolic_state_op(raw_context, memory)
        audit = expectation_audit_op(raw_context, s_state, memory)
        curated = curate_action_menu_op(raw_context, s_state, filter_irrelevant=True)
        actions = list(curated.get('curated_actions') or [])
        if not actions:
            curated = curate_action_menu_op(raw_context, s_state, filter_irrelevant=False)
            actions = list(curated.get('curated_actions') or [])

        task_type = str(s_state.get('task_type') or raw_context.get('task_type') or '')
        turn_info = s_state.get('turn_info') or {}
        warnings = list(s_state.get('invariant_warnings') or [])
        meta = {'workflow': self.name, 'critic_triggered': False, 'critic_revised': False}

        if not actions:
            return {
                'action_id': 0,
                'reason': 'No curated action available; fallback to first native action.',
                'expected_effect': 'Continue episode.',
            }, meta

        if len(actions) == 1:
            only = actions[0]
            return _make_decision(only, 'Only one curated action is available; select it to avoid invalid choice.', 'Episode advances without invalid action.'), meta

        det_action, det_reason = _deterministic_decision(task_type, s_state, actions)
        if det_action is not None:
            return _make_decision(det_action, det_reason, 'Deterministic task-controller chose a safe high-progress action.'), meta

        # Per-turn cheap tactical plan for complex tasks (one call at boundary of new turn).
        turn_plan = ''
        if task_type in ('battle_ancient_era', 'development_transport', 'diplomacy_trade_tech') and turn_info.get('is_new_turn'):
            try:
                turn_plan = ops.tactical_turn_planner(
                    system_prompt=TURN_PLAN_PROMPT,
                    s_state=s_state,
                    audit=audit,
                    objective=raw_context.get('objective_and_rules', ''),
                    decision_id=decision_id,
                ) or ''
            except Exception:
                turn_plan = ''

        payload = {
            'task_type': task_type,
            'objective': raw_context.get('objective_and_rules', ''),
            'turn_plan': turn_plan,
            'turn_info': turn_info,
            'objective_metrics': s_state.get('objective_metrics'),
            'warnings': warnings,
            'audit': {
                'active_blockers': audit.get('active_blockers'),
                'expectation_mismatch_alert': audit.get('expectation_mismatch_alert'),
                'recent_actions_tail': audit.get('recent_actions_tail'),
            },
            'own_units': s_state.get('own_units'),
            'units_with_moves_left': s_state.get('units_with_moves_left'),
            'own_settler_count': s_state.get('own_settler_count'),
            'visible_enemy_units': s_state.get('visible_enemy_units'),
            'own_cities': s_state.get('own_cities'),
            'visible_enemy_cities': s_state.get('visible_enemy_cities'),
            'diplomacy_info': s_state.get('diplomacy_info'),
            'exploration_memory': s_state.get('exploration_memory'),
            'history_tail': (raw_context.get('history') or [])[-4:],
            'curated_actions': actions,
        }

        prompt = _prompt_for(task_type)
        # Only genuine multi-option tactical/diplomatic moments require budget-safe deliberation.
        needs_delib = (
            task_type in ('battle_ancient_era', 'diplomacy_trade_tech')
            and len(actions) > 2
            and (
                (task_type == 'battle_ancient_era' and bool(s_state.get('visible_enemy_units')))
                or (task_type == 'diplomacy_trade_tech' and not bool((s_state.get('diplomacy_info') or {}).get('meets_both_accept_and_score_goal')))
            )
        )
        if needs_delib:
            dec = ops.budget_safe_decide(
                node_name='td_r5_deliberate_' + task_type,
                system_prompt=prompt,
                payload=payload,
                total_action_count=total_action_count,
                effort='low',
                max_tokens=1536,
                decision_id=decision_id,
            )
        else:
            dec = ops.fast_system1_decide(
                node_name='td_r5_fast_' + task_type,
                system_prompt=prompt,
                payload=payload,
                total_action_count=total_action_count,
                max_tokens=512,
                decision_id=decision_id,
            )

        if not _valid(dec, total_action_count):
            dec = _make_decision(actions[0], 'Model output was missing or invalid; fallback to first curated action.', 'Avoid invalid action.')

        dec = _postprocess_decision(task_type, s_state, actions, dec)

        try:
            risky, risk_reasons = is_high_risk_gate(raw_context, s_state, dec)
        except Exception:
            risky, risk_reasons = False, []
        if risky:
            meta['critic_triggered'] = True
            try:
                revised = ops.system2_gate_critic(
                    critic_prompt=CRITIC_PROMPT,
                    payload=payload,
                    candidate_decision=dec,
                    risk_reasons=risk_reasons,
                    total_action_count=total_action_count,
                    effort='low',
                    decision_id=decision_id,
                )
                if _valid(revised, total_action_count) and int(revised.get('action_id')) != int(dec.get('action_id')):
                    dec = revised
                    meta['critic_revised'] = True
            except Exception:
                pass

        if not isinstance(dec.get('reason'), str) or not dec.get('reason'):
            dec['reason'] = 'Selected a valid curated action to advance the native objective.'
        return dec, meta
