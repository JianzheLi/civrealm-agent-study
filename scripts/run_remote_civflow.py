"""Safely pipe DEEPSEEK_API_KEY from ~/.env over SSH stdin to msfm without writing secrets to disk or argv."""
import json
import subprocess
import sys
from pathlib import Path


def load_local_key():
    env_file = Path.home() / ".env"
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if line.startswith("DEEPSEEK_API_KEY="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError("DEEPSEEK_API_KEY not found in ~/.env")


def main():
    cmd_args = sys.argv[1:]
    if not cmd_args:
        raise SystemExit("Usage: python3 scripts/run_remote_civflow.py <module> [args...]")
    key = load_local_key()
    entry = "/data/ubuntu-home/jianzheli/University/conginitve_reasoning/civrealm-agent-study/scripts/remote_civflow_entry.py"
    proc = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-T", "msfm", f"python3 {entry}"],
        input=json.dumps({"key": key, "args": cmd_args}),
        text=True,
    )
    sys.exit(proc.returncode)


if __name__ == "__main__":
    main()
