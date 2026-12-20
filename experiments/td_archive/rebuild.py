"""Rebuild published tables from compact records in a temporary directory."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
TABLES = HERE.parent / "td_analysis"


def rebuild():
    git_dir = subprocess.check_output(
        ["git", "rev-parse", "--absolute-git-dir"], cwd=HERE, text=True).strip()
    env = dict(os.environ, GIT_DIR=git_dir, PYTHONUTF8="1")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        work = root / "experiments/td_archive"
        shutil.copytree(HERE, work, ignore=shutil.ignore_patterns("generated", "__pycache__", "*.zip"))
        shutil.copytree(work / "workflows", root / "runs")
        with zipfile.ZipFile(HERE / "records.zip") as records:
            records.extractall(root)
        shutil.copyfile(TABLES / "holdout_policy.csv", work / "holdout_policy.csv")
        reports = {
            "pair_report": ["pair_generation", "pair_episodes", "pair_summary"],
            "ablation_report": ["planner_episodes", "planner_differences"],
            "evidence_report": ["evidence_episodes", "evidence_summary"],
            "repair_report": ["repair_episodes", "repair_summary"],
            "prune_report": ["prune_pairs", "prune_summary", "prune_repeats"],
            "holdout_report": ["holdout_pairs", "holdout_summary"],
        }
        for script, outputs in reports.items():
            for stem in outputs:
                (work / (stem + ".csv")).unlink(missing_ok=True)
            subprocess.run([sys.executable, "-B", work / (script + ".py")],
                           cwd=root, env=env, check=True, stdout=subprocess.DEVNULL)
            for stem in outputs:
                expected = TABLES if (TABLES / (stem + ".csv")).exists() else HERE
                name = stem + ".csv"
                if (work / name).read_text(encoding="utf8") != (expected / name).read_text(encoding="utf8"):
                    raise ValueError("Result mismatch: " + name)
            print(script, "OK")


if __name__ == "__main__":
    rebuild()
