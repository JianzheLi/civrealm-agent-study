"""Offline checks for delivery and return arity in the reviewed local children."""
import csv
import json

from evolve_evidence import ARMS, DEST, HERE, prepare


def probe(path, attack):
    from civflow.workflows import load_code_workflow
    from test_offline import FakeClient, scene

    class ProbeClient(FakeClient):
        def invoke_node(self, **kw):
            if kw["node_name"] == "turn_planner":
                self.calls.append(kw)
                return {"content": '{"turn_plan":"PLAN_PROBE_76543"}'}
            return super().invoke_node(**kw)

    wf = load_code_workflow(path)
    ctx = scene(["attack_1" if attack else "goto_2", "goto_1", "END_TURN"], enemy=True)
    ctx["task_type"] = "battle_ancient_era"
    memory = wf.reset_episode()
    client = ProbeClient([0] * 6, memory, ctx)
    try:
        decision, _ = wf.step(ctx, 3, client, memory, "mock")
        assert decision["action_id"] in range(3)
    except ValueError as err:
        return str(err)
    if not any(c["node_name"] == "turn_planner" for c in client.calls):
        return "not_triggered"
    return ("delivered" if any("PLAN_PROBE_76543" in json.dumps(c["messages"])
                               for c in client.calls if "messages" in c) else "not_delivered")


if __name__ == "__main__":
    prepare()
    with (HERE / "evidence_preflight.csv").open("w", encoding="utf8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["candidate", "movement", "attack"])
        for arm in ARMS:
            path = DEST / arm / "candidate.py"
            writer.writerow([arm, probe(path, False), probe(path, True)])
