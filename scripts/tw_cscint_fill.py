#!/usr/bin/env python3
"""
tw_cscint_fill.py
-----------------
Fills, for every SiPM, a 3D histogram of

    (predicted position along the bar) x (QDC) x (raw dt = t0^ref - t_SiPM)

separately for the DS reference time (dt-DS) and the SciFi reference time (dt-SF).
No propagation or time-walk correction is applied, so c_scint and the time-walk curve can be
fitted together afterwards (scripts/fit_tw_cscint.py).

Event selection is identical to scripts/mufilter_cscint.py:
  - Veto bars: crossed by a qualified SciFi track; US and DS bars: crossed by a qualified DS track
    (converged fit, chi2/ndf < 5, |slope_x|, |slope_y| < 0.1 rad), fiducial cut 5 cm (2 cm vertical).
  - Reference windows per run from config/ref_time_windows.json (category fallback otherwise).
  - IP1 colliding bunches only for LHC-synchronous runs; >= 1 Veto or SciFi-station-1 hit.
  - Small US SiPMs dropped, 21005_15 dropped, QDC > 0 required.
Difference: t0^DS is only computed from a *qualified* DS track (mufilter_cscint.py fell back to
any DS track when none qualified).

Output directory structure (one per SiPM):
    <system>/Plane<plane>/Bar<bar>_<H|V>/<sipm><side>/{dt-DS, dt-SF}
    side: L / R for horizontal bars (US & Veto: sipm < 8 -> L; DS: sipm 0 -> L, 1 -> R),
          T for vertical bars (read out on top only)
    e.g. 24007_6 -> US/Plane4/Bar7_H/6L,  11004_8 -> Veto/Plane1/Bar4_H/8R,  30061_0 -> DS/Plane0/Bar61_V/0T
plus meta/counters (event counters, mergeable with hadd).

Histogram axes (TH3F, variable binning):
    x: position [cm], 2 cm bins (subsystem dependent range)
    y: QDC [a.u.], 33 bins on [0, 200], fine at low QDC where time-walk is steep
    z: raw dt [ns], 0.2 ns bins; DS ref [-12, 16], SF ref [-26, 4]

Usage (normally run by htcondor/TW/run_tw_worker.sh, one raw-data partition per job):
    ./tw_cscint_fill.py -r 5120 -P 0 -o part_0.root
    ./tw_cscint_fill.py -r 5120 -P 0 -n 20000 -o test.root      # first 20k events only
"""

import os
import sys
import json
import argparse
import numpy as np

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

_DEFAULT_WINDOWS_JSON = os.path.join(_REPO_ROOT, "config", "ref_time_windows.json")

# ----------------------------------------------------------------------------------------
# Axes
# ----------------------------------------------------------------------------------------
QDC_EDGES = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 16, 18, 20, 23, 26, 30, 35, 40,
             46, 53, 61, 70, 80, 92, 106, 122, 140, 160, 180, 200]
DT_AXES = {"DS": (-12.0, 16.0, 0.2), "SF": (-26.0, 4.0, 0.2)}


def position_axis(subsys, plane, bar):
    """(axis name, lo, hi) with 2 cm bins; covers the fit ranges of fit_cscint.get_channel_config."""
    if subsys == 1:
        return ("y", 10.0, 60.0) if plane >= 2 else ("x", -54.0, -6.0)
    if subsys == 2:
        return ("x", -60.0, 0.0)
    if subsys == 3:
        return ("y", 8.0, 68.0) if bar >= 60 else ("x", -64.0, 0.0)
    return ("x", -60.0, 0.0)


def is_vertical(subsys, plane, bar):
    return (subsys == 1 and plane >= 2) or (subsys == 3 and bar >= 60)


def channel_path(det_id, sipm):
    """Nested TDirectory path for a SiPM, e.g. 24007_6 -> US/Plane4/Bar7_H/6L."""
    subsys, plane, bar = det_id // 10000, (det_id % 10000) // 1000, det_id % 1000
    sysname = {1: "Veto", 2: "US", 3: "DS"}.get(subsys, f"Sys{subsys}")
    if is_vertical(subsys, plane, bar):
        orient, side = "V", "T"
    elif subsys == 3:
        orient, side = "H", ("L" if sipm == 0 else "R")
    else:
        orient, side = "H", ("L" if sipm < 8 else "R")
    return f"{sysname}/Plane{plane}/Bar{bar}_{orient}/{sipm}{side}"


def parse_channel_path(path):
    """Inverse of channel_path -> (det_id, sipm)."""
    sysname, plane_s, bar_s, ch_s = path.strip("/").split("/")[:4]
    subsys = {"Veto": 1, "US": 2, "DS": 3}[sysname]
    plane = int(plane_s.replace("Plane", ""))
    bar = int(bar_s.split("_")[0].replace("Bar", ""))
    sipm = int(ch_s[:-1])
    return subsys * 10000 + plane * 1000 + bar, sipm


# ----------------------------------------------------------------------------------------
# Reference windows (same logic as mufilter_cscint.py)
# ----------------------------------------------------------------------------------------
def get_run_category(run_nr):
    if run_nr <= 5116 or (5175 <= run_nr <= 5192):
        return "catI"
    if (5117 <= run_nr <= 5174) or (5193 <= run_nr <= 5412):
        return "catII"
    return "catIII"


def load_windows(json_path):
    if json_path and os.path.exists(json_path):
        with open(json_path) as f:
            return json.load(f)
    return {}


def get_tds0_window(run_nr, windows):
    win = windows.get(str(run_nr))
    if win and win.get("ds_t_min") is not None and win.get("ds_t_max") is not None:
        return float(win["ds_t_min"]), float(win["ds_t_max"])
    cat = get_run_category(run_nr)
    if cat == "catI":
        if run_nr <= 4819:
            return 14.0, 17.5
        if run_nr <= 5116:
            return 16.5, 20.0
        if 5175 <= run_nr <= 5192:
            return 5.5, 9.0
        return 14.0, 17.5
    if cat == "catII":
        return 11.0, 16.0
    return 11.0, 23.5


def get_tsf0_window(run_nr, windows):
    win = windows.get(str(run_nr))
    if win and win.get("sf_t_min") is not None and win.get("sf_t_max") is not None:
        return float(win["sf_t_min"]), float(win["sf_t_max"])
    return -0.5, 6.0


# ----------------------------------------------------------------------------------------
def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-r", "--run", type=int, required=True)
    p.add_argument("-P", "--partition", type=int, default=-1, help="raw-data partition (-1: all)")
    p.add_argument("-o", "--output", required=True, help="output ROOT file")
    p.add_argument("-n", "--n-events", type=int, default=0, help="stop after N events (0: all)")
    p.add_argument("-g", "--geofile", default=None, help="geometry file override")
    p.add_argument("--windows-json", default=_DEFAULT_WINDOWS_JSON)
    p.add_argument("--no-veto-scifi1", dest="require_veto_scifi1", action="store_false",
                   help="drop the requirement of >= 1 Veto or SciFi station-1 hit")
    return p.parse_args()


def main():
    args = parse_args()
    run_nr = args.run

    import ROOT
    ROOT.gROOT.SetBatch(True)
    ROOT.PyConfig.IgnoreCommandLineOptions = True
    ROOT.TH1.AddDirectory(False)

    import Monitor
    import SndlhcTracking
    try:
        import AnalysisFunctions as af
    except ImportError:
        import python.AnalysisFunctions as af
    from snd import DataManager

    # 1. Data and geometry paths
    data_path = DataManager.get_data_base_path(run_nr)
    if not data_path:
        raise RuntimeError(f"Could not resolve data base path for run {run_nr}")
    geo_file = args.geofile or DataManager.get_geo_path_for_run(run_nr)
    if not geo_file:
        raise RuntimeError(f"Could not resolve geometry file for run {run_nr}")

    server = os.environ.get("EOSSHIP", "root://eospublic.cern.ch/")
    if not server.endswith("/"):
        server += "/"
    if data_path.startswith(server):
        data_path = data_path[len(server):]
    elif data_path.startswith("root://eospublic.cern.ch/"):
        data_path = data_path[len("root://eospublic.cern.ch/"):]
    if geo_file.startswith(server) or geo_file.startswith("root://") or os.path.exists(geo_file):
        geo_file_opt = "../" + geo_file
    else:
        geo_file_opt = geo_file

    max_ev = args.n_events if args.n_events > 0 else -1
    options = type("Opts", (), {
        "runNumber": run_nr, "numuStudy": False, "nueStudy": False, "state": "raw",
        "CorrectionType": "DS", "referencesystem": 3, "datalocation": "physics",
        "simulation": False, "geoFile": geo_file_opt, "path": data_path, "server": server,
        "online": False, "fname": None, "partition": args.partition, "interactive": False,
        "saveTo": os.path.dirname(os.path.abspath(args.output)), "nStart": 0,
        "nEvents": max_ev, "trackType": "ScifiDS",
    })()

    analysis = af.Analysis(options)
    track_task = SndlhcTracking.Tracking()
    track_task.SetName("simpleTracking")
    M = Monitor.Monitoring(options, [track_task])
    M.M = M
    analysis.SetTask(M)

    nav = ROOT.gGeoManager.GetCurrentNavigator()
    mu_filter = M.MuFilter
    tdc2ns = analysis.TDC2ns
    windows = load_windows(args.windows_json)
    tds0_min, tds0_max = get_tds0_window(run_nr, windows)
    tsf0_min, tsf0_max = get_tsf0_window(run_nr, windows)
    category = get_run_category(run_nr)

    # 2. DS reference time from the *qualified* DS track only
    def ds_reference_time(hits, ds_track):
        if ds_track is None:
            return None
        stations = {h.GetDetectorID(): h for h in hits}
        total, counter = 0.0, 0
        for n in range(ds_track.getNumPointsWithMeasurement()):
            det_id = ds_track.getPointWithMeasurement(n).getRawMeasurement().getDetId()
            s, p, b = analysis.parseDetID(det_id)
            if s != 3 or det_id not in stations:
                continue
            tdcs = stations[det_id].GetAllTimes()
            if not (p in (1, 2) and b < 60 and len(tdcs) == 2):
                continue
            for sipm, clock in tdcs:
                total += mu_filter.GetCorrectedTime(det_id, sipm, clock * tdc2ns, 0)
                counter += 1
        return total / counter if counter else None

    # 3. Plane z positions
    a_tmp, b_tmp = ROOT.TVector3(), ROOT.TVector3()
    veto_z = {}
    for pl in range(M.systemAndPlanes.get(1, 2)):
        mu_filter.GetPosition(10000 + pl * 1000, a_tmp, b_tmp)
        veto_z[pl] = 0.5 * (a_tmp.z() + b_tmp.z())
    us_z = {}
    for pl in range(M.systemAndPlanes.get(2, 5)):
        mu_filter.GetPosition(20000 + pl * 1000, a_tmp, b_tmp)
        us_z[pl] = 0.5 * (a_tmp.z() + b_tmp.z())
    ds_z = {}
    for st in range(4):
        if st < 3:
            mu_filter.GetPosition(30000 + st * 1000, a_tmp, b_tmp)
            ds_z[(st, "hor")] = 0.5 * (a_tmp.z() + b_tmp.z())
        mu_filter.GetPosition(30000 + st * 1000 + 60, a_tmp, b_tmp)
        ds_z[(st, "ver")] = 0.5 * (a_tmp.z() + b_tmp.z())

    # 4. Histograms
    qdc_edges = np.array(QDC_EDGES, dtype=float)
    dt_edges = {ref: np.arange(lo, hi + 0.5 * bw, bw) for ref, (lo, hi, bw) in DT_AXES.items()}
    hists = {}

    def get_hist(det_id, sipm, ref):
        key = (det_id, sipm, ref)
        h = hists.get(key)
        if h is None:
            subsys, plane, bar = det_id // 10000, (det_id % 10000) // 1000, det_id % 1000
            pos_name, lo, hi = position_axis(subsys, plane, bar)
            x_edges = np.arange(lo, hi + 1.0, 2.0)
            path = channel_path(det_id, sipm)
            title = (f"{path} ({det_id}_{sipm}) run {run_nr};{pos_name}_{{pred}} [cm];QDC [a.u.];"
                     f"t_{{0}}^{{{ref}}} - t_{{SiPM}} [ns]")
            h = ROOT.TH3F(f"dt-{ref}_{det_id}_{sipm}", title,
                          len(x_edges) - 1, x_edges, len(qdc_edges) - 1, qdc_edges,
                          len(dt_edges[ref]) - 1, dt_edges[ref])
            h.SetDirectory(0)
            hists[key] = h
        return h

    counters = ROOT.TH1D("counters", "event counters", 6, 0, 6)
    counters.SetDirectory(0)
    sigx_sum = ROOT.TH1D("sigx_sum", "sum of extrapolation sigma^2 [cm^2] per (system, plane)", 64, 0, 64)
    sigx_n = ROOT.TH1D("sigx_n", "hits per (system, plane) with a sigma", 64, 0, 64)
    sigx_sum.SetDirectory(0)
    sigx_n.SetDirectory(0)
    for i, lab in enumerate(["events", "passed_veto_scifi1", "with_qualified_track",
                             "valid_DS_ref", "valid_SF_ref", "hits_filled"], 1):
        counters.GetXaxis().SetBinLabel(i, lab)

    def passes_fiducial(det_id, x_ex, y_ex):
        a_pt, b_pt = ROOT.TVector3(), ROOT.TVector3()
        mu_filter.GetPosition(det_id, a_pt, b_pt)
        s, p, b = analysis.parseDetID(det_id)
        vert = is_vertical(s, p, b)
        cut = 2.0 if vert else 5.0
        if vert:
            return (min(a_pt.y(), b_pt.y()) + cut) <= y_ex <= (max(a_pt.y(), b_pt.y()) - cut)
        return (min(a_pt.x(), b_pt.x()) + cut) <= x_ex <= (max(a_pt.x(), b_pt.x()) - cut)

    def find_node(x, y, z):
        node = nav.FindNode(x, y, z)
        if not node or node.GetName() == "cave_1":
            for dz in (0.4, -0.4, 0.8, -0.8):
                node = nav.FindNode(x, y, z + dz)
                if node and node.GetName() != "cave_1":
                    break
        return node

    def extrapolate(track, zEx):
        pos, mom = track["pos"], track["mom"]
        lam = (zEx - pos.z()) / mom.z()
        return pos.x() + lam * mom.x(), pos.y() + lam * mom.y()

    def extrapolation_sigma(track, zEx):
        """1-sigma uncertainty (sx, sy) [cm] of the straight-line extrapolation to plane z=zEx from the
        fitted-state covariance (x, y, z, px, py, pz); multiple scattering in between is not included."""
        C = track.get("cov6")
        if C is None:
            m = track["state"].get6DCov()
            C = track["cov6"] = np.array([[m(i, j) for j in range(6)] for i in range(6)])
        pos, mom = track["pos"], track["mom"]
        pz = mom.z()
        dz = zEx - pos.z()
        tx, ty = mom.x() / pz, mom.y() / pz
        jx = np.array([1.0, 0.0, -tx, dz / pz, 0.0, -dz * tx / pz])
        jy = np.array([0.0, 1.0, -ty, 0.0, dz / pz, -dz * ty / pz])
        return float(np.sqrt(max(jx @ C @ jx, 0.0))), float(np.sqrt(max(jy @ C @ jy, 0.0)))

    def sigx_index(key):
        """Bin of the sigma accumulators: Veto 10+p, US 20+p, DS 30+2*p+(0 hor, 1 ver)."""
        if key[0] == 3:
            return 30 + 2 * key[1] + (1 if key[2] == "ver" else 0)
        return key[0] * 10 + key[1]

    n_total = M.GetEntries()
    n_process = min(max_ev, n_total) if max_ev > 0 else n_total
    print(f" ~ Run {run_nr} ({category}) partition {args.partition}: {n_process:,} events | "
          f"t0^DS in [{tds0_min:.2f}, {tds0_max:.2f}] ns, t0^SF in [{tsf0_min:.2f}, {tsf0_max:.2f}] ns", flush=True)

    lhc_synch = analysis.isLHCsynch(run_nr)
    n_filled = 0
    for n in range(n_process):
        if n and n % 50000 == 0:
            print(f"   [Run {run_nr}] {n:,} / {n_process:,} events, {n_filled:,} hits filled", flush=True)
        event = M.GetEvent(n)
        counters.Fill(0.5)

        if lhc_synch and hasattr(M, "xing") and isinstance(M.xing, dict) and not M.xing.get("IP1", True):
            continue
        if args.require_veto_scifi1:
            has_veto = any(h.isValid() and h.GetDetectorID() // 10000 == 1 for h in event.Digi_MuFilterHits)
            has_sf1 = any(h.isValid() and (h.GetStation() == 1 if hasattr(h, "GetStation")
                                           else h.GetDetectorID() // 1000000 == 1)
                          for h in event.Digi_ScifiHits)
            if not (has_veto or has_sf1):
                continue
        counters.Fill(1.5)

        # Qualified tracks
        ds_tracks, sf_tracks = [], []
        for trk in M.Reco_MuonTracks:
            fs = trk.getFitStatus()
            if not fs.isFitConverged() or fs.getNdf() == 0:
                continue
            chi2ndf = fs.getChi2() / fs.getNdf()
            if chi2ndf >= 5.0:
                continue
            fst = trk.getFittedState()
            mom = fst.getMom()
            if mom.z() == 0 or abs(mom.x() / mom.z()) >= 0.1 or abs(mom.y() / mom.z()) >= 0.1:
                continue
            ttype = trk.getTrackType() if hasattr(trk, "getTrackType") else trk.GetUniqueID()
            info = {"chi2ndf": chi2ndf, "track": trk, "pos": fst.getPos(), "mom": mom, "state": fst}
            if ttype == 3:
                ds_tracks.append(info)
            elif ttype == 1:
                sf_tracks.append(info)
        best_ds = min(ds_tracks, key=lambda t: t["chi2ndf"]) if ds_tracks else None
        best_sf = min(sf_tracks, key=lambda t: t["chi2ndf"]) if sf_tracks else None
        if not best_ds and not best_sf:
            continue
        counters.Fill(2.5)

        # Reference times
        tds0 = ds_reference_time(event.Digi_MuFilterHits, best_ds["track"] if best_ds else None)
        valid_ds = tds0 is not None and tds0_min <= tds0 <= tds0_max
        tsf0 = analysis.GetScifiAverageTime(M.Scifi, event.Digi_ScifiHits, mode="tsf0")
        if isinstance(tsf0, (tuple, list)):
            tsf0 = tsf0[0]
        valid_sf = tsf0 is not None and tsf0 != -999. and tsf0_min <= tsf0 <= tsf0_max
        if not (valid_ds or valid_sf):
            continue
        if valid_ds:
            counters.Fill(3.5)
        if valid_sf:
            counters.Fill(4.5)

        # Bars crossed: (system, plane[, orientation]) -> (detID, predicted position along the bar)
        expected = {}
        if best_ds:
            for pl, zEx in us_z.items():
                xEx, yEx = extrapolate(best_ds, zEx)
                node = find_node(xEx, yEx, zEx)
                if node and node.GetName().startswith("volMuUpstreamBar_"):
                    try:
                        d = int(node.GetName().split("_")[-1])
                    except ValueError:
                        continue
                    if passes_fiducial(d, xEx, yEx):
                        expected[(2, pl)] = (d, xEx, extrapolation_sigma(best_ds, zEx)[0])
            for (st, ori), zEx in ds_z.items():
                xEx, yEx = extrapolate(best_ds, zEx)
                node = find_node(xEx, yEx, zEx)
                prefix = "volMuDownstreamBar_hor_" if ori == "hor" else "volMuDownstreamBar_ver_"
                if node and node.GetName().startswith(prefix):
                    try:
                        d = int(node.GetName().split("_")[-1])
                    except ValueError:
                        continue
                    if passes_fiducial(d, xEx, yEx):
                        sx, sy = extrapolation_sigma(best_ds, zEx)
                        expected[(3, st, ori)] = (d, xEx if ori == "hor" else yEx, sx if ori == "hor" else sy)
        if best_sf:
            for pl, zEx in veto_z.items():
                xEx, yEx = extrapolate(best_sf, zEx)
                node = find_node(xEx, yEx, zEx)
                if node and node.GetName().startswith("volVetoBar_"):
                    try:
                        d = int(node.GetName().split("_")[-1])
                    except ValueError:
                        continue
                    if passes_fiducial(d, xEx, yEx):
                        sx, sy = extrapolation_sigma(best_sf, zEx)
                        expected[(1, pl)] = (d, yEx if pl >= 2 else xEx, sy if pl >= 2 else sx)

        for hit in event.Digi_MuFilterHits:
            if not hit.isValid():
                continue
            det_id = hit.GetDetectorID()
            s, p, b = analysis.parseDetID(det_id)
            if s == 3:
                key = (3, p, "ver" if b >= 60 else "hor")
            elif s in (1, 2):
                key = (s, p)
            else:
                continue
            exp = expected.get(key)
            if exp is None or exp[0] != det_id:
                continue
            pos_pred = exp[1]
            sigx_sum.Fill(sigx_index(key) + 0.5, exp[2] ** 2)
            sigx_n.Fill(sigx_index(key) + 0.5)
            signals = dict(hit.GetAllSignals())
            for sipm, clock in hit.GetAllTimes():
                if sipm < 0 or sipm > 15:
                    continue
                if s == 2 and analysis.IsSmallSiPMchannel(sipm):
                    continue
                if s == 1 and p >= 2 and sipm >= 8:
                    continue
                if s == 3 and ((b < 60 and sipm > 1) or (b >= 60 and sipm > 0)):
                    continue
                if det_id == 21005 and sipm == 15:
                    continue
                qdc = signals.get(sipm, -999.)
                if qdc == -999. or qdc <= 0:
                    continue
                t_sipm = clock * tdc2ns
                if valid_ds:
                    get_hist(det_id, sipm, "DS").Fill(pos_pred, qdc, tds0 - t_sipm)
                    n_filled += 1
                if valid_sf:
                    get_hist(det_id, sipm, "SF").Fill(pos_pred, qdc, tsf0 - t_sipm)
                    n_filled += 1
    counters.SetBinContent(6, n_filled)

    # 5. Write
    def get_dir(top, path):
        cur = top
        for part in path.split("/"):
            nxt = cur.GetDirectory(part)
            cur = nxt if nxt else cur.mkdir(part)
        return cur

    out = ROOT.TFile.Open(args.output, "RECREATE", "", 505)   # ZSTD level 5
    for (det_id, sipm, ref), h in sorted(hists.items()):
        get_dir(out, channel_path(det_id, sipm)).cd()
        h.Write(f"dt-{ref}", ROOT.TObject.kOverwrite)
    get_dir(out, "meta").cd()
    counters.Write("counters", ROOT.TObject.kOverwrite)
    sigx_sum.Write("sigx_sum", ROOT.TObject.kOverwrite)
    sigx_n.Write("sigx_n", ROOT.TObject.kOverwrite)
    out.Close()
    n_ch = len({(d, s) for d, s, _ in hists})
    print(f" ~ Run {run_nr} partition {args.partition} complete: {n_ch} SiPMs, {n_filled:,} hits filled "
          f"-> {args.output}", flush=True)
    os._exit(0)


if __name__ == "__main__":
    main()
