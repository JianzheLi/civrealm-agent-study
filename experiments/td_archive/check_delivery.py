"""Offline regression for the initial briefing and cached continuation."""
from unittest.mock import patch

from ablate import MODES, install, prepare

prepare()
from civflow.operators import OperatorSuite, EpisodeMemory
from civflow.llm import LLMNodeClient


def simulate(mode):
    prompts = []

    def fake(self, node_name, messages, **kwargs):
        if node_name == "turn_planner":
            return {"content": '{"turn_plan":"PLAN-' + kwargs["decision_id"] + '"}'}
        prompts.append(messages)
        return {"content": "{}"}

    with (
        patch.object(LLMNodeClient, "invoke_messages", fake),
        patch.object(OperatorSuite, "tactical_turn_planner", OperatorSuite.tactical_turn_planner),
        patch.object(OperatorSuite, "_build_step_messages", OperatorSuite._build_step_messages),
    ):
        install(mode)
        client = object.__new__(LLMNodeClient)
        client.plan_log = []
        client.episode_memory = EpisodeMemory()
        client.cache_aligned = True
        ops = OperatorSuite(client)
        for step in range(2):
            client.raw_context = dict(step_index=step, state={})
            key = str(step)
            plan = ops.tactical_turn_planner("test", decision_id=key)
            msgs, aligned = ops._build_step_messages("test", dict(turn_plan=plan, curated_actions=[]), key)
            assert aligned
            client.invoke_messages("td_r5_fast_test", msgs, decision_id=key)
            ops._commit_session_turn(msgs, "{}", key)
        assert len(client.plan_log) == 2
        assert all(e["sent"] == (mode == "sent") and e["payload"] == (mode != "off")
                   for e in client.plan_log)
    return prompts


off, default, sent = map(simulate, MODES)
assert off == default
for i in range(2):
    assert sent[i][-1]["content"] == off[i][-1]["content"] + f"\nTurn plan: PLAN-{i}"
print("PASS: off == default, repaired messages contain the current plan on both steps")
