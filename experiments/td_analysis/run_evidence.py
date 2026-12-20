"""Measure child execution with the parent's JSON adapter and default delivery path."""
import argparse
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ablate import install
from repair_loop import ARMS, DEST

HERE = Path(__file__).resolve().parent

# Frozen validation maps from aflow_mcts.py at 0621512.
TASKS = {
    "development_build_city": [754, 93, 666, 224, 573],
    "development_transport": [386, 859, 580, 67, 424],
    "diplomacy_trade_tech": [147, 91, 634],
    "battle_ancient_era": [646],
    "battle_defend_city": [807],
}


def run(job):
    proc = subprocess.run([sys.executable, "-B", __file__, *flags, "--episode", *job],
                          env=dict(os.environ, PYTHONUTF8="1"), capture_output=True)
    if proc.returncode:
        print(job, proc.stderr.decode(errors="replace").replace(os.environ["DEEPSEEK_API_KEY"], "***")[-350:], flush=True)
        return False
    print(proc.stdout.decode(errors="replace").splitlines()[-1], flush=True)
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    opt = parser.add_mutually_exclusive_group(required=True)
    opt.add_argument("--episode", nargs=3)
    opt.add_argument("--online", action="store_true")
    batch = parser.add_mutually_exclusive_group()
    batch.add_argument("--repaired", action="store_true")
    batch.add_argument("--prune-pair", action="store_true")
    batch.add_argument("--prune-repeat", action="store_true")
    batch.add_argument("--holdout", choices=("1", "2"))
    args = parser.parse_args()
    paired = args.prune_pair or args.prune_repeat or bool(args.holdout)
    flags = []
    if args.holdout:
        flags = ["--holdout", args.holdout]
        manifest = json.loads((HERE.parents[1] / "configs/five_task_rsi_manifest.json").read_text(encoding="utf8"))
        TASKS = {t: manifest[t]["test_ids"][:2] for t in
                 ("development_transport", "diplomacy_trade_tech", "battle_ancient_era")}
        DEST = DEST.parent / ("td_holdout_" + args.holdout)
    elif paired:
        flags = ["--prune-repeat" if args.prune_repeat else "--prune-pair"]
        DEST = DEST.parent / ("td_prune_repeat" if args.prune_repeat else "td_prune_pair")
    elif args.repaired:
        flags = ["--repaired"]
        DEST = DEST.parent / "td_repaired"
        approved = []
        for name in ARMS:
            path = DEST / name
            attempt = json.loads((path / "checks.json").read_text(encoding="utf8")).get("accepted")
            if attempt:
                assert (path / "candidate.py").read_bytes() == (path / attempt / "candidate.py").read_bytes()
                approved.append(name)
        assert approved
        ARMS = approved
    if args.episode:
        label, task, iid = args.episode
        arm, _, mode = label.partition("/")
        assert mode in (("default", "pruned") if paired else ("",))
        assert arm in ARMS and int(iid) in TASKS[task]
        from civflow import runner
        os.environ["CIVFLOW_CACHE_ALIGNED"] = "1"
        install(mode or "default")
        candidate = HERE / "frozen" / (arm + ".py") if paired else DEST / arm / "candidate.py"
        folder = DEST / label
        ep = folder / "episodes" / f"{task}-normal-{iid}"
        ep.mkdir(parents=True, exist_ok=False)
        runner.LLMNodeClient.plan_log = []
        result = runner.evaluate_single_episode(f"{DEST.name}/{label}", str(candidate),
                                                task, int(iid), 1, folder, 150)
        (ep / "planner.json").write_text(json.dumps(runner.LLMNodeClient.plan_log), encoding="utf8")
        print(label, task, iid, result["stop_reason"], result.get("error_type"), flush=True)
    else:
        tasks = ["battle_ancient_era", "development_transport", "diplomacy_trade_tech",
                 "battle_defend_city", "development_build_city"]
        if paired:
            tasks = list(TASKS) if args.holdout else tasks[:3]
            ARMS = [f"{a}/{mode}" for a in ARMS for mode in ("default", "pruned")]
        jobs = [(arm, t, str(i)) for t in tasks for i in TASKS[t] for arm in ARMS]
        if args.prune_repeat:
            jobs = [job for job in jobs if job[1] == "development_transport" and job[2] in ("386", "859")]
        with ThreadPoolExecutor(4 if args.holdout else 8) as pool:
            if not all(list(pool.map(run, jobs))):
                sys.exit(1)
