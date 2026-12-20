'''TD-AFlow Round 5: LLM-driven directional navigation, coordinated battle targeting, and worth-balanced diplomacy.'''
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

BUILD_PROMPT = '''You are founding a city. NEVER choose build_city unless objective_metrics.meets_goal_now is true OR turns_remaining <= 1. Otherwise move the Settler toward the highest-scoring known/unexplored tile using best_visited or top_nearby_known_land_tiles; pick the specific goto_* direction that improves tile score. Do not choose build_road, mine, plant, or cultivate. If the Settler has no moves, choose END_TURN. Return ONLY JSON with action_id, reason, expected_effect.'''

TRANSPORT_PROMPT = '''You are controlling a settler-transport mission to found a new city on a distant island. RULES:
- NEVER choose join_city, unit_unload, deboard, or any action that consumes or returns the last Settler to the home city.
- If build_city is available, choose it immediately because the Settler has landed outside the home city.
- Otherwise the Settler must NOT idle in the home city (famine kills it on turn 3): if a settler move/embark/board action is available, take it. If the Settler is already transported, use the carrier's goto_* to sail directly toward target land where exploration_memory.top_nearby_known_land_tiles has near_own_city == false, or toward a compass direction in own_units[].regional_radar showing Grassland/Plains/Forest/Hills/Unexplored. Prefer the shortest route to distant land; avoid directions showing only ocean.
- In development_transport, when settled on a distant target, disembark onto land then build_city.
- If no unit has moves, END_TURN. Return ONLY JSON with action_id, reason, expected_effect.'''

DIPLO_PROMPT = '''You are controlling a diplomacy/tech-trade minitask with max_turn=3. Both conditions must hold before accepting a treaty: (1) human_offered_worth >= ai_requested_worth > 0, and (2) mini_score >= mini_goal (target 0.5). Offering a very high-worth tech crashes mini_score below mini_goal and fails the mission. Use ONE counterpart <pid> (actor_id). Order of operations:
1) If ai_requested_worth == 0, choose REQUEST from the counterpart (prefer a smaller/earlier tech or a combo that raises ai_requested_worth near the goal).
2) If human_offered_worth < ai_requested_worth, choose OFFER a comparable-worth tech (prefer earlier-era / smaller tech ids) — never offer a massive modern tech worth tens of thousands to cheap techs.
3) If human_offered_worth > 2*ai_requested_worth (mini_score < 0.5), do NOT accept; first REQUEST an additional counterpart tech to raise ai_requested_worth.
4) When human_offered_worth >= ai_requested_worth > 0 AND mini_score >= mini_goal, choose accept_treaty_<pid> ONCE.
5) After acceptance (accepted_counterparts_waiting_end_turn non-empty), choose END_TURN so the AI executes it.
Return ONLY JSON with action_id, reason, expected_effect, optional chat.'''

BATTLE_PROMPT = '''You are controlling combat in a Freeciv battle minitask. Use your units together:
- NEVER make your own Leader (own_units[].is_leader == true) attack unless it is the only unit left and victory is otherwise lost; keep the Leader 2+ tiles behind the front line.
- If visible enemy Leader exists and an attack action targets it, focus-fire it with your strongest Archers/Phalanx (highest attack strength).
- Otherwise target the weakest adjacent enemy unit with your strongest available attacker, and move Phalanx/Archers together toward enemies or unexplored land via goto_* while keeping the Leader protected.
- If no attack or useful move exists, choose END_TURN. Return ONLY JSON with action_id, reason, expected_effect.'''

DEFEND_PROMPT = '''You are defending your city. Keep defenders inside the city. Fortify any unfortified garrison unit. Only attack an adjacent besieger when safe and the city remains garrisoned. If all defenders are fortified and no immediate threat exists, choose END_TURN immediately to avoid wasting calls. Return ONLY JSON with action_id, reason, expected_effect.'''

CRITIC_PROMPT = '''You are a risk critic. Compare candidate_decision to symbolic_state and audit. If it violates a warning, consumes the last Settler, ends diplomacy prematurely or accepts an unbalanced treaty (mini_score < mini_goal), exposes or attacks with the Leader, or leaves the city undefended, choose a better valid action_id from curated_actions. Return ONLY JSON with action_id, reason, expected_effect.'''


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


def _is_leader_unit(unit):
    try:
        return bool(unit.get('is_leader')) or 'leader' in str(unit.get('unit_type') or unit.get('type') or '').lower()
    except Exception:
        return False


def _is_own_leader_action(action, own_units):
    try:
        actor_type = str(action.get('actor_type') or '').lower()
        actor_id = str(action.get('actor_id') or '')
    except Exception:
        return False
    if actor_type and 'unit' not in actor_type:
        return False
    for u in own_units or []:
        if _is_leader_unit(u) and str(u.get('id') or u.get('unit_id') or '') == actor_id:
            return True
    return False


def _waiting_evacuation(s_state, actions):
    '''Detect if the last Settler is in the home city and needs to leave.'''
    own_cities = s_state.get('own_cities') or []
    if not own_cities:
        return False
    settler_count = int(s_state.get('own_settler_count') or 0)
    if settler_count <= 0:
        return False
    units = s_state.get('own_units') or []
    for u in units:
        blob = (str(u.get('unit_type') or u.get('type') or '') + ' ' + str(u.get('name') or '')).lower()
        if 'settler' in blob:
            if u.get('carried') or u.get('transported') or u.get('on_board'):
                return False
            in_city = bool(u.get('in_city') or u.get('at_city') or u.get('inside_city'))
            if not in_city:
                return False
    return any('embark' in _blob(a) or 'move' in _key(a) for a in actions)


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
        emb = _pick(actions, ['embark'], exclude=['disembark'])
        if emb is not None:
            return emb, 'Unboarded Settler can board its transport; embark now.'
        dis = _pick(actions, ['disembark'])
        if dis is not None:
            return dis, 'Settler is transported and can disembark onto the shore; disembark now.'
        end = _pick(actions, ['end_turn'])
        uwml = s_state.get('units_with_moves_left') or []
        if end is not None and not uwml:
            return end, 'No moves left; end turn.'
        return None, None

    if task_type == 'diplomacy_trade_tech':
        info = s_state.get('diplomacy_info') or {}
        accepted = info.get('accepted_counterparts_waiting_end_turn')
        metrics = s_state.get('objective_metrics') or {}
        if accepted and bool(info.get('meets_both_accept_and_score_goal')):
            end = _pick(actions, ['end_turn'])
            if end is not None:
                return end, 'Treaty accepted with score goal met; END_TURN so the AI executes it.'
        try:
            hw = float(info.get('human_offered_worth') or 0)
            aw = float(info.get('ai_requested_worth') or 0)
        except Exception:
            hw, aw = 0.0, 0.0
        try:
            ms = float(metrics.get('mini_score') or 0)
            mg = float(metrics.get('mini_goal') or 0.5)
        except Exception:
            ms, mg = 0.0, 0.5
        if aw > 0 and hw >= aw and ms >= mg:
            acc = _pick(actions, ['accept_treaty'])
            if acc is not None:
                return acc, 'Both accept-worth and mini_score goals are satisfied; accept the treaty once.'
        end = _pick(actions, ['end_turn'])
        non_end = [a for a in actions if 'end_turn' not in _key(a)]
        tr = (s_state.get('turn_info') or {}).get('turns_remaining')
        try:
            tr = int(tr)
        except Exception:
            tr = 0
        if end is not None and (tr <= 0 or not non_end):
            return end, 'No useful diplomacy action remains; end turn.'
        return None, None

    if task_type == 'battle_ancient_era':
        end = _pick(actions, ['end_turn'])
        uwml = s_state.get('units_with_moves_left') or []
        if end is not None and not uwml:
            return end, 'No unit has moves left; end turn.'
        # Only deterministic attack for an unambiguous Lone Leader-free focus target?
        # Avoid blind attacks; defer to LLM for targeting except END_TURN when done.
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

        # Cheap once-per-new-turn tactical plan for complex long-horizon tasks
        turn_plan = None
        if task_type in ('battle_ancient_era', 'development_transport') and bool(turn_info.get('is_new_turn')):
            try:
                turn_plan = ops.tactical_turn_planner(
                    system_prompt='Write a concise 1-sentence tactical plan for this turn given symbolic_state and objective. No action id needed.',
                    s_state=s_state,
                    audit=audit,
                    objective=raw_context.get('objective_and_rules', ''),
                    decision_id=decision_id,
                )
            except Exception:
                turn_plan = None

        payload = {
            'task_type': task_type,
            'objective': raw_context.get('objective_and_rules', ''),
            'turn_info': turn_info,
            'turn_plan': turn_plan,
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

        # Route by cost: navigation fast System-1; battle/diplomacy low-effort System-2 for choice quality
        if task_type in ('battle_ancient_era', 'diplomacy_trade_tech'):
            dec = ops.budget_safe_decide(
                node_name='td_r5_deliberate_' + task_type,
                system_prompt=prompt,
                payload=payload,
                total_action_count=total_action_count,
                effort='low',
                max_tokens=1536,
                decision_id=decision_id,
            )
        elif task_type == 'development_transport':
            dec = ops.fast_system1_decide(
                node_name='td_r5_fast_' + task_type,
                system_prompt=prompt,
                payload=payload,
                total_action_count=total_action_count,
                max_tokens=512,
                decision_id=decision_id,
            )
        elif task_type in ('development_build_city', 'battle_defend_city'):
            dec = ops.fast_system1_decide(
                node_name='td_r5_fast_' + task_type,
                system_prompt=prompt,
                payload=payload,
                total_action_count=total_action_count,
                max_tokens=512,
                decision_id=decision_id,
            )
        else:
            dec = ops.fast_system1_decide(
                node_name='td_r5_fast_generic',
                system_prompt=prompt,
                payload=payload,
                total_action_count=total_action_count,
                max_tokens=512,
                decision_id=decision_id,
            )

        if not _valid(dec, total_action_count):
            dec = _make_decision(actions[0], 'Model output was missing or invalid; fallback to first curated action.', 'Avoid invalid action.')

        # Task-specific safety guards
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

        if task_type == 'battle_ancient_era':
            chosen = _action_by_id(actions, dec.get('action_id'))
            own_units = s_state.get('own_units') or []
            if chosen is not None and _is_own_leader_action(chosen, own_units):
                # Forbid Leader attacking; revert to a safe move or end turn
                safe = _pick(actions, ['goto', 'move'], exclude=['attack']) or _pick(actions, ['end_turn'])
                if safe is not None:
                    dec = _make_decision(safe, 'Blocked own Leader attack; keep Leader safe behind front line.', 'Leader remains protected.')

        if task_type == 'diplomacy_trade_tech':
            chosen = _action_by_id(actions, dec.get('action_id'))
            info = s_state.get('diplomacy_info') or {}
            metrics = s_state.get('objective_metrics') or {}
            try:
                ms = float(metrics.get('mini_score') or 0)
                mg = float(metrics.get('mini_goal') or 0.5)
            except Exception:
                ms, mg = 0.0, 0.5
            if chosen is not None and 'accept' in _key(chosen) and ms < mg and ms > 0:
                req = _pick(actions, ['request'])
                if req is not None:
                    dec = _make_decision(req, 'Blocked unbalanced accept: mini_score below goal. Request another counterpart tech to raise ai_requested_worth first.', 'Improve worth balance before accepting treaty.')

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
