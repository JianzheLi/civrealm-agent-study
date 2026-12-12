"""Round 1 Seed Workflow: Minimal single-node wrapper exposing TD-AFlow operator primitives."""
from civflow.workflows import BaseWorkflow
from civflow.operators import (
    EpisodeMemory,
    OperatorSuite,
    symbolic_state_op,
    expectation_audit_op,
    curate_action_menu_op,
    is_high_risk_gate,
)

DECISION_PROMPT = """You control one civilization in a Freeciv minitask.
Examine the objective, symbolic_state, recent history, and curated_actions.
Choose one valid action_id from curated_actions to advance toward native task completion.
Return ONLY JSON: {"action_id": <int>, "reason": "<brief rationale>", "expected_effect": "<short observable outcome>"}."""


class EvolvedWorkflow(BaseWorkflow):
    name = "td_aflow_r1_seed"

    def step(self, raw_context, total_action_count, llm_client, memory: EpisodeMemory, decision_id: str):
        ops = OperatorSuite(llm_client)
        s_state = symbolic_state_op(raw_context, memory)
        curated = curate_action_menu_op(raw_context, s_state, filter_irrelevant=True)
        payload = {
            "task_type": raw_context["task_type"],
            "objective": raw_context["objective_and_rules"],
            "symbolic_state": {
                "turn_info": s_state["turn_info"],
                "objective_metrics": s_state["objective_metrics"],
                "own_units": s_state["own_units"],
                "visible_enemy_units": s_state["visible_enemy_units"],
                "own_cities": s_state["own_cities"],
                "diplomacy_info": s_state["diplomacy_info"],
            },
            "history": raw_context.get("history", [])[-3:],
            "curated_actions": curated["curated_actions"],
        }
        dec = ops.fast_system1_decide(
            node_name="seed_fast_decide",
            system_prompt=DECISION_PROMPT,
            payload=payload,
            total_action_count=total_action_count,
            max_tokens=512,
            decision_id=decision_id,
        )
        return dec, {"workflow": self.name, "critic_triggered": False, "critic_revised": False}
