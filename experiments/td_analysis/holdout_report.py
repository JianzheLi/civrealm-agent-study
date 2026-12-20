"""Compare a frozen validation policy with always-on/off on two new map runs."""
import csv
import prune_report as audit_log
from prune_report import HERE, PAIR, ARMS, MODES, audit, choose, save


def table(name):
    with (HERE / name).open(encoding="utf8") as f:
        return list(csv.DictReader(f))


def verify_policy():
    validation = table("prune_pairs.csv")
    policy = table("holdout_policy.csv")
    for row in policy:
        for arm in ARMS:
            train = [r for r in validation if r["arm"] == arm and r["task"] == row["task"]]
            assert {row["map1"], row["map2"]}.isdisjoint(r["iid"] for r in train)
            assert row[arm] == choose([{m: dict(success=int(r[m+"_wins"]), cost_usd=float(r[m+"_usd"]))
                                        for m in MODES} for r in train])
    return policy


def collect(policy):
    rows = []
    for run in (1, 2):
        for rule in policy:
            task = rule["task"]
            for arm in ARMS:
                for iid in (int(rule["map1"]), int(rule["map2"])):
                    row = dict(run=run, task=task, arm=arm, iid=iid, selected=rule[arm])
                    for m in MODES:
                        folder = PAIR.parent / f"td_holdout_{run}" / arm / m
                        _, stats = audit(folder, task, iid, m)
                        row.update({m+"_"+k: v for k, v in stats.items()})
                    rows.append(row)
    return rows


def summarize(rows, policy):
    totals = []
    for task in ["all"] + [r["task"] for r in policy]:
        for run in (0, 1, 2):
            group = [r for r in rows if (not run or r["run"] == run) and task in ("all", r["task"])]
            for m in (*MODES, "selected"):
                stats = {k: round(sum(r[(r["selected"] if m == "selected" else m)+"_"+k]
                                      for r in group), 7)
                         for k in ("wins", "calls", "plans", "sent", "usd", "cutoff")}
                totals.append(dict(task=task, run=run, mode=m, n=len(group), **stats))
    return totals


if __name__ == "__main__":
    policy = verify_policy()
    audit_log.initial = {}
    rows = collect(policy)
    save("holdout_pairs.csv", rows)
    save("holdout_summary.csv", summarize(rows, policy))
