'''TD-AFlow Round 5: famine-safe transport, worth-balanced diplomacy, leader-safe combat.'''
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

BUILD_PROMPT = '''You are founding a city. NEVER choose build_city unless objective_metrics.meets_goal_now is true OR turns_remaining <= 1. Otherwise move the Settler toward the highest-scoring known/unexplored tile using best_visited or top_nearby_known_land_tiles. Do not choose build_road, mine, plant, or cultivate. If the Settler has no moves, choose END_TURN. Return ONLY JSON with action_id, reason, expected_effect.'''

TRANSPORT_PROMPT = '''You are controlling a settler-transport mission. Priority: 1) If build_city is available, choose it immediately (Settler has landed outside the home city). 2) If an unboarded Settler can embark, choose embark. 3) If a Settler is still inside the home city and has moves, move it OUT toward a land tile or your transport; NEVER choose END_TURN while that Settler is inside the home city and a non-END action exists. 4) If the Settler is onboard, sail with goto toward compass directions where exploration_memory.top_nearby_known_land_tiles has near_own_city == false or regional_radar shows Grassland/Plains/Forest/Hills; do NOT sail toward the home-city shore. 5) If adjacent to target land and disembark is available, disembark onto target land (near_own_city == false preferred). Never choose join_city, unit_unload, or deboard. END_TURN only when no unit has moves and no Settler evacuation is possible. Return ONLY JSON with action_id, reason, expected_effect.'''

TRANSPORT_EVAC_PROMPT = '''Famine risk: a Settler is still inside the home city. You MUST move it out now. If embark for the Settler is available, embark. Otherwise choose a valid move/goto for the Settler actor toward a land tile or transport. NEVER choose END_TURN, join_city, unit_unload, or deboard while a non-END action exists. Return ONLY JSON with action_id, reason, expected_effect.'''

DIPLO_PROMPT = '''You are controlling a diplomacy/tech-trade minitask with max_turn=3. Accept requires BOTH: (1) human_offered_worth >= ai_requested_worth > 0, AND (2) objective_metrics.mini_score >= objective_metrics.mini_goal. NEVER accept if mini_score < mini_goal. If ai_requested_worth == 0, request a counterpart tech from ONE counterpart. If human_offered_worth < ai_requested_worth, offer a comparable-worth tech (smaller tech id = earlier era = smaller worth) or modest gold. If human_offered_worth is too high so mini_score < mini_goal, request an additional tech from the SAME counterpart BEFORE accepting; do not offer more. Stick to ONE counterpart pid. Never END_TURN while turns_remaining > 0 and useful diplomacy is possible, EXCEPT after accepted_counterparts_waiting_end_turn is non-empty and meets_both_accept_and_score_goal is true. Return ONLY JSON with action_id, reason, expected_effect, optional chat.'''

BATTLE_PROMPT = '''You are controlling combat in a Freeciv battle minitask. Your own Leader must NEVER attack. Keep your Leader 2+ tiles behind Phalanx/Archers. Use attack actions ONLY with non-Leader units. If a visible enemy Leader exists, focus-fire it with Archers/Phalanx when safe; otherwise attack the weakest enemy. Move Phalanx and Archers together toward enemies or unexplored areas using regional_radar. If no attack or useful move exists, END_TURN. Return ONLY JSON with action_id, reason, expected_effect.'''

DEFEND_PROMPT = '''You are defending your city. Keep defenders inside the city. Fortify any unfortified garrison unit. Only attack an adjacent besieger when safe and the city remains garrisoned. If all defenders are fortified and no immediate threat exists, choose END_TURN immediately to avoid wasting calls. Return ONLY JSON with action_id, reason, expected_effect.'''

CRITIC_PROMPT = '''You are a risk critic. Compare candidate_decision to symbolic_state and audit. If it violates a warning, consumes the last Settler, ends diplomacy prematurely, accepts an unbalanced treaty, exposes the Leader, or leaves the city undefended, choose a better valid non-forbidden action_id from curated_actions. Return ONLY JSON with action_id, reason, expected_effect.'''


def _key(action):
    return str(action.get('action_key', '')).lower()


def _note(action):
    return str(action.get('semantic_note', '')).lower()


def _blob(action):
    return _key(action) + ' ' + _note(action)


def _norm_id(value):
    try:
        return int(value)
    except Exception:
        return str(value)


def _unit_id(unit):
    for key in ('unit_id', 'id', 'actor_id'):
        if key in unit:
            return _norm_id(unit.get(key))
    return None


def _action_actor_id(action):
    if 'actor_id' in action:
        return _norm_id(action.get('actor_id'))
    return None


def _unit_type_blob(unit):
    return (str(unit.get('type', '')) + ' ' + str(unit.get('unit_type', '')) + ' ' + str(unit.get('name', ''))).lower()


def _is_settler_unit(unit):
    return bool(unit.get('is_settler')) or 'settler' in _unit_type_blob(unit)


def _is_leader_unit(unit):
    return bool(unit.get('is_leader')) or 'leader' in _unit_type_blob(unit)


def _leader_ids(s_state):
    ids = set()
    for unit in s_state.get('own_units') or []:
        if _is_leader_unit(unit):
            uid = _unit_id(unit)
            if uid is not None:
                ids.add(uid)
    return ids


def _settler_in_city(s_state):
    cities = s_state.get('own_cities') or []
    settler_ids = set()
    for unit in s_state.get('own_units') or []:
        if _is_settler_unit(unit):
            uid = _unit_id(unit)
            if uid is not None:
                settler_ids.add(uid)
            if bool(unit.get('in_city')) or bool(unit.get('inside_city')):
                return True
    if not cities or not settler_ids:
        return False
    city_set = set()
    for city in cities:
        for key in ('city_id', 'id'):
            if key in city:
                city_set.add(_norm_id(city.get(key)))
    for unit in s_state.get('own_units') or []:
        if _is_settler_unit(unit):
            for key in ('in_city_id', 'city_id'):
                if key in unit and _norm_id(unit.get(key)) in city_set:
                    return True
    return False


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


def _deterministic_decision(task_type, s_state, actions):
    if task_type == 'development_build_city':
        bc = _pick(actions, ['build_city'])
        metrics = s_state.get('objective_metrics') or {}
        meets = bool(metrics.get('meets_goal_now'))
        end = _pick(actions, ['end_turn'])
        uwml = s_state.get('units_with_moves_left') or []
        if bc is not None and meets:
            return bc, 'Objective already met: build_city now.'
        if end is not None and not uwml:
            return end, 'No unit has moves left; end turn.'
        return None, None

    if task_type == 'development_transport':
        bc = _pick(actions, ['build_city'])
        if bc is not None:
            return bc, 'Settler has landed outside the home city: build_city now to win.'
        in_city = _settler_in_city(s_state)
        if in_city:
            emb = _pick(actions, ['embark'], exclude=['disembark'])
            if emb is not None:
                return emb, 'Settler in home city can embark; embark to escape famine.'
            return None, None
        return None, None

    if task_type == 'diplomacy_trade_tech':
        info = s_state.get('diplomacy_info') or {}
        accepted = info.get('accepted_counterparts_waiting_end_turn')
        meets_both = bool(info.get('meets_both_accept_and_score_goal'))
        if accepted and meets_both:
            end = _pick(actions, ['end_turn'])
            if end is not None:
                return end, 'Treaty accepted and goal met; END_TURN so the AI executes it.'
        return None, None

    if task_type == 'battle_ancient_era':
        end = _pick(actions, ['end_turn'])
        uwml = s_state.get('units_with_moves_left') or []
        enemies = s_state.get('visible_enemy_units') or []
        if end is not None and not uwml and not enemies:
            return end, 'No enemies and no moves left; end turn.'
        return None, None

    if task_type == 'battle_defend_city':
        fort = _pick(actions, ['fortify'])
        if fort is not None:
            return fort, 'Fortify an unfortified garrison defender.'
        end = _pick(actions, ['end_turn'])
        enemies = s_state.get('visible_enemy_units') or []
        if end is not None and not enemies:
            return end, 'No enemy threat and garrison fortified; end turn cheaply.'
        uwml = s_state.get('units_with_moves_left') or []
        if end is not None and not uwml:
            return end, 'No moves left; end turn.'
        return None, None

    return None, None


def _filter_leader_attacks(actions, s_state):
    leader_ids = _leader_ids(s_state)
    if not leader_ids:
        return actions
    kept = []
    for action in actions:
        blob = _blob(action)
        aid = _action_actor_id(action)
        if 'attack' in blob and aid is not None and aid in leader_ids:
            continue
        kept.append(action)
    return kept if kept else actions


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
            return _make_decision(only, 'Only one curated action is available; select it.', 'Episode advances.'), meta

        det_action, det_reason = _deterministic_decision(task_type, s_state, actions)
        if det_action is not None:
            return _make_decision(det_action, det_reason, 'Deterministic invariant fast-path.'), meta

        llm_actions = list(actions)
        if task_type == 'battle_ancient_era':
            llm_actions = _filter_leader_attacks(actions, s_state)

        in_city_famine = task_type == 'development_transport' and _settler_in_city(s_state)

        payload = {
            'task_type': task_type,
            'objective': raw_context.get('objective_and_rules', ''),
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
            'curated_actions': llm_actions,
        }

        if in_city_famine:
            prompt = TRANSPORT_EVAC_PROMPT
        else:
            prompt = _prompt_for(task_type)

        needs_delib = task_type in ('battle_ancient_era', 'battle_defend_city', 'diplomacy_trade_tech') and len(llm_actions) > 2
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
            dec = _make_decision(llm_actions[0], 'Model output missing/invalid; fallback to first curated action.', 'Avoid invalid action.')

        if task_type == 'development_build_city':
            metrics = s_state.get('objective_metrics') or {}
            meets = bool(metrics.get('meets_goal_now'))
            tr = (s_state.get('turn_info') or {}).get('turns_remaining')
            try:
                tr = int(tr)
            except Exception:
                tr = 99
            chosen = _action_by_id(actions, dec.get('action_id'))
            if chosen is not None and 'build_city' in _key(chosen) and not meets and tr > 1:
                alt = _pick(actions, ['goto', 'move', 'explore'])
                if alt is None:
                    alt = next((a for a in actions if 'end_turn' not in _key(a) and 'build_city' not in _key(a)), None)
                if alt is not None:
                    dec = _make_decision(alt, 'Blocked premature build_city; reposition Settler toward a better site.', 'Move toward a better site.')

        if task_type == 'development_transport':
            chosen = _action_by_id(actions, dec.get('action_id'))
            if chosen is not None and ('join_city' in _key(chosen) or 'join city' in _blob(chosen)):
                bc = _pick(actions, ['build_city'])
                if bc is not None:
                    dec = _make_decision(bc, 'Never consume the last Settler via join_city; build_city instead.', 'New city founded.')
            elif in_city_famine and chosen is not None and 'end_turn' in _key(chosen):
                non_end = [a for a in llm_actions if 'end_turn' not in _key(a)]
                move = _pick(non_end, ['embark', 'goto', 'move']) or (non_end[0] if non_end else None)
                if move is not None:
                    dec = _make_decision(move, 'Blocked END_TURN: Settler still in home city; evacuate it to avoid famine.', 'Settler leaves city before famine.')

        if task_type == 'diplomacy_trade_tech':
            info = s_state.get('diplomacy_info') or {}
            chosen = _action_by_id(actions, dec.get('action_id'))
            if chosen is not None and 'accept_treaty' in _key(chosen):
                meets_both = bool(info.get('meets_both_accept_and_score_goal'))
                worth_ok = bool(info.get('worth_balance_ok_for_ai_accept'))
                score_ok = bool(info.get('score_ratio_meets_goal'))
                if not (meets_both or (worth_ok and score_ok)):
                    if not score_ok:
                        req = _pick(actions, ['request'])
                        if req is not None:
                            dec = _make_decision(req, 'Blocked accept: mini_score < mini_goal; request an additional tech from the same counterpart.', 'Raises ai_worth, balances score ratio.')
                    else:
                        off = _pick(actions, ['offer'])
                        if off is not None:
                            dec = _make_decision(off, 'Blocked accept: worth unbalanced; offer a comparable-worth tech first.', 'Balances worth so AI accepts.')
            elif chosen is not None and 'end_turn' in _key(chosen):
                accepted = info.get('accepted_counterparts_waiting_end_turn')
                meets_both = bool(info.get('meets_both_accept_and_score_goal'))
                try:
                    tr = int((s_state.get('turn_info') or {}).get('turns_remaining') or 0)
                except Exception:
                    tr = 0
                if not (accepted and meets_both) and tr > 0:
                    non_end = [a for a in llm_actions if 'end_turn' not in _key(a)]
                    move = _pick(non_end, ['request']) or _pick(non_end, ['offer']) or (non_end[0] if non_end else None)
                    if move is not None:
                        dec = _make_decision(move, 'Blocked premature END_TURN; propose request/offer to reach the score goal.', 'Advance diplomacy before ending.')

        if task_type == 'battle_ancient_era':
            chosen = _action_by_id(actions, dec.get('action_id'))
            if chosen is not None and 'attack' in _blob(chosen):
                leader_ids = _leader_ids(s_state)
                aid = _action_actor_id(chosen)
                if aid is not None and aid in leader_ids:
                    non_leader_attack = None
                    for a in llm_actions:
                        b = _blob(a)
                        a_id = _action_actor_id(a)
                        if 'attack' in b and (a_id is None or a_id not in leader_ids):
                            non_leader_attack = a
                            break
                    if non_leader_attack is not None:
                        dec = _make_decision(non_leader_attack, 'Redirected Leader attack to a non-Leader attacker; keep Leader safe.', 'Attack with a combat unit.')
                    else:
                        safe = _pick(llm_actions, ['goto', 'move', 'end_turn'])
                        if safe is not None:
                            dec = _make_decision(safe, 'Prevented own Leader attack; Leader stays behind.', 'Leader repositions safely.')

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
