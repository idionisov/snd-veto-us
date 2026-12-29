#!/usr/bin/env python3
"""Combine the per-partition SciFi-vs-DS offsets (htcondor/scifiOffset) into one per-run table.

Per run: delta = error-weighted mean of the partition values, delta_err = its statistical error,
delta_spread = std of the partition values (real drift inside the run if >> the errors), n_partitions, n_muons,
period label and a quality flag.  Output: JSON (keyed by run) + CSV.

  ./collect_scifi_ds_offset.py [--parts DIR] [-o /eos/user/i/idioniso/Timing/TW/scifi_ds_offset_all]
"""
import argparse, csv, glob, json, os
import numpy as np
import pandas as pd

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--parts", default="/eos/user/i/idioniso/Timing/scifi_ds_offset_parts")
ap.add_argument("-o", "--output", default="/eos/user/i/idioniso/Timing/TW/scifi_ds_offset_all", help="output prefix (.json/.csv added)")
ap.add_argument("--min-muons", type=int, default=100, help="partitions with fewer matched muons are dropped (default 100)")
a = ap.parse_args()

cat = {}
for y in (2022, 2023):
    d = pd.read_csv(os.path.join(REPO, f"runs_{y}.csv"))
    cat.update({int(r): str(c) for r, c in zip(d["run_number"], d["category"])})

def period(run):
    if run < 5600:
        return {"I": "catI_2022", "II": "catII_2022"}.get(cat.get(run, "II"), "2022_other")
    return "2023_early" if run < 6136 else "2023_mid" if run < 6306 else "2023_late"

runs = {}
for rd in sorted(glob.glob(os.path.join(a.parts, "run*"))):
    run = int(os.path.basename(rd)[3:])
    P = []
    for f in sorted(glob.glob(os.path.join(rd, "part_*.json"))):
        try:
            r = json.load(open(f))
        except Exception:
            continue
        if r["n_matched_muons"] >= a.min_muons and r["delta_err"] > 0:
            P.append(r)
    if not P:
        runs[str(run)] = dict(run=run, period=period(run), delta_ns=None, flag="no_usable_partition"); continue
    d = np.array([r["delta_ref"] for r in P]); e = np.maximum([r["delta_err"] for r in P], 0.005)
    w = 1.0 / e**2
    mean = float(np.sum(w * d) / np.sum(w)); err = float(1.0 / np.sqrt(np.sum(w)))
    spread = float(np.std(d, ddof=1)) if len(d) > 1 else None
    n = int(sum(r["n_matched_muons"] for r in P))
    flag = "ok"
    if n < 300: flag = "low_statistics"
    elif spread is not None and spread > max(0.15, 4 * float(np.median(e))): flag = "partitions_disagree"
    runs[str(run)] = dict(run=run, period=period(run), delta_ns=round(mean, 4), delta_err_ns=round(err, 4),
                          delta_spread_ns=None if spread is None else round(spread, 4), n_partitions=len(P), n_muons=n,
                          mean_tof_ns=round(float(np.mean([r["mean_tof"] for r in P])), 3),
                          partitions=[r["partition"] for r in P], partition_delta_ns=[round(float(x), 4) for x in d], flag=flag)
runs = dict(sorted(runs.items(), key=lambda kv: int(kv[0])))
doc = dict(method=dict(
    script="scripts/event_ref_time.py --auto-windows via htcondor/scifiOffset, combined with scripts/collect_scifi_ds_offset.py",
    definition="delta = (t0_DS - t0_SF) - ToF per matched clean muon (SciFi and DS tracks matched at z=430 cm within 3 cm); "
               "per partition: Gaussian fit of the muon distribution after selecting the tsf0/tds0 peaks (+-1.2 ns); "
               "per run: error-weighted mean of the partitions",
    use="t_SF in the DS clock = t_SF + delta_ns  (t0_SF = t0_DS - ToF - delta)",
    flags="ok | low_statistics (<300 muons) | partitions_disagree (spread > max(0.15 ns, 4x median error)) | no_usable_partition"),
    runs=runs)
json.dump(doc, open(a.output + ".json", "w"), indent=1)
cols = ["run", "period", "delta_ns", "delta_err_ns", "delta_spread_ns", "n_partitions", "n_muons", "mean_tof_ns", "flag"]
with open(a.output + ".csv", "w", newline="") as fh:
    w = csv.writer(fh); w.writerow(cols)
    for r in runs.values(): w.writerow([r.get(c) for c in cols])
fl = pd.Series([r["flag"] for r in runs.values()]).value_counts().to_dict()
print(f"{len(runs)} runs -> {a.output}.json/.csv ; flags {fl}")
