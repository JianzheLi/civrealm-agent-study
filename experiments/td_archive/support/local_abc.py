"""Isolated runner adaptation for the historical Windows experiments."""
import os
import sys
from pathlib import Path
from build import upstream
HERE = Path(__file__).resolve().parent

ROOT = HERE.parents[2]
GEN = HERE / "generated"


def prepare():
    work = GEN / f"local_runner_{os.getpid()}"
    for mod in ("civstudy/common", "civstudy/env", "civflow/llm", "civflow/operators",
                "civflow/workflows", "civflow/runner"):
        p = work / (mod + ".py")
        p.parent.mkdir(exist_ok=True, parents=True)
        p.parent.joinpath("__init__.py").touch()
        code = upstream("src/" + mod + ".py").decode()
        if mod == "civstudy/env":
            code = code.replace("['port'] = '18080'", "['port'] = '8080'")
        if mod == "civflow/llm":
            # One process, per-attempt ledger only. No shared ledger or Unix lock.
            code = code.replace("import fcntl\n", "").replace("                    fcntl.flock(f.fileno(), fcntl.LOCK_EX)\n", "")
        if mod == "civflow/runner":
            code = code.replace("shared_ledger_path=run_dir / \"shared_api_ledger.jsonl\"", "shared_ledger_path=None")
            code = code.replace("    except OutputFailure as err:",
                                '    except ModelRequired as err:\n        result.update(stop_reason="model_required", pending=json.loads(str(err)))\n    except OutputFailure as err:')
            code += "\nclass ModelRequired(BaseException):\n    pass\n"
        p.write_text(code, encoding="utf8")
    (work / "configs").mkdir(exist_ok=True)
    (work / "configs/five_tasks.json").write_bytes(upstream("configs/five_tasks.json"))
    os.environ["CIVSTUDY_ROOT"] = str(work)
    sys.path[:0] = [str(work), str(GEN / "sdk")]
