"""Evaluate reviewed candidates and the archived parent on the same search subset."""
import argparse
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from expand_pair import OUT, TASKS, prepare, upstream


def run(job):
    p = subprocess.run([sys.executable, "-B", __file__, "--episode", *job],
                       env=dict(os.environ, PYTHONUTF8="1"), capture_output=True)
    if p.returncode:
        print(job, "worker failed", p.stderr.decode(errors="replace").replace(
            os.environ["DEEPSEEK_API_KEY"], "***")[-300:], flush=True)
        return False
    print(p.stdout.decode(errors="replace").splitlines()[-1], flush=True)
    return True


ARMS = ("parent", "original_direct", "enhanced_direct", "original_json", "enhanced_json")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--episode", nargs=3)
    parser.add_argument("--arms", nargs="+", choices=ARMS)
    args = parser.parse_args()
    if args.episode:
        arm, task, iid = args.episode
        assert arm in ARMS and int(iid) in TASKS[task]
        prepare()
        from civflow.runner import _worker_job
        folder = OUT / arm
        source = folder
        if arm.endswith("_json"):
            from civflow.operators import OperatorSuite
            source = OUT / arm.replace("_json", "_direct")
            planner = OperatorSuite.tactical_turn_planner

            def json_planner(self, system_prompt, **kwargs):
                prompt = system_prompt.replace("Return ONLY one sentence of plain text.", "")
                prompt += ' Return a JSON object with one string field "turn_plan".'
                return planner(self, system_prompt=prompt, **kwargs)

            OperatorSuite.tactical_turn_planner = json_planner
        result = _worker_job((f"td_feedback_pair/{arm}", str(source / "candidate.py"),
                              task, int(iid), str(folder), 150))
        print(arm, task, iid, result["stop_reason"], result["env_steps"], result.get("error_type"))
    elif args.arms:
        if "parent" in args.arms:
            (OUT / "parent").mkdir(exist_ok=True)
            (OUT / "parent/candidate.py").write_bytes(upstream("papers/data/workflows/workflow_node3.py"))
        jobs = [(arm, task, str(iid)) for task in sorted(TASKS, key=lambda t: t != "development_transport")
                for iid in TASKS[task] for arm in dict.fromkeys(args.arms)]
        with ThreadPoolExecutor(8) as pool:
            if not all(list(pool.map(run, jobs))):
                sys.exit(1)
    else:
        parser.error("Specify --arms after reviewing generated source")
