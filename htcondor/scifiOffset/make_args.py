#!/usr/bin/env python3
"""Job list for the per-run SciFi-vs-DS offset (scripts/event_ref_time.py --auto-windows).

One line per job:  <RUN> <PARTITION> <YEAR>
Runs: physics-collision runs of runs_2022.csv and runs_2023.csv with at least --min-entries events.
Partitions: K per run, evenly spaced over the run (never partition 0, which is the start-up phase and
sometimes has no usable events); runs with fewer than K partitions get all of them.

  ./make_args.py                       -> args_scifi_offset_all.txt   (2022 + 2023)
  ./make_args.py --years 2023 -K 3 -o args_2023_K3.txt
"""
import argparse, os, re
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--years", type=int, nargs="+", default=[2022, 2023])
ap.add_argument("-K", type=int, default=5, help="partitions per run (default 5)")
ap.add_argument("--min-entries", type=int, default=100000)
ap.add_argument("--runs", type=int, nargs="*", default=None, help="restrict to these runs")
ap.add_argument("-o", "--output", default=os.path.join(HERE, "args_scifi_offset_all.txt"))
a = ap.parse_args()

pat = re.compile(r"sndsw_raw-(\d+)\.root")
lines, nruns, skipped = [], 0, []
for y in a.years:
    df = pd.read_csv(os.path.join(REPO, f"runs_{y}.csv"))
    df = df[(df["is_physics_collision"] == True) & (df["entries"] >= a.min_entries)]
    if a.runs:
        df = df[df["run_number"].isin(a.runs)]
    for run in sorted(df["run_number"]):
        d = f"/eos/experiment/sndlhc/convertedData/physics/{y}/run_{run:06d}"
        try:
            parts = sorted(int(m.group(1)) for f in os.listdir(d) if (m := pat.match(f)))
        except OSError:
            skipped.append(run); continue
        if not parts:
            skipped.append(run); continue
        cand = [p for p in parts if p > 0] or parts
        K = min(a.K, len(cand))
        pick = sorted({cand[min(len(cand) - 1, int((i + 0.5) / K * len(cand)))] for i in range(K)})
        lines += [f"{run} {p} {y}" for p in pick]
        nruns += 1
open(a.output, "w").write("\n".join(lines) + "\n")
print(f"{nruns} runs, {len(lines)} jobs -> {a.output}" + (f"; no data dir/partitions for {skipped}" if skipped else ""))
