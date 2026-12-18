"""Compact paired summary of a run_next_stages.py result file: mean, and difference vs a
baseline strategy with a 95% bootstrap CI. Usage: summarise.py <results.json> [baseline]"""
import json
import sys

import numpy as np

from muse_taste.lab import bootstrap_ci

M = ["satisfaction", "satisfaction last 20", "regret", "ILD", "top-genre share", "explore slots", "explore hit rate", "recovery (10 days after shift)"]
R = json.load(open(sys.argv[1]))
base = sys.argv[2] if len(sys.argv) > 2 else "current"
for tb, res in R.items():
    print(f"\n== trust_bias {tb} (vs {base}; * = CI excludes 0)")
    print(f"{'strategy':44s}" + "".join(f"{m[:14]:>24s}" for m in M))
    for s, r in res.items():
        row = f"{s:44s}"
        for m in M:
            x = np.array(r.get(m, []), float)
            if not x.size:
                row += f"{'-':>24s}"
                continue
            if s == base:
                row += f"{np.nanmean(x):>24.3f}"
                continue
            d = x - np.array(res[base][m], float)
            d = d[~np.isnan(d)]
            mu, lo, hi = bootstrap_ci(d) if d.size else (np.nan,) * 3
            star = "*" if (lo > 0 or hi < 0) else " "
            row += f"{np.nanmean(x):>8.3f} {mu:+.3f}[{lo:+.3f},{hi:+.3f}]{star}"[-24:].rjust(24)
        print(row)
