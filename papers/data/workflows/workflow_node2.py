'''TD-AFlow Round 2: task-aware System-1/System-2 routing with transport and diplomacy guards.'''
from civflow.workflows import BaseWorkflow
from civflow.operators import (
    EpisodeMemory,
    OperatorSuite,
    symbolic_state_op,
    expectation_audit_op,
    curate_action_menu_op,
    is_high_risk_gate,
)

COMPLEX_TASKS = {'development_transport', 'battle_ancient_era', 'battle_defend_city', 'diplomacy_trade_tech'}

SIMPLE_PROMPT = '''You control one civilization in a Freeciv minitask. Choose one valid action_id from curated_actions. Prefer actions that directly advance the native objective; do not waste moves. Return ONLY JSON with keys action_id, reason, expected_effect.'''

TRANSPORT_PROMPT = '''You are controlling a settler-transport mission. Critical rules: never choose join_city or any action that consumes the last Settler when own_settler_count is 1 or less; preserve the last Settler. If a found_city action is valid for the current settler, choose it. Otherwise move the Settler toward a legal city site, embark if a transport is adjacent, and use other units to protect or clear the path. If the Settler has zero moves, use other units with moves, then END_TURN. Avoid famine losses by founding or moving the Settler promptly. Return ONLY JSON with action_id, reason, expected_effect.'''

DIPLO_PROMPT = '''You are controlling a diplomacy and tech-trade minitask that often has a hard max_turn of 3. Do NOT choose END_TURN while any useful diplomacy action is available: propose or accept peace/treaty, negotiate, trade tech, gift gold or tech, or respond to AI offers. mini_score alone may not equal native success; you must complete the actual diplomatic trade. Use chat to state a concise offer. Only END_TURN when no diplomacy/trade action remains useful or turns_remaining is 0. Return ONLY JSON with action_id, reason, expected_effect, and optional chat.'''

BATTLE_PROMPT = '''You are controlling combat in a Freeciv battle minitask. Use every unit that has moves: attack visible enemy units when favorable, coordinate multiple attackers, protect the leader from exposure, and advance toward enemy cities or leaders. Do not idle while attacks or useful moves exist. If only END_TURN is available or all moves are exhausted, choose END_TURN. Return ONLY JSON with action_id, reason, expected_effect.'''

DEFEND_PROMPT = '''You are defending your city in a Freeciv battle minitask. Keep the city garrisoned, fortify defenders, attack adjacent besiegers when safe, produce defenders if production actions are available, and avoid leaving the city undefended. Use units with moves. Return ONLY JSON with action_id, reason, expected_effect.'''

CRITIC_PROMPT = '''You are a risk critic. Compare candidate_decision to symbolic_state and audit. If it violates a warning, consumes the last Settler, ends diplomacy prematurely, exposes the leader, or leaves the city undefended, choose a better valid action_id from curated_actions. Return ONLY JSON with action_id, reason, expected_effect.'''


def _blob(action):
    return (str(action.get('action_key', '')) + ' ' + str(action.get('semantic_note', ''))).lower()


def _matches(action, keywords):
    text = _blob(action)
    for kw in keywords:
        if kw in text:
            return True
    return False


def _pick(actions, keywords, exclude_keywords=None):
    exclude_keywords = exclude_keywords or []
    for action in actions:
        if exclude_keywords and _matches(action, exclude_keywords):
            continue
        if _matches(action, keywords):
            return action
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
    if task_type == 'development_transport':
        return TRANSPORT_PROMPT
    if task_type == 'diplomacy_trade_tech':
        return DIPLO_PROMPT
    if task_type == 'battle_ancient_era':
        return BATTLE_PROMPT
    if task_type == 'battle_defend_city':
        return DEFEND_PROMPT
    return SIMPLE_PROMPT


class EvolvedWorkflow(BaseWorkflow):
    name = 'td_aflow_r2'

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
        current_turn = turn_info.get('current_turn')
        turns_remaining = turn_info.get('turns_remaining')
        warnings = list(s_state.get('invariant_warnings') or [])
        enemy_units = list(s_state.get('visible_enemy_units') or [])
        settler_count = int(s_state.get('own_settler_count') or 0)
        meta = {'workflow': self.name, 'critic_triggered': False, 'critic_revised': False}

        if not actions:
            return {'action_id': 0, 'reason': 'No curated action available; fallback to first native action.', 'expected_effect': 'Continue episode.'}, meta

        if len(actions) == 1:
            only = actions[0]
            return _make_decision(only, 'Only one curated action is available; select it to avoid invalid choice.', 'Episode advances without invalid action.'), meta

        if task_type == 'development_transport':
            safe_actions = actions
            if settler_count <= 1:
                safe_actions = [a for a in actions if not _matches(a, ['join_city', 'join city', 'join to city', 'add to city'])]
                if not safe_actions:
                    safe_actions = actions
            found = _pick(safe_actions, ['found_city', 'found city', 'found new city', 'found'])
            if found is not None:
                return _make_decision(found, 'Found a new city with the Settler; this advances the transport objective and avoids join-city loss of the last Settler.', 'New city founded and Settler converted into a city.'), meta
            actions = safe_actions

        dipl_actions = []
        if task_type == 'diplomacy_trade_tech':
            dipl_actions = [a for a in actions if _matches(a, ['trade', 'treaty', 'tech', 'diplom', 'accept', 'propose', 'negotiate', 'gift', 'peace'])]
            if dipl_actions and turns_remaining is not None and int(turns_remaining) > 0:
                non_end = [a for a in actions if not _matches(a, ['end_turn', 'end turn'])]
                if non_end:
                    actions = non_end

        battle_task = task_type in ('battle_ancient_era', 'battle_defend_city')
        transport_task = task_type == 'development_transport'
        dipl_task = task_type == 'diplomacy_trade_tech'
        mismatch = bool(audit.get('expectation_mismatch_alert'))
        needs_delib = False
        if transport_task:
            needs_delib = settler_count > 0 and turns_remaining is not None and int(turns_remaining) > 0
        elif dipl_task:
            needs_delib = bool(dipl_actions) and turns_remaining is not None and int(turns_remaining) > 0
        elif battle_task:
            needs_delib = bool(enemy_units) or bool(warnings) or mismatch
        elif warnings or mismatch:
            needs_delib = True

        if battle_task and not enemy_units and not warnings and not mismatch:
            needs_delib = False

        turn_plan = ''
        prev_turn = getattr(memory, 'prev_turn', None)
        if task_type in COMPLEX_TASKS and current_turn != prev_turn:
            try:
                turn_plan = ops.tactical_turn_planner(
                    system_prompt='Create a short turn plan for this Freeciv minitask. Focus on native objective progress, unit moves, and fatal risks.',
                    s_state=s_state,
                    audit=audit,
                    objective=raw_context.get('objective_and_rules', ''),
                    decision_id=decision_id,
                )
                try:
                    memory.prev_turn = current_turn
                except Exception:
                    pass
            except Exception:
                turn_plan = ''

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
            'own_settler_count': settler_count,
            'visible_enemy_units': s_state.get('visible_enemy_units'),
            'own_cities': s_state.get('own_cities'),
            'visible_enemy_cities': s_state.get('visible_enemy_cities'),
            'diplomacy_info': s_state.get('diplomacy_info'),
            'history_tail': (raw_context.get('history') or [])[-4:],
            'turn_plan': turn_plan,
            'curated_actions': actions,
        }

        prompt = _prompt_for(task_type)
        if needs_delib:
            dec = ops.budget_safe_decide(
                node_name='td_r2_deliberate_' + task_type,
                system_prompt=prompt,
                payload=payload,
                total_action_count=total_action_count,
                effort='low',
                max_tokens=2048,
                decision_id=decision_id,
            )
        else:
            dec = ops.fast_system1_decide(
                node_name='td_r2_fast_' + task_type,
                system_prompt=prompt,
                payload=payload,
                total_action_count=total_action_count,
                max_tokens=512,
                decision_id=decision_id,
            )

        if not _valid(dec, total_action_count):
            dec = _make_decision(actions[0], 'Model output was missing or invalid; fallback to first curated action.', 'Avoid invalid action.')

        try:
            risky, risk_reasons = is_high_risk_gate(raw_context, s_state, dec)
        except Exception:
            risky, risk_reasons = False, []
        must_critic = risky or bool(warnings) or mismatch
        if task_type == 'development_transport' and settler_count <= 1 and _matches(actions[0], ['join_city']):
            found = _pick(actions, ['found_city', 'found city', 'found'])
            if found is not None:
                dec = _make_decision(found, 'Last Settler guard: choose founding instead of consuming the Settler.', 'New city founded.')
                must_critic = False

        if must_critic:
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
