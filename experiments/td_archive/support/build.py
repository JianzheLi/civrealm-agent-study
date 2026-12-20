"""Read sources from the pinned TD-AFlow commit."""
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent
REV = "0621512dce076b34ca5b01e7e7386b9f3ea3f79a"


def upstream(path):
    return subprocess.check_output(["git", "show", f"{REV}:{path}"], cwd=HERE)
