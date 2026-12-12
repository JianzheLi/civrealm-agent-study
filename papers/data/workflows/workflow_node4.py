'''TD-AFlow Round 4: famine-safe transport FSM + balanced-worth diplomacy acceptance.'''
import json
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

TRANSPORT_PROMPT = '''You are controlling a settler-transport mission. NEVER choose join_city, unit_unload, or deboard. If build_city is available and the Settler is outside the home city, choose it immediately to win. If the Settler is still in the home city, evacuate it immediately (embark if available, otherwise a one-tile settler move) to avoid famine. If the Settler is transported, disembark it as soon as possible. If no unit has moves, END_TURN. Return ONLY JSON with action_id, reason, expected_effect.'''

DIPLO_PROMPT = '''You are controlling a diplomacy/tech-trade minitask with max_turn=3. Score rewards a balanced trade: aim for human_offered_worth within 2x of ai_requested_worth. Correct order: 1) if ai_requested_worth == 0 and no prior request, REQUEST a counterpart tech; 2) if human_offered_worth < ai_requested_worth, OFFER OUR tech (NEVER offer gold because it massively overshoots); 3) once min/human_offered_worth,ai_requested_worth >= 0.5, accept_treaty_<pid> once; 4) after acceptance, END_TURN so the AI executes it. Return ONLY JSON with action_id, reason, expected_effect, optional chat.'''

BATTLE_PROMPT = '''You are controlling combat in a Freeciv battle minitask. Keep your Leader protected behind Phalanx and Archers. If a visible enemy Leader exists, focus-fire it with attack actions. Move Phalanx and Archers together toward enemies or unexplored areas. If no attack or useful move exists, END_TURN. Return ONLY JSON with action_id, reason, expected_effect.'''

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


def _find_settler(s_state):
    for u in s_state.get('own_units') or []:
        type_str = str(u.get('type') or u.get('unit_type') or u.get('name') or '').lower()
        if bool(u.get('is_settler')) or 'settler' in type_str:
            return u
    return None


def _unit_actions(actions, unit):
    uid = unit.get('id')
    if uid is None:
        uid = unit.get('unit_id')
    if uid is None:
        return []
    out = []
    for a in actions:
        try:
            if a.get('actor_id') == uid or int(a.get('actor_id')) == int(uid):
                out.append(a)
        except Exception:
            if a.get('actor_id') == uid:
                out.append(a)
    return out


def _request_action(actions):
    for a in actions:
        blob = _blob(a)
        if 'request' in blob and 'offer' not in blob and 'accept' not in blob:
            return a
    return None


def _accept_action(actions):
    for a in actions:
        blob = _blob(a)
        if 'accept_treaty' in blob or 'accept treaty' in blob:
            return a
    return None


def _tech_offer(actions):
    for a in actions:
        blob = _blob(a)
        if 'offer' in blob and 'gold' not in blob and 'accept' not in blob:
            return a
    return None


def _any_offer(actions):
    for a in actions:
        blob = _blob(a)
        if 'offer' in blob and 'gold' not in blob and 'request' not in blob and 'accept' not in blob:
            return a
    return None


def _build_city_decision(actions, s_state):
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
    mv = _pick(actions, ['goto', 'move', 'explore'], exclude=['build_city'])
    if mv is not None:
        return mv, 'Explore toward a higher-yield city site before founding.'
    end = _pick(actions, ['end_turn'])
    uwml = s_state.get('units_with_moves_left') or []
    if end is not None and not uwml:
        return end, 'No unit has moves; end turn to refresh.'
    return None, None


def _transport_decision(actions, s_state):
    settler = _find_settler(s_state)
    if settler is not None:
        transported = bool(settler.get('transported'))
        in_home = bool(settler.get('in_own_city'))
        s_actions = _unit_actions(actions, settler) or actions

        if not transported and not in_home:
            bc = _pick(actions, ['build_city'])
            if bc is not None:
                return bc, 'Settler is outside the home city; choose build_city to win the mission.'

        if transported:
            dis = _pick(s_actions, ['disembark']) or _pick(actions, ['disembark'])
            if dis is not None:
                return dis, 'Disembark the Settler onto the shore to enable founding.'
            goto = _pick(s_actions, ['goto', 'move'], exclude=['disembark']) or _pick(actions, ['goto', 'move'], exclude=['disembark'])
            if goto is not None:
                return goto, 'Sail the transport toward land so the Settler can disembark.'
        elif in_home:
            emb = _pick(s_actions, ['embark']) or _pick(actions, ['embark'])
            if emb is not None:
                return emb, 'Embark the Settler immediately to escape the famine-prone home city.'
            mv = _pick(s_actions, ['goto', 'move', 'explore'], exclude=['disembark']) or _pick(actions, ['goto', 'move', 'explore'], exclude=['disembark'])
            if mv is not None:
                return mv, 'Move the Settler out of the home city before famine strikes.'

    emb = _pick(actions, ['embark'])
    if emb is not None:
        return emb, 'Embark the Settler to begin the crossing.'
    dis = _pick(actions, ['disembark'])
    if dis is not None:
        return dis, 'Disembark the Settler onto land.'
    goto = _pick(actions, ['goto', 'move'], exclude=['disembark', 'unit_unload', 'deboard'])
    if goto is not None:
        return goto, 'Move a unit to make progress toward founding.'
    end = _pick(actions, ['end_turn'])
    uwml = s_state.get('units_with_moves_left') or []
    if end is not None and not uwml:
        return end, 'No unit has moves left; end turn.'
    return None, None


def _diplomacy_decision(actions, s_state, audit):
    info = s_state.get('diplomacy_info') or {}
    accepted = info.get('accepted_counterparts_waiting_end_turn')
    end = _pick(actions, ['end_turn'])

    if accepted:
        if end is not None:
            return end, 'Treaty accepted; END_TURN so the AI executes it.'
        return None, None

    def num(v):
        try:
            return float(v)
        except Exception:
            return 0.0

    hw = num(info.get('human_offered_worth'))
    aw = num(info.get('ai_requested_worth'))
    tail = json.dumps(audit.get('recent_actions_tail') or []).lower()
    already_requested = 'request' in tail
    already_accepted = 'accept_treaty' in tail or 'accept treaty' in tail

    if already_accepted:
        if end is not None:
            return end, 'Treaty already accepted; end turn to finalize.'

    if aw <= 0 and not already_requested:
        req = _request_action(actions)
        if req is not None:
            return req, 'Request a counterpart tech to establish a proposal and raise ai_requested_worth.'

    if aw > 0:
        hi = max(hw, aw)
        lo = min(hw, aw)
        ratio = (lo / hi) if hi > 0 else 0.0
        if ratio >= 0.5:
            acc = _accept_action(actions)
            if acc is not None:
                return acc, 'Offer worth is within 2x of the AI request (ratio>=0.5); accept the treaty once.'
        if hw < aw:
            off = _tech_offer(actions) or _any_offer(actions)
            if off is not None:
                return off, 'Offer a tech (never gold) to bring our worth close to the AI request without overshooting.'
        else:
            acc = _accept_action(actions)
            if acc is not None:
                return acc, 'Offer worth already meets the request; accept the treaty once.'

    if aw <= 0 and already_requested:
        off = _tech_offer(actions) or _any_offer(actions)
        if off is not None:
            return off, 'Offer a tech to prompt the AI into making a request.'

    tr = (s_state.get('turn_info') or {}).get('turns_remaining')
    try:
        tr = int(tr)
    except Exception:
        tr = 99

    acc = _accept_action(actions)
    if acc is not None and tr <= 1:
        return acc, 'Final turn: accept the standing treaty to score what we can.'

    if end is not None and tr <= 0:
        return end, 'No turns remain; end turn.'
    return None, None


def _battle_decision(actions, s_state):
    attacks = [a for a in actions if 'attack' in _key(a) or 'attack' in _note(a)]
    if attacks:
        for action in attacks:
            if 'leader' in _note(action):
                return action, 'Focus-fire the enemy Leader.'
        return attacks[0], 'Attack a visible enemy unit.'
    end = _pick(actions, ['end_turn'])
    uwml = s_state.get('units_with_moves_left') or []
    if end is not None and not uwml:
        return end, 'No moves left; end turn.'
    mv = _pick(actions, ['goto', 'move', 'explore'], exclude=['end_turn', 'attack'])
    if mv is not None:
        return mv, 'Advance units toward enemies or unexplored territory.'
    return None, None


def _defend_decision(actions, s_state):
    fort = _pick(actions, ['fortify'])
    if fort is not None:
        return fort, 'Fortify an unfortified garrison defender.'
    end = _pick(actions, ['end_turn'])
    enemies = s_state.get('visible_enemy_units') or []
    if end is not None and not enemies:
        return end, 'No threat and garrison fortified; end turn cheaply.'
    uwml = s_state.get('units_with_moves_left') or []
    if end is not None and not uwml:
        return end, 'No moves left; end turn.'
    return None, None


def _controller_decision(task_type, s_state, actions, audit):
    if task_type == 'development_build_city':
        return _build_city_decision(actions, s_state)
    if task_type == 'development_transport':
        return _transport_decision(actions, s_state)
    if task_type == 'diplomacy_trade_tech':
        return _diplomacy_decision(actions, s_state, audit)
    if task_type == 'battle_ancient_era':
        return _battle_decision(actions, s_state)
    if task_type == 'battle_defend_city':
        return _defend_decision(actions, s_state)
    return None, None


class EvolvedWorkflow(BaseWorkflow):
    name = 'td_aflow_r4'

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

        det_action, det_reason = _controller_decision(task_type, s_state, actions, audit)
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
                node_name='td_r4_deliberate_' + task_type,
                system_prompt=prompt,
                payload=payload,
                total_action_count=total_action_count,
                effort='low',
                max_tokens=1536,
                decision_id=decision_id,
            )
        else:
            dec = ops.fast_system1_decide(
                node_name='td_r4_fast_' + task_type,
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
            if chosen is not None:
                blob = _blob(chosen)
                if 'join_city' in blob or 'unit_unload' in blob or 'deboard' in blob:
                    bc = _pick(actions, ['build_city'])
                    if bc is not None:
                        dec = _make_decision(bc, 'Blocked a Settler-consuming/return-to-city action; choose build_city instead.', 'New city founded.')
                    else:
                        alt = _pick(actions, ['embark', 'disembark', 'goto', 'move'], exclude=['unit_unload', 'deboard', 'join_city'])
                        if alt is not None:
                            dec = _make_decision(alt, 'Blocked a Settler-consuming action; keep the Settler progressing.', 'Settler keeps moving.')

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
