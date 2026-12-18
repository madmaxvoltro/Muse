"""Runs the experiments behind docs/research/EXPERIMENTS.md and writes JSON + markdown.

    PYTHONPATH=shared python research/run_experiments.py offline   # ~2 min
    PYTHONPATH=shared python research/run_experiments.py online    # ~15 min
    PYTHONPATH=shared python research/run_experiments.py all

Test personas use seeds 1..N; anything tuned (Platt maps, prior mean) uses seeds >= 101.
Everything is synthetic (muse_taste.simulation); no real data is read.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "shared"))

from muse_taste import lab  # noqa: E402
from muse_taste.simulation import ARCHETYPES  # noqa: E402

OUT = Path(__file__).resolve().parent / "results"

OFFLINE = ["random", "popularity", "mean", "current", "current+belief@0.5", "belief", "belief-nolinear", "belief-nolocal",
           "belief-homoscedastic", "belief-nocalibration", "belief-fithyper"]
ONLINE = ["current|x0", "current", "current|x0.25", "current+beliefsigma"]
REFERENCE = {"offline": "current", "online": "current"}


def summarise(per: dict, ref: str) -> dict:
    out = {}
    for s, m in per.items():
        row = {}
        for k, v in m.items():
            if k.startswith("_"):
                continue
            mean, lo, hi = lab.bootstrap_ci(np.array(v))
            row[k] = {"mean": mean, "lo": lo, "hi": hi, "n": len(v)}
            if s != ref and k in per[ref] and len(per[ref][k]) == len(v) and len(v) > 1:
                d, dlo, dhi = lab.bootstrap_ci(np.array(v) - np.array(per[ref][k]))
                row[k]["diff"] = {"mean": d, "lo": dlo, "hi": dhi}
        out[s] = row
    return out


def by_archetype(per: dict, metric: str) -> dict:
    out = {}
    for s, m in per.items():
        if metric not in m or "_archetype" not in m:
            continue
        a = np.array(m["_archetype"])
        out[s] = {x: float(np.mean(np.array(m[metric])[a == x])) for x in ARCHETYPES if (a == x).any()}
    return out


def table(summary: dict, metrics: list[str], ref: str) -> str:
    lines = ["| strategy | " + " | ".join(metrics) + " |", "|---|" + "---|" * len(metrics)]
    for s, row in summary.items():
        cells = []
        for k in metrics:
            if k not in row:
                cells.append("–")
                continue
            c = row[k]
            cell = f"{c['mean']:.3f}"
            if "diff" in c:
                d = c["diff"]
                sig = "**" if d["lo"] > 0 or d["hi"] < 0 else ""
                cell += f" ({sig}{d['mean']:+.3f} [{d['lo']:+.3f}, {d['hi']:+.3f}]{sig})"
            cells.append(cell)
        lines.append(f"| {s}{' (ref)' if s == ref else ''} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def main(mode: str) -> None:
    OUT.mkdir(exist_ok=True)
    if mode in ("offline", "all"):
        t = time.time()
        r = lab.offline(OFFLINE, seeds=list(range(1, 9)), calib_seeds=[101, 102])
        summ = summarise(r["per"], REFERENCE["offline"])
        arche = {m: by_archetype(r["per"], m) for m in ("ndcg@10", "precision@10")}
        (OUT / "offline.json").write_text(json.dumps({"summary": summ, "by_archetype": arche, "users": len(r["users"]), "seconds": time.time() - t}, indent=1))
        print(f"offline: {len(r['users'])} people, {time.time() - t:.0f}s")
        print(table(summ, ["precision@10", "recall@10", "ndcg@10", "map@10"], "current"))
        print(table(summ, ["brier(platt)", "ece(platt)", "brier(raw)", "ece(raw)", "logloss(raw)"], "current"))
        print(table(summ, ["novelty@10", "serendipity@10", "ild@10", "coverage"], "current"))
    if mode in ("online", "all"):
        t = time.time()
        r = lab.online(ONLINE, seeds=list(range(1, 5)), rounds=40)
        summ = summarise(r, REFERENCE["online"])
        (OUT / "online.json").write_text(json.dumps({"summary": summ, "by_archetype": by_archetype(r, "satisfaction"), "seconds": time.time() - t}, indent=1))
        print(f"online: {time.time() - t:.0f}s")
        print(table(summ, ["satisfaction", "satisfaction first 10", "satisfaction last 10", "regret first 10", "regret last 10"], "current"))
        print(table(summ, ["accept rate", "accepted utility", "liked discoveries", "turnover", "recovery (5 rounds after shift)", "recovery (rounds 31-40)"], "current"))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "all")
