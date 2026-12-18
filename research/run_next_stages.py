"""Stages 2-4 of docs/research/NEXT_GENERATION_ARCHITECTURE.md against the current system, in
the extended closed loop (muse_taste.lab.closed_loop).

  tune: settings swept on tuning people (seeds 21-24); nothing here is reported as a result.
  test: chosen settings vs current on held-out people (seeds 1-8 x 11 types = 88), paired
        bootstrap 95% CIs, under two worlds: trust_bias 0 (finishing is unaffected by who
        suggested it) and 1.0 (people persist with what Muse suggested).

PYTHONPATH=shared python research/run_next_stages.py tune|test [--rounds 60]"""

import os

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")  # one BLAS thread per worker process; the pool provides the parallelism

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

from muse_taste.lab import bootstrap_ci, online2

OUT = Path(__file__).parent / "results"
METRICS = ["satisfaction", "satisfaction last 20", "regret", "accept rate", "accepted utility", "turnover", "ILD", "top-genre share", "explore slots",
           "explore hit rate", "recovery (10 days after shift)"]

TUNE = [
    "current", "current+kernel", "current+x0",
    "current+ids0.01", "current+ids0.03", "current+ids0.1", "current+ids0.3",
    "current+personal2", "current+personal8", "current+personal32",
    "current+prov0.25", "current+prov0.5",
    "current+ask0.3",
]


def table(res: dict, base: str, out_lines: list, title: str):
    out_lines.append(f"\n### {title}\n")
    strats = list(res)
    out_lines.append("| strategy | " + " | ".join(METRICS) + " |")
    out_lines.append("|---" * (len(METRICS) + 1) + "|")
    for s in strats:
        cells = []
        for m in METRICS:
            x = np.array(res[s].get(m, []), dtype=float)
            if x.size == 0:
                cells.append("–")
                continue
            if s == base:
                cells.append(f"{np.nanmean(x):.3f}")
            else:
                b = np.array(res[base][m], dtype=float)
                d = x - b
                d = d[~np.isnan(d)]
                if d.size == 0:
                    cells.append(f"{np.nanmean(x):.3f}")
                    continue
                mu, lo, hi = bootstrap_ci(d)
                star = "**" if lo > 0 or hi < 0 else ""
                cells.append(f"{np.nanmean(x):.3f} ({star}{mu:+.3f} [{lo:+.3f}, {hi:+.3f}]{star})")
        out_lines.append(f"| {s} | " + " | ".join(cells) + " |")


def per_type(res: dict, metric: str, out_lines: list):
    types = sorted(set(next(iter(res.values()))["_archetype"]))
    out_lines.append(f"\n{metric} by person type\n")
    out_lines.append("| strategy | " + " | ".join(types) + " |")
    out_lines.append("|---" * (len(types) + 1) + "|")
    for s, r in res.items():
        arch = np.array(r["_archetype"])
        x = np.array(r[metric])
        out_lines.append(f"| {s} | " + " | ".join(f"{x[arch == t].mean():.3f}" for t in types) + " |")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["tune", "test"])
    ap.add_argument("--rounds", type=int, default=60)
    ap.add_argument("--strategies", nargs="*")
    ap.add_argument("--trust", type=float, nargs="*", default=[0.0, 1.0])
    ap.add_argument("--tag", default="")
    a = ap.parse_args()
    OUT.mkdir(exist_ok=True)
    seeds = [21, 22, 23, 24] if a.mode == "tune" else list(range(1, 9))
    strategies = a.strategies or TUNE
    lines = [f"# next stages, {a.mode}: seeds {seeds}, {a.rounds} days, shift on day {a.rounds // 2}"]
    allres = {}
    for tb in a.trust:
        t0 = time.time()
        res = online2(strategies, seeds, rounds=a.rounds, shift_round=a.rounds // 2, trust_bias=tb)
        allres[str(tb)] = res
        table(res, "current", lines, f"trust_bias = {tb} (paired difference vs current, 95% CI; ** = excludes 0)")
        per_type(res, "satisfaction", lines)
        print(f"trust {tb}: {time.time() - t0:.0f}s", file=sys.stderr, flush=True)
    name = f"next_{a.mode}{a.tag}"
    (OUT / f"{name}.json").write_text(json.dumps(allres))
    (OUT / f"{name}.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
