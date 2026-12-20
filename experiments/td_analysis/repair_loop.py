"""Propose local repairs, then test reviewed patches before admitting them to games."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import secrets
import shutil

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEST = REPO / "runs/td_evidence"
ROOT = REPO / "runs/td_repaired"
ARMS = ("control1", "evidence1", "control2", "evidence2")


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


def check(path):
    from civflow.workflows import load_code_workflow

    class Client(FakeClient):
        def invoke_node(self, **kw):
            if kw["node_name"] == "turn_planner":
                self.calls.append(kw)
                return {"content": json.dumps({"turn_plan": self.marker})}
            return super().invoke_node(**kw)

    results = {}
    for task, attack in (("battle_ancient_era", False), ("battle_ancient_era", True),
                         ("development_transport", False), ("diplomacy_trade_tech", False)):
        wf = load_code_workflow(path)
        memory = wf.reset_episode()
        for index, turn in enumerate((1, 1, 2)):
            key = f"{task}/{'attack' if attack else 'move'}/turn{turn}_step{index}"
            ctx = scene(["attack_1" if attack else "goto_2", "goto_1", "END_TURN"], enemy=True)
            ctx.update(task_type=task, current_turn=turn, step_index=index)
            client = Client([0] * 8, memory, ctx)
            client.marker = "plan-" + secrets.token_hex(8)
            try:
                dec, meta = wf.step(ctx, 3, client, memory, f"step{index}")
                assert dec["action_id"] in range(3) and isinstance(meta, dict)
            except Exception as exc:
                results[key] = f"{type(exc).__name__}: {exc}"
                continue
            calls = [c for c in client.calls if c["node_name"] == "turn_planner"]
            if calls and (index == 1 or len(calls) > 1):
                results[key] = "extra_planner_call_within_turn"
            elif not calls:
                results[key] = "not_triggered"
            else:
                delivered = any(client.marker in c["messages"][-1]["content"] for c in client.calls
                                if c["node_name"].startswith("td_r6_") and "messages" in c)
                results[key] = "delivered" if delivered else "not_delivered"
    return results


def verify(arm):
    folder = ROOT / arm
    folder.mkdir(parents=True, exist_ok=True)
    baseline = check(DEST / arm / "candidate.py")
    report = {"baseline": baseline}
    for path in sorted(folder.glob("try*/candidate.py")):
        values = check(path)
        report[path.parent.name] = values
        passed = all(v == "delivered" or (v == "not_triggered" and baseline[k] != "not_delivered")
                     for k, v in values.items())
        if passed:
            report["accepted"] = path.parent.name
            shutil.copyfile(path, folder / "candidate.py")
            break
    (folder / "checks.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    print(arm, report.get("accepted", "needs repair"), list(report)[-1])


def propose(arm):
    from civflow.llm import LLMNodeClient, extract_json_object
    folder = ROOT / arm
    report = json.loads((folder / "checks.json").read_text(encoding="utf8"))
    if "accepted" in report:
        return
    attempts = sorted(folder.glob("try*"))
    if len(attempts) >= 3:
        raise RuntimeError(f"{arm} reached the repair limit")
    attempt = folder / f"try{len(attempts)+1}"
    attempt.mkdir()
    source = next((p for p in reversed(attempts) if (p / "candidate.py").exists()), DEST / arm)
    code = (source / "candidate.py").read_text(encoding="utf8")
    previous = attempts[-1] / "error.txt" if attempts else None
    operators = (REPO / "src/civflow/operators.py").read_text(encoding="utf8")
    builder = operators[operators.index("    def _build_step_messages"):operators.index("    def _commit_session_turn")]
    system = """Repair an existing CivRealm Python workflow. Output a JSON object with summary and edits,
an array of {old, new} strings. Each old must be a unique exact substring of the current source.
Make minimal changes confined to the failing behavior. No imports, no API changes, no disabling
planning, no edits to the shared library, test logic or framework. Preserve strategy and decision routing.
The planner must request JSON with a single turn_plan string. When invoked its complete text must
reach the current decision request on both the initial and later turns in cache-aligned mode.
The shared builder below is read-only. EpisodeMemory is a dataclass, not a dict. Deterministic
decisions must still return the expected tuple arity. Do not hardcode any test values."""
    data = dict(checks=report, builder=builder, source=code,
                last_error=previous.read_text(encoding="utf8") if previous and previous.exists() else "")
    if attempts:
        data["verification_feedback"] = (
            "Preserve the original turn_info.get('is_new_turn') gate; extra_planner_call_within_turn fails. "
            "not_delivered means the generated plan string was missing from the current final decision "
            "message even though it was in payload. Inspect the builder's actual serialized fields. "
            "Changing the planner output format alone cannot repair this. Edit only source, never builder.")
    if len(attempts) == 2:
        data["repair_hint"] = (
            "Final guided retry. The builder drops arbitrary payload keys. The warnings list is "
            "serialized on both message paths: include the complete plan as a labeled item there "
            "before the decision. Do not change unrelated strategy. If the only failure is extra "
            "calls, only restore the missing is_new_turn condition on the planner invocation. "
            "Remove any new unused helper or unimported JSON parser from the failed edits.")
    messages = [dict(role="system", content=system), dict(role="user", content=json.dumps(data))]
    (attempt / "prompt.json").write_text(json.dumps(messages), encoding="utf8")
    client = LLMNodeClient(attempt / "generation.jsonl", dict(run_id=arm, role="repair"), timeout_s=240)
    rec = client.invoke_messages(node_name="repair", messages=messages, thinking=False,
                                 max_tokens=8192, json_mode=True, decision_id=attempt.name)
    try:
        patch = extract_json_object(rec["content"])
        for edit in patch["edits"]:
            old = edit["old"]
            if code.count(old) != 1:
                raise ValueError(f"Expected one match for {old[:120]!r}, got {code.count(old)}")
            code = code.replace(old, edit["new"])
        compile(code, "candidate.py", "exec")
        (attempt / "candidate.py").write_text(code, encoding="utf8")
        print(arm, attempt.name, len(patch["edits"]), "edits")
    except (ValueError, KeyError, SyntaxError, TypeError) as err:
        (attempt / "error.txt").write_text(str(err), encoding="utf8")
        print(arm, attempt.name, "invalid", str(err)[:120])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["verify", "propose"])
    args = parser.parse_args()
    if args.stage == "verify":
        for arm in ARMS:
            verify(arm)
    else:
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(propose, ARMS))
