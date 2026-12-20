"""Paired turn-planner ablation on the candidate-specific tasks that call it."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
import sys

from expand_pair import OUT, TASKS, prepare

ROOT = OUT.parent / "td_planner"
MODES = ("off", "default", "sent")
TASK_MAP = {"original": ["battle_ancient_era", "development_transport", "diplomacy_trade_tech"],
            "enhanced": ["battle_ancient_era", "development_transport"]}


def install(mode):
    from civflow.operators import OperatorSuite
    from civflow.llm import LLMNodeClient
    planner = OperatorSuite.tactical_turn_planner
    build = OperatorSuite._build_step_messages
    send = LLMNodeClient.invoke_messages

    def plan(self, system_prompt, **kwargs):
        client = self.llm
        event = dict(decision=kwargs["decision_id"], parsed=False, payload=False, sent=False)
        client.plan_event = event
        client.plan_text = ""
        try:
            if mode == "pruned":
                return ""
            if mode == "off":
                return "" if "Return ONLY one sentence of plain text." in system_prompt else None
            prompt = system_prompt.replace("Return ONLY one sentence of plain text.", "")
            prompt += ' Return a JSON object with one string field "turn_plan".'
            client.plan_text = planner(self, system_prompt=prompt, **kwargs)
            event["parsed"] = bool(client.plan_text.strip())
            return client.plan_text
        finally:
            client.plan_log.append(event)

    def messages(self, system_prompt, payload, decision_id):
        msgs, aligned = build(self, system_prompt, payload, decision_id)
        event = getattr(self.llm, "plan_event", None)
        if event and event["decision"] == decision_id and event["parsed"]:
            text = self.llm.plan_text
            if payload.get("turn_plan") == text:
                event["payload"] = True
                if mode == "sent" and text not in msgs[-1]["content"]:
                    msgs[-1] = dict(msgs[-1], content=msgs[-1]["content"] + "\nTurn plan: " + text)
        return msgs, aligned

    def invoke(self, node_name, messages, **kwargs):
        event = getattr(self, "plan_event", None)
        if (event and event["decision"] == kwargs["decision_id"] and event["parsed"]
                and node_name.startswith(("td_r5_", "td_r6_")) and not node_name.endswith("_repair")):
            content = messages[-1]["content"]
            event["sent"] = (self.plan_text in content or
                             json.dumps(self.plan_text, ensure_ascii=False)[1:-1] in content)
        return send(self, node_name, messages, **kwargs)

    OperatorSuite.tactical_turn_planner = plan
    OperatorSuite._build_step_messages = messages
    LLMNodeClient.invoke_messages = invoke


def episode(candidate, mode, task, iid):
    assert mode in MODES and task in TASK_MAP[candidate] and int(iid) in TASKS[task]
    prepare()
    from civflow import runner
    os.environ["CIVFLOW_CACHE_ALIGNED"] = "1"
    install(mode)
    folder = ROOT / candidate / mode
    source = OUT / (candidate + "_direct") / "candidate.py"
    run = f"td_planner/{candidate}/{mode}"
    ep = folder / "episodes" / f"{task}-normal-{iid}"
    ep.mkdir(parents=True, exist_ok=False)
    runner.LLMNodeClient.plan_log = []
    result = runner.evaluate_single_episode(run, str(source), task, int(iid), 1, folder, 150)
    (ep / "planner.json").write_text(json.dumps(runner.LLMNodeClient.plan_log), encoding="utf8")
    print(candidate, mode, task, iid, result["stop_reason"], result.get("error_type"), flush=True)


def run(job):
    p = subprocess.run([sys.executable, "-B", __file__, "--episode", *job],
                       env=dict(os.environ, PYTHONUTF8="1"), capture_output=True)
    if p.returncode:
        print(job, p.stderr.decode(errors="replace").replace(os.environ["DEEPSEEK_API_KEY"], "***")[-300:], flush=True)
        return False
    print(p.stdout.decode(errors="replace").splitlines()[-1], flush=True)
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    opt = parser.add_mutually_exclusive_group(required=True)
    opt.add_argument("--episode", nargs=4)
    opt.add_argument("--online", action="store_true")
    args = parser.parse_args()
    if args.episode:
        episode(*args.episode)
    else:
        jobs = [(c, m, t, str(i)) for t in TASK_MAP["original"] for i in TASKS[t]
                for c in TASK_MAP if t in TASK_MAP[c] for m in MODES]
        with ThreadPoolExecutor(8) as pool:
            if not all(list(pool.map(run, jobs))):
                sys.exit(1)
