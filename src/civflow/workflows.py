"""Executable agentic workflow definitions and dynamic RSI workflow loader."""
import importlib.util
import json
from pathlib import Path
from civstudy.common import ROOT, plain
from civflow.llm import extract_json_object, validate_action_decision
from civflow.operators import (
    EpisodeMemory,
    OperatorSuite,
    curate_action_menu_op,
    expectation_audit_op,
    is_high_risk_gate,
    symbolic_state_op,
)


class OutputFailure(Exception):
    """Raised when an unguarded baseline fails to produce a valid action_id."""


class BaseWorkflow:
    name = "base"

    def reset_episode(self):
        return EpisodeMemory()

    def step(self, raw_context, total_action_count, llm_client, memory: EpisodeMemory, decision_id: str):
        raise NotImplementedError


class FlatBaselineWorkflow(BaseWorkflow):
    """Exact reproduction of the single-node thinking/high + 8192 (or unlocked 32768) baseline protocol."""

    name = "baseline_v5"

    def __init__(self, max_tokens: int = 8192, name: str = "baseline_v5"):
        self.system_prompt = (ROOT / "prompts/baseline_v1.txt").read_text()
        self.max_tokens = int(max_tokens)
        self.name = name

    def step(self, raw_context, total_action_count, llm_client, memory: EpisodeMemory, decision_id: str):
        # Strip helper keys so input matches baseline_v5 schema
        ctx = {k: v for k, v in raw_context.items() if k not in ("current_turn", "step_index")}
        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": json.dumps(plain(ctx), ensure_ascii=False)},
        ]
        for attempt in range(2):
            rec = llm_client.invoke_messages(
                node_name="decision" if attempt == 0 else "correction",
                messages=messages,
                thinking=True,
                reasoning_effort="high",
                max_tokens=self.max_tokens,
                json_mode=True,
                decision_id=decision_id,
            )
            content = rec.get("content") or ""
            try:
                obj = json.loads(content)
                idx = obj["action_id"]
                if isinstance(idx, bool) or not isinstance(idx, int) or not (0 <= idx < total_action_count):
                    raise ValueError("action_id must be an integer in the current menu")
                if not isinstance(obj.get("reason"), str):
                    raise ValueError("reason must be a brief string")
                if obj.get("chat") and not isinstance(obj["chat"], str):
                    raise ValueError("chat must be a string")
                if str(obj.get("chat", "")).lstrip().startswith("/"):
                    raise ValueError("chat must be plain text, not an administrative slash command")
                return obj, {"workflow": self.name, "attempt": attempt}
            except (ValueError, KeyError, TypeError) as err:
                messages += [
                    {"role": "assistant", "content": content},
                    {"role": "user", "content": f"Correct the final JSON: {err}. Use action_id 0..{total_action_count - 1}."},
                ]
        raise OutputFailure("Both final outputs unusable; no action submitted")


class FormatGuardAblationWorkflow(BaseWorkflow):
    """Ablation 1: Flat prompt/state without symbolic operators, adding only BudgetSafeFormatOp."""

    name = "ablation_format_only"

    def __init__(self):
        self.system_prompt = (ROOT / "prompts/baseline_v1.txt").read_text()

    def step(self, raw_context, total_action_count, llm_client, memory: EpisodeMemory, decision_id: str):
        ops = OperatorSuite(llm_client)
        ctx = {k: v for k, v in raw_context.items() if k != "current_turn"}
        rec = llm_client.invoke_node(
            node_name="flat_decide",
            system_prompt=self.system_prompt,
            user_payload=ctx,
            thinking=True,
            reasoning_effort="high",
            max_tokens=8192,
            json_mode=True,
            decision_id=decision_id,
        )
        try:
            obj = validate_action_decision(extract_json_object(rec["content"]), total_action_count)
            return obj, {"workflow": self.name, "repaired": False}
        except Exception as err:
            s_state = symbolic_state_op(raw_context, memory)
            curated = curate_action_menu_op(raw_context, s_state, filter_irrelevant=True)
            repair_sys = (
                "Output ONLY valid JSON: {\"action_id\": <int>, \"reason\": \"<brief explanation>\"}. "
                "Select one valid action_id from curated_actions to advance the task objective."
            )
            rec2 = llm_client.invoke_node(
                node_name="format_fallback",
                system_prompt=repair_sys,
                user_payload={
                    "error": str(err),
                    "objective": raw_context.get("objective_and_rules"),
                    "turn_info": s_state["turn_info"],
                    "objective_metrics": s_state["objective_metrics"],
                    "curated_actions": curated["curated_actions"][:60],
                },
                thinking=False,
                max_tokens=512,
                json_mode=True,
                decision_id=decision_id,
            )
            obj2 = validate_action_decision(extract_json_object(rec2["content"]), total_action_count)
            return obj2, {"workflow": self.name, "repaired": True}


class StaticMASWorkflow(BaseWorkflow):
    """Hand-crafted 3-node Multi-Agent Pipeline (Planner -> Actor -> Critic on EVERY step, no conditional routing)."""

    name = "handcrafted_static_mas"

    PLANNER_PROMPT = (
        "You are the Strategic Planner agent in Freeciv. Given player-visible state and recent history, "
        "return JSON {\"plan\": \"concise 1-2 sentence tactical plan for this step\"}."
    )
    ACTOR_PROMPT = (
        "You are the Action Executor agent in Freeciv. Follow the Planner's plan and select one legal action_id. "
        "Return JSON {\"action_id\": <int>, \"reason\": \"brief reason\", \"expected_effect\": \"observable outcome\", \"chat\": \"optional\"}."
    )
    CRITIC_PROMPT = (
        "You are the Safety Critic agent in Freeciv. Review the Actor's proposed action_id against task rules, "
        "turn deadline, unit survival, and goal conditions. Confirm or revise it. "
        "Return JSON {\"action_id\": <int>, \"reason\": \"brief critic rationale\"}."
    )

    def step(self, raw_context, total_action_count, llm_client, memory: EpisodeMemory, decision_id: str):
        ops = OperatorSuite(llm_client)
        s_state = symbolic_state_op(raw_context, memory)
        curated = curate_action_menu_op(raw_context, s_state, filter_irrelevant=True)
        base_payload = {
            "task_type": raw_context["task_type"],
            "objective": raw_context["objective_and_rules"],
            "symbolic_state": {k: v for k, v in s_state.items() if k != "invariant_warnings"},
            "history": raw_context.get("history", [])[-4:],
            "curated_actions": curated["curated_actions"],
        }
        plan_rec = llm_client.invoke_node(
            node_name="mas_planner",
            system_prompt=self.PLANNER_PROMPT,
            user_payload=base_payload,
            thinking=False,
            max_tokens=384,
            json_mode=True,
            decision_id=decision_id,
        )
        try:
            plan_txt = extract_json_object(plan_rec["content"]).get("plan", "")
        except Exception:
            plan_txt = ""

        actor_payload = dict(base_payload, strategic_plan=plan_txt)
        cand = ops.budget_safe_decide(
            node_name="mas_actor",
            system_prompt=self.ACTOR_PROMPT,
            payload=actor_payload,
            total_action_count=total_action_count,
            effort="low",
            max_tokens=2048,
            decision_id=decision_id,
        )
        critic_payload = dict(actor_payload, proposed_decision=cand)
        final_dec = ops.budget_safe_decide(
            node_name="mas_critic",
            system_prompt=self.CRITIC_PROMPT,
            payload=critic_payload,
            total_action_count=total_action_count,
            effort="low",
            max_tokens=2048,
            decision_id=decision_id,
        )
        return final_dec, {"workflow": self.name, "plan": plan_txt, "actor_choice": cand["action_id"]}


def load_code_workflow(py_path: Path, workflow_name: str = None) -> BaseWorkflow:
    """Dynamically load an RSI/MCTS-generated Python workflow file."""
    spec = importlib.util.spec_from_file_location(f"dyn_wf_{py_path.stem}", str(py_path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    wf = mod.EvolvedWorkflow()
    if workflow_name:
        wf.name = workflow_name
    return wf
