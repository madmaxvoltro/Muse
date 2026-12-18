"""Is the decline of satisfaction over time a feedback loop (taking mediocre recommendations,
which then count as liked) or plain depletion? Same strategy, choosier vs. easy-going people."""
import json, sys
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "shared"))
from muse_taste import lab
out = {}
for mu in (0.0, 0.8):
    r = lab.online(["current|x0"], seeds=[1, 2], rounds=40, min_utility=mu)["current|x0"]
    out[str(mu)] = {k: float(np.mean(v)) for k, v in r.items() if not k.startswith("_")}
    print(mu, {k: round(v, 3) for k, v in out[str(mu)].items()})
(Path(__file__).resolve().parent / "results" / "loop_diagnosis.json").write_text(json.dumps(out, indent=1))
