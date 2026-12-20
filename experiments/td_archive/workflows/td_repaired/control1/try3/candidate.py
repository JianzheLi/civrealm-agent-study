'''TD-AFlow Round 6: Adds enemy-Leader-dead guard for battle_ancient_era (root cause of parent's terminal native_failure after already reaching mini_score==mini_goal), approach-before-attack combat phase, last-chance diplomacy acceptance inside the 3-turn window, and one-shot per-turn turn_plan caching.'''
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

DIPLO_PROMPT = '''You are controlling a diplomacy/tech-trade minitask with max_turn=3. A treaty is accepted ONLY when diplomacy_info.meets_both_accept_and_score_goal is true (human_offered_worth >= ai_requested_worth > 0 AND mini_score >= mini_goal). NEVER accept if human_offered_worth is much larger than ai_requested_worth (that crashes mini_score below 0.5 and fails natively). Correct order: 1) if accepted_counterparts_waiting_end_turn is non-empty -> END_TURN so the AI executes the accepted treaty; 2) pick ONE counterpart player id from diplomacy_info.dipl_states and stick to it; 3) if ai_requested_worth == 0, choose a request-type action (trade_tech_clause with direction=request or equivalent) targeting that same counterpart; 4) if human_offered_worth < ai_requested_worth, choose an offer action for an early-era (smaller tech id) tech so worth is comparable to ai_requested_worth, never a huge modern tech; 5) if mini_score < mini_goal because human_offered_worth is too high, request an ADDITIONAL counterpart tech from the same counterpart before accepting; 6) once meets_both_accept_and_score_goal is true, choose accept_treaty_<pid> ONCE; 7) immediately after acceptance choose END_TURN. LAST CHANCE: if turns_remaining <= 1 and meets_both_accept_and_score_goal is true, ALWAYS choose accept_treaty_<pid> now — do not defer acceptance. Return ONLY JSON with action_id, reason, expected_effect, optional chat.'''

BATTLE_PROMPT = '''You are controlling combat in a Freeciv battle minitask (max_turn=50). Use every unit that has moves each turn. Rules: (0) If objective_metrics.meets_goal_now is true, choose END_TURN immediately — do NOT issue more attacks after the enemy Leader is already dead (any further attack can flip the native status back to failure even though mini_score==mini_goal). (1) NEVER move or attack with your own Leader (actor_type == leader, or unit with is_leader == true) — keep the Leader 2+ tiles behind your Phalanx and Archers; if all attack actions belong to your Leader, prefer END_TURN or a non-attack move instead. (2) If visible_enemy_units is non-empty AND at least one of your attackers can already attack (attack_* action present), focus-fire the enemy Leader with the healthiest Archer first, then Phalanx, then any Archer; do not scatter attacks. (3) If visible_enemy_units is non-empty but NO attack_* action is currently available (enemies exist, just not adjacent), use goto_* to move the WHOLE stack adjacent to the enemy Leader together — move Phalanx onto the same tile the Archer will attack from so the stack stays unbreakable. (4) If no enemies are visible, scout toward the compass direction from regional_radar where unexplored/distant land or enemies exist while keeping the army grouped. (5) If no attack or useful move exists, END_TURN. Return ONLY JSON with action_id, reason, expected_effect.'''

DEFEND_PROMPT = '''You are defending your city. Keep defenders inside the city. Fortify any unfortified garrison unit. Only attack an adjacent besieger when safe and the city remains garrisoned. If all defenders are fortified and no immediate threat exists, choose END_TURN immediately to avoid wasting calls. Return ONLY JSON with action_id, reason, expected_effect.'''

TURN_PLAN_PROMPT = '''Give a 1-sentence tactical plan for this turn given objective, turn_info, own_units, visible_enemy_units, and diplomacy_info. Focus on the single highest-value move (e.g., take the enemy Leader with a full-health Archer, land the Settler on a distant shore, balance the trade worth, accept a balanced treaty before turn 3). Return ONLY JSON of the form {"turn_plan": "<one sentence>"} with exactly one key, turn_plan.'''

CRITIC_PROMPT = '''You are a risk critic. Compare candidate_decision to symbolic_state and audit. If it violates a warning, consumes the last Settler, crashes mini_score (human_offered_worth >> ai_requested_worth), ends diplomacy prematurely, exposes the Leader, issues an attack after the enemy Leader is already dead, or leaves the city undefended, choose a better valid action_id from curated_actions. Return ONLY JSON with action_id, reason, expected_effect.'''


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
    return _pick(actions, ['end_turn'], exclude=['turn_plan'])


def _select_join_city(actions):
    return _pick(actions, ['join_city', 'join city'])


def _is_leader_actor(action):
    actor_type = str(action.get('actor_type', '')).lower()
    if 'leader' in actor_type:
        return True
    # Sometimes the semantic_note says 'Leader' or 'own Leader moves'
    note = _note(action)
    actor_id = action.get('actor_id')
    # Only treat as leader when both actor_type missing AND note says 'leader'
    if (not actor_type or actor_type == 'unit') and actor_id is not None:
        if 'own leader' in note or 'leader (' in note:
            return True
    return False


def _is_attack(action):
    k = _key(action)
    return k.startswith('attack') or 'attack' in k


def _diplomacy_last_chance(task_type, s_state, actions):
    '''Diplomacy is a strict 3-turn window. On the final turn, if the treaty is
    already balanced (meets_both_accept_and_score_goal), accept it immediately
    instead of requesting more clauses that cannot close in time.'''
    if task_type != 'diplomacy_trade_tech':
        return None
    info = s_state.get('diplomacy_info') or {}
    meets_both = bool(info.get('meets_both_accept_and_score_goal'))
    try:
        tr = int((s_state.get('turn_info') or {}).get('turns_remaining'))
    except Exception:
        tr = 99
    if meets_both and tr <= 1:
        acc = _pick(actions, ['accept_treaty'])
        if acc is not None:
            return acc, 'Final turn and treaty is already balanced: accept now so the AI executes within the 3-turn window.'
    return None, None


def _battle_meets_goal_now(s_state):
    metrics = s_state.get('objective_metrics') or {}
    return bool(metrics.get('meets_goal_now'))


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
        joins = _select_join_city(actions)
        if joins is not None:
            own_settlers = s_state.get('own_settler_count') or 0
            if own_settlers <= 1:
                pass  # skip join_city; fall through to LLM or end_turn
        if end_turn is not None and not uwml:
            return end_turn, 'No moves left; end turn.'
        return None, None

    if task_type == 'diplomacy_trade_tech':
        info = s_state.get('diplomacy_info') or {}
        accepted = info.get('accepted_counterparts_waiting_end_turn')
        meets_both = bool(info.get('meets_both_accept_and_score_goal'))
        if accepted and meets_both and end_turn is not None:
            return end_turn, 'Treaty accepted with balanced worth; END_TURN so the AI executes it.'
        # Final-turn last chance: accept a hot treaty before the 3-turn window closes.
        last_chance, reason = _diplomacy_last_chance(task_type, s_state, actions)
        if last_chance is not None:
            return last_chance, reason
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
        # CRITICAL: once the objective is already met (enemy Leader already dead),
        # ANY further attack can flip native status back to failure. Lock in END_TURN.
        if _battle_meets_goal_now(s_state) and end_turn is not None:
            return end_turn, 'Objective already met (enemy Leader is dead); END_TURN immediately — any further attack risks native failure.'
        enemies = s_state.get('visible_enemy_units') or []
        if end_turn is not None and not enemies and not uwml:
            return end_turn, 'No enemies visible and no moves left; end turn.'
        return None, None

    return None, None


def _postprocess_decision(task_type, s_state, actions, dec):
    '''Guardrail-level rewrites only for catastrophic directionality-free errors
    (e.g., premature build_city, join_city consuming the last Settler, post-kill attacks).
    Directional selection (goto/disembark/attack/diplomacy clause) stays LLM-driven.'''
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
            if aw <= 0:
                req = _pick(actions, ['request'])
                if req is not None:
                    return _make_decision(req, 'Cannot accept an unbalanced 0-request treaty; request a counterpart tech first.', 'Raise ai_requested_worth.')
            if aw > 0 and hw > 2.0 * aw:
                req = _pick(actions, ['request'])
                if req is not None:
                    return _make_decision(req, 'Offer is too lopsided (would crash mini_score); request an additional counterpart tech from the same partner.', 'Balance trade worth.')
            alt = next((a for a in actions if 'accept_treaty' not in _key(a) and 'end_turn' not in _key(a)), None)
            if alt is not None:
                return _make_decision(alt, 'Blocked premature/or-unbalanced treaty acceptance; choose a diplomacy action instead.', 'Keep balancing trade.')
        return dec

    if task_type == 'battle_ancient_era':
        # Guard 1: objective already met -> force END_TURN (prevents the parent's
        # post-kill native_failure where a further attack flipped status from 1 to 0).
        if _battle_meets_goal_now(s_state):
            end_turn = _select_end_turn(actions)
            if end_turn is not None:
                return _make_decision(end_turn, 'Enemy Leader is already dead (meets_goal_now=True); END_TURN immediately to lock in the win and avoid a status flip.', 'Episode terminates in success.')
        # Guard 2: never let own Leader attack if a non-leader attacker exists.
        if _is_attack(chosen) and _is_leader_actor(chosen):
            alt = next((a for a in actions if _is_attack(a) and not _is_leader_actor(a)), None)
            if alt is not None:
                return _make_decision(alt, 'Own Leader should not expose itself; use a Phalanx/Archer attacker instead.', 'Preserve the Leader.') 
            # If no non-leader attacker exists, prefer any non-attack move; else END_TURN.
            non_attack = next((a for a in actions if not _is_attack(a) and 'end_turn' not in _key(a) and 'build_city' not in _key(a)), None)
            if non_attack is not None:
                return _make_decision(non_attack, 'Own Leader must not attack; redeploy with a non-attack move instead.', 'Preserve the Leader.')
            end_turn = _select_end_turn(actions)
            if end_turn is not None:
                return _make_decision(end_turn, 'Only Leader attacks available; END_TURN rather than expose the Leader.', 'Preserve the Leader.')
        return dec

    return dec


class EvolvedWorkflow(BaseWorkflow):
    name = 'td_aflow_r6'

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

        # Cheap once-per-turn tactical plan for complex tasks, cached in EpisodeMemory.
        # The original is_new_turn gate is preserved, but later cache-aligned turns
        # also recover the cached plan so the complete planner text reaches the
        # current decision request.
        turn_plan = ''
        current_turn = turn_info.get('current_turn')
        try:
            cache_key = f'_r6_turnplan_{task_type}_{current_turn}'
        except Exception:
            cache_key = None
        if task_type in ('battle_ancient_era', 'development_transport', 'diplomacy_trade_tech'):
            cached_plan = None
            if memory is not None and cache_key is not None:
                try:
                    cached_plan = memory.get(cache_key)
                except Exception:
                    cached_plan = None
            if isinstance(cached_plan, str) and cached_plan:
                turn_plan = cached_plan
            elif turn_info.get('is_new_turn'):
                try:
                    turn_plan = ops.tactical_turn_planner(
                        system_prompt=TURN_PLAN_PROMPT,
                        s_state=s_state,
                        audit=audit,
                        objective=raw_context.get('objective_and_rules', ''),
                        decision_id=decision_id,
                    ) or ''
                    if memory is not None and cache_key is not None and turn_plan:
                        try:
                            memory.set(cache_key, turn_plan)
                        except Exception:
                            pass
                except Exception:
                    turn_plan = ''

        delivered_warnings = list(warnings)
        if turn_plan:
            delivered_warnings.append('turn_plan: ' + str(turn_plan))
        payload = {
            'task_type': task_type,
            'objective': raw_context.get('objective_and_rules', ''),
            'turn_plan': str(turn_plan or ''),
            'turn_info': turn_info,
            'objective_metrics': s_state.get('objective_metrics'),
            'warnings': delivered_warnings,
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
                node_name='td_r6_deliberate_' + task_type,
                system_prompt=prompt,
                payload=payload,
                total_action_count=total_action_count,
                effort='low',
                max_tokens=1536,
                decision_id=decision_id,
            )
        else:
            dec = ops.fast_system1_decide(
                node_name='td_r6_fast_' + task_type,
                system_prompt=prompt,
                payload=payload,
                total_action_count=total_action_count,
                max_tokens=512,
                decision_id=decision_id,
            )

        if not _valid(dec, total_action_count):
            dec = _make_decision(actions[0], 'Model output was missing or invalid; fallback to first curated action.', 'Avoid invalid action.')

        dec = _postprocess_decision(task_type, s_state, actions, dec)

        # Re-check deterministic invariants after postprocess (e.g., battle meets_goal_now).
        det_action2, det_reason2 = _deterministic_decision(task_type, s_state, actions)
        if det_action2 is not None and task_type == 'battle_ancient_era' and _battle_meets_goal_now(s_state):
            dec = _make_decision(det_action2, det_reason2, 'Deterministic invariant overrides LLM.')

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
