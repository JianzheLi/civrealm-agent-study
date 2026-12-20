"""Offline test fixtures for the planner checks."""
import json


class FakeClient:
    cache_aligned = True

    def __init__(self, replies, memory, context):
        self.replies = iter(replies)
        self.calls = []
        self.episode_memory = memory
        self.raw_context = context

    def invoke_messages(self, **request):
        self.calls.append(request)
        action = next(self.replies)
        if isinstance(action, Exception):
            raise action
        return {"content": json.dumps(dict(action_id=action, reason="mock", expected_effect="mock"))}

    def invoke_node(self, **request):
        return self.invoke_messages(**request)


def scene(keys, *, guarded=False, enemy=False):
    units = {"2": dict(owner=0, x=int(not guarded), y=0, moves_left=1, type_defense_strength=2)}
    if enemy:
        units["3"] = dict(owner=1, x=2, y=0, type_defense_strength=1)
    return dict(task_type="battle_defend_city", current_turn=1, task_metrics={"max_turn": 50},
                state=dict(unit=units, city={"1": dict(owner=0, x=0, y=0, name="Home")}),
                legal_actions=[dict(id=i, action_key=k, actor_type=None if k == "END_TURN" else "unit",
                                    actor_id=None if k == "END_TURN" else 2) for i, k in enumerate(keys)])
