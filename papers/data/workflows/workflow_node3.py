'''TD-AFlow Round 3: deterministic task controllers + corrected build_city/transport/diplomacy mechanics.'''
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

TRANSPORT_PROMPT = '''You are controlling a settler-transport mission. Never choose join_city, unit_unload, deboard, or any action that consumes the last Settler in the home city. If build_city is available, choose it immediately because the Settler has landed outside the home city. Otherwise: if the Settler is not transported and embark is available, embark; if transported and disembark is available, disembark; else move the carrier with goto toward an unexplored or distant shore. If no unit has moves, END_TURN. Return ONLY JSON with action_id, reason, expected_effect.'''

DIPLO_PROMPT = '''You are controlling a diplomacy/tech-trade minitask with max_turn=3. NEVER choose END_TURN while useful diplomacy is possible, EXCEPT immediately after a treaty is accepted (accepted_counterparts_waiting_end_turn is non-empty) — then END_TURN so the AI executes it. Correct order: 1) if ai_requested_worth == 0, choose REQUEST counterpart tech; 2) if human_offered_worth < ai_requested_worth, choose OFFER OUR tech or gold; 3) once human_offered_worth >= ai_requested_worth, choose accept_treaty_<pid> ONCE; 4) after acceptance, choose END_TURN. Return ONLY JSON with action_id, reason, expected_effect, optional chat.'''

BATTLE_PROMPT = '''You are controlling combat in a Freeciv battle minitask. Use every unit that has moves. If a visible enemy Leader exists, focus-fire it with attack actions. Move Phalanx and Archers together toward enemies or unexplored areas; keep your Leader protected behind them. If no attack or useful move exists, END_TURN. Return ONLY JSON with action_id, reason, expected_effect.'''

DEFEND_PROMPT = '''You are defending your city. Keep defenders inside the city. Fortify any unfortified garrison unit. Only attack an adjacent besieger when safe and the city remains garrisoned. If all defenders are fortified and no immediate threat exists, choose END_TURN immediately to avoid wasting calls. Return ONLY JSON with action_id, reason, expected_effect.'''

CRITIC_PROMPT = '''You are a risk critic. Compare candidate_decision to symbolic_state and audit. If it violates a warning, consumes the last Settler, ends diplomacy prematurely, exposes the Leader, or leaves the city undefended, choose a better valid action_id from curated_actions. Return ONLY JSON with action_id, reason, expected_effect.'''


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


def _offer_action(actions):
    for action in actions:
        blob = _blob(action)
        if 'offer' in blob and 'tech' in blob:
            return action
    return _pick(actions, ['offer'])


def _deterministic_decision(task_type, s_state, actions):
    if task_type == 'development_build_city':
        bc = _pick(actions, ['build_city'])
        metrics = s_state.get('objective_metrics') or {}
        meets = bool(metrics.get('meets_goal_now'))
        tr = (s_state.get('turn_info') or {}).get('turns_remaining')
        try:
            tr = int(tr)
        except Exception:
            tr = 99
        if bc is not None and (meets or tr <= 1):
            return bc, 'Objective already met or final turn: choose build_city now.'
        end = _pick(actions, ['end_turn'])
        uwml = s_state.get('units_with_moves_left') or []
        if end is not None and not uwml:
            return end, 'No unit has moves left; end turn to refresh.'
        return None, None

    if task_type == 'development_transport':
        bc = _pick(actions, ['build_city'])
        if bc is not None:
            return bc, 'Settler has landed outside the home city: choose build_city immediately to win.'
        dis = _pick(actions, ['disembark'])
        if dis is not None:
            return dis, 'Disembark the Settler onto the shore.'
        emb = _pick(actions, ['embark'], exclude=['disembark'])
        if emb is not None:
            return emb, 'Embark the Settler onto the transport.'
        goto = _pick(actions, ['goto'])
        if goto is not None:
            return goto, 'Sail the carrier toward an unexplored or distant shore.'
        end = _pick(actions, ['end_turn'])
        uwml = s_state.get('units_with_moves_left') or []
        if end is not None and not uwml:
            return end, 'No moves left; end turn.'
        return None, None

    if task_type == 'diplomacy_trade_tech':
        info = s_state.get('diplomacy_info') or {}
        accepted = info.get('accepted_counterparts_waiting_end_turn')
        if accepted:
            end = _pick(actions, ['end_turn'])
            if end is not None:
                return end, 'Treaty accepted; END_TURN so the AI executes it.'
            return None, None
        try:
            hw = float(info.get('human_offered_worth') or 0)
        except Exception:
            hw = 0.0
        try:
            aw = float(info.get('ai_requested_worth') or 0)
        except Exception:
            aw = 0.0
        if aw > 0 and hw >= aw:
            acc = _pick(actions, ['accept_treaty'])
            if acc is not None:
                return acc, 'Offer worth meets request worth; accept the treaty once.'
        if aw <= 0:
            req = _pick(actions, ['request'])
            if req is not None:
                return req, 'Request a counterpart tech first to raise ai_requested_worth.'
        if aw > 0 and hw < aw:
            off = _offer_action(actions)
            if off is not None:
                return off, 'Offer tech/gold until human_offered_worth >= ai_requested_worth.'
        end = _pick(actions, ['end_turn'])
        tr = (s_state.get('turn_info') or {}).get('turns_remaining')
        try:
            tr = int(tr)
        except Exception:
            tr = 0
        non_end = [a for a in actions if 'end_turn' not in _key(a)]
        if end is not None and (tr <= 0 or not non_end):
            return end, 'No useful diplomacy action remains; end turn.'
        return None, None

    if task_type == 'battle_ancient_era':
        attacks = [a for a in actions if 'attack' in _key(a) or 'attack' in _note(a)]
        if attacks:
            for action in attacks:
                if 'leader' in _note(action):
                    return action, 'Focus-fire the enemy Leader with an attack.'
            return attacks[0], 'Attack a visible enemy unit.'
        end = _pick(actions, ['end_turn'])
        enemies = s_state.get('visible_enemy_units') or []
        uwml = s_state.get('units_with_moves_left') or []
        if end is not None and not enemies and not uwml:
            return end, 'No enemies visible and no moves left; end turn.'
        if end is not None and not uwml:
            return end, 'No moves left; end turn.'
        return None, None

    if task_type == 'battle_defend_city':
        fort = _pick(actions, ['fortify'])
        if fort is not None:
            return fort, 'Fortify an unfortified garrison defender.'
        end = _pick(actions, ['end_turn'])
        enemies = s_state.get('visible_enemy_units') or []
        if end is not None and not enemies:
            return end, 'No enemy threat and garrison is fortified; end turn cheaply.'
        uwml = s_state.get('units_with_moves_left') or []
        if end is not None and not uwml:
            return end, 'No moves left; end turn.'
        return None, None

    return None, None


class EvolvedWorkflow(BaseWorkflow):
    name = 'td_aflow_r3'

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
            'curated_actions': actions,
        }

        prompt = _prompt_for(task_type)
        needs_delib = task_type in ('battle_ancient_era', 'battle_defend_city', 'diplomacy_trade_tech') and len(actions) > 2
        if needs_delib:
            dec = ops.budget_safe_decide(
                node_name='td_r3_deliberate_' + task_type,
                system_prompt=prompt,
                payload=payload,
                total_action_count=total_action_count,
                effort='low',
                max_tokens=1536,
                decision_id=decision_id,
            )
        else:
            dec = ops.fast_system1_decide(
                node_name='td_r3_fast_' + task_type,
                system_prompt=prompt,
                payload=payload,
                total_action_count=total_action_count,
                max_tokens=512,
                decision_id=decision_id,
            )

        if not _valid(dec, total_action_count):
            dec = _make_decision(actions[0], 'Model output was missing or invalid; fallback to first curated action.', 'Avoid invalid action.')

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
                    dec = _make_decision(alt, 'Blocked premature build_city because objective is not met yet; reposition the Settler toward a higher-yield city site.', 'Move toward a better city site.')

        if task_type == 'development_transport':
            chosen = _action_by_id(actions, dec.get('action_id'))
            if chosen is not None and ('join_city' in _key(chosen) or 'join city' in _blob(chosen)):
                bc = _pick(actions, ['build_city'])
                if bc is not None:
                    dec = _make_decision(bc, 'Never consume the last Settler with join_city; choose build_city instead.', 'New city founded.')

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
