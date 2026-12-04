#!/usr/bin/env python3
"""Build the period-wide catII 2022 constants file from the merged fit (run9001) and the 11 per-run fits.

Keys are '<detID>_<sipm>' (detID = 5 digits, e.g. 24007_6). Each entry is the merged-fit entry of the
channel (same fields as run*_tw_cscint.json) plus run-to-run information from the individual runs:
  good_fit                  channel passes the quality cut (finite c in (8,25), delta_c_syst<1, finite q2, n_cells>=8)
  n_runs                    number of per-run fits that contain the channel
  c_scint_rms_runs          rms of c over the runs [cm/ns]
  offset_q50_merged         offset of the merged model at (x0, QDC=50) [ns]
  offset_q50_mean_runs      same, mean of the per-run fits (evaluated at the merged x0) [ns]
  offset_q50_rms_runs       rms of that offset over runs [ns]
  offset_q50_rms_runs_cm    same after removing the per-run common shift of the system [ns]
The alternative fits (alt_fits, alt_q) are not copied: only the nominal model is kept.
Corrected time:  t = t_sipm + a_at_x0 + slope*(x-x0) + q2*(x-x0)^2 + alpha/(Q-qdc0) + gamma*Q  (reference: DS t0).
"""
import json, argparse, numpy as np
B = "/eos/user/i/idioniso/Timing/TW"
RUNS = [5125, 5132, 5154, 5157, 5239, 5253, 5257, 5262, 5350, 5396, 5408]
ap = argparse.ArgumentParser(); ap.add_argument("--merged", type=int, default=9001); ap.add_argument("-o", default=f"{B}/catII_2022.json"); a = ap.parse_args()
M = json.load(open(f"{B}/fits_alt/run{a.merged}_tw_cscint.json")); F = {r: json.load(open(f"{B}/fits_alt/run{r}_tw_cscint.json"))["DS"] for r in RUNS}
def good(m): return bool(np.isfinite(m["c_scint"]) and 8 < m["c_scint"] < 25 and m["delta_c_syst"] < 1 and np.isfinite(m["q2"]) and m["n_cells"] >= 8)
def off(m, x0, q=50.):
    d = x0 - m["x0"]; return m["a_at_x0"] + m["slope"] * d + m["q2"] * d * d + m["alpha"] / (q - m["qdc0"]) + m["gamma"] * q
out, O, sysof = {}, {}, {}
for p, m in M["DS"].items():
    if not isinstance(m, dict) or "detID" not in m: continue
    key = f"{m['detID']:05d}_{m['sipm']}"; assert key not in out, key
    e = {k: v for k, v in m.items() if k not in ("alt_fits", "alt_q")}; e["good_fit"] = good(m) if "n_cells" in m and "q2" in m else False
    rs = {r: F[r].get(p) for r in RUNS}; rs = {r: x for r, x in rs.items() if isinstance(x, dict) and all(np.isfinite(x.get(k, np.nan)) for k in ("c_scint", "a_at_x0", "slope", "q2", "alpha", "qdc0", "gamma"))}
    e["n_runs"] = len(rs); e["c_scint_rms_runs"] = float(np.std([x["c_scint"] for x in rs.values()])) if rs else None
    e["offset_q50_merged"] = float(off(m, m["x0"])) if np.isfinite(m.get("q2", np.nan)) else None
    if len(rs) >= 9: O[key] = {r: off(x, m["x0"]) for r, x in rs.items()}; sysof[key] = m["detID"] // 10000
    out[key] = e
# per-run common shift per system (median over channels of offset - channel mean)
CS = {}
for s in (1, 2, 3):
    ks = [k for k in O if sysof[k] == s]
    if ks: CS[s] = {r: float(np.median([O[k][r] - np.mean(list(O[k].values())) for k in ks if r in O[k]])) for r in RUNS}
for k, o in O.items():
    v = np.array([o[r] for r in o]); cm = np.array([CS[sysof[k]][r] for r in o])
    out[k]["offset_q50_mean_runs"] = float(v.mean()); out[k]["offset_q50_rms_runs"] = float(v.std()); out[k]["offset_q50_rms_runs_cm"] = float((v - v.mean() - cm).std())
d = [out[k]["offset_q50_merged"] - out[k]["offset_q50_mean_runs"] for k in O if out[k]["offset_q50_merged"] is not None]
print(f"{len(out)} channels, {sum(e['good_fit'] for e in out.values())} good; merged-vs-mean-of-runs offset: median {np.median(d)*1e3:.1f} ps, rms {np.std(d)*1e3:.1f} ps, 95% |d| {np.percentile(np.abs(d),95)*1e3:.0f} ps")
json.dump({"DS": dict(sorted(out.items())), "run_common_shift_ns": {{1: "Veto", 2: "US", 3: "DS"}[s]: {str(r): v for r, v in c.items()} for s, c in CS.items()},
           "method": {"script": "scripts/make_catII_constants.py", "merged_run": a.merged, "runs": RUNS, "reference": "DS t0", "key": "<detID:05d>_<sipm>; US/Veto sipm 0-7 left, 8-15 right; DS sipm 0 left / 1 right (H bars), 0 top (V bars)",
                      "fit": M["method"], "model": M["method"]["model"], "correction": "t = t_sipm + a_at_x0 + slope*(x-x0) + q2*(x-x0)^2 + alpha/(Q-qdc0) + gamma*Q"}}, open(a.o, "w"))
print("wrote", a.o)
