"""Remote stdin entrypoint on msfm: receives key + module args via stdin without persisting secrets."""
import json
import os
import subprocess
import sys


def main():
    payload = json.loads(sys.stdin.read())
    env = os.environ.copy()
    env["DEEPSEEK_API_KEY"] = payload["key"]
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        env.pop(k, None)
    env["NO_PROXY"] = "localhost,127.0.0.1"
    env["no_proxy"] = "localhost,127.0.0.1"
    root = "/data/ubuntu-home/jianzheli/University/conginitve_reasoning/civrealm-agent-study"
    env["CIVSTUDY_ROOT"] = root
    env["PYTHONPATH"] = f"{root}/src:{root}/third_party/civrealm/src"
    env["TMPDIR"] = f"{root}/tmp"
    env["XDG_CACHE_HOME"] = f"{root}/cache"
    env["CIVREALM_HOST_URL"] = "localhost"
    env["CIVREALM_HOST_PORT"] = "18080"
    env["MPLBACKEND"] = "Agg"
    env["OMP_NUM_THREADS"] = "1"
    env["OPENBLAS_NUM_THREADS"] = "1"
    py = "/data/ubuntu-home/jianzheli/University/envs/civrealm/bin/python"
    rc = subprocess.call([py, "-u", "-m"] + payload["args"], cwd=root, env=env, stdin=subprocess.DEVNULL)
    sys.exit(rc)


if __name__ == "__main__":
    main()
