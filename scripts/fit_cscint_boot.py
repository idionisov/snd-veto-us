#!/usr/bin/env python3
"""
fit_cscint_boot.py
------------------
Extracts c_scint per SiPM from the merged cscint histograms (dt vs predicted position)
with bootstrap statistical errors and variation-based systematic errors.

Method
======
1. Per-slice peak position (one slice = one 1 cm position bin):
   Binned Poisson maximum-likelihood fit of a Gaussian whose expectation in each bin is the
   integral of the Gaussian over the bin (erf differences). Unlike a fit evaluated at bin
   centres, this stays unbiased when the peak width is comparable to or smaller than the
   0.25 ns dt bin (DS SiPMs). The fit window is +-h around the peak with
       h = max(k * sigma_ch, 2.5 bins),
   where sigma_ch is the median core width of the channel over all slices (window variations
   scale h by k / k_nominal; a window never has fewer than 5 bins). h is the same for
   every slice of a channel, so the window cannot introduce a position-dependent bias.
   The window is centred iteratively (wide pre-fit -> fit -> re-centre -> fit).

2. Straight-line fit dt = a + m * x over the fixed fit range, c_scint = side_sign / m.
   Nominal: every slice gets equal weight (ordinary least squares). dt(x) is measurably curved
   (see 'curvature_signif'), and for a curved dt(x) a variance-weighted slope depends on how
   many events land in each slice, i.e. on the run's beam profile. Equal weights make c_scint a
   fixed geometric quantity (mean slope over the range). Use --weighted to make the
   variance-weighted fit nominal instead; the other one is always evaluated as a variation.
   chi2/ndf is computed with the bootstrap errors of the slice positions, so it is a true
   goodness-of-fit (~1 when a straight line describes the data).

3. Statistical error: Poisson bootstrap. Each bin of the 2D histogram is resampled as
   Poisson(n); each event fills a given channel histogram at most once, so bins are
   independent Poisson counts. The full chain (window finding, slice fits, linear fit) is
   repeated on every replica. delta_c_stat = std of c over the replicas.

4. Systematic errors: each variation is evaluated on the same bootstrap replicas as the
   nominal fit. Its shift D = c_var - c_nom therefore has a well-defined statistical error
   sigma_D (spread of the per-replica differences). The contribution of a variation is the
   bias-corrected  sqrt(max(0, D^2 - sigma_D^2))  (Barlow, hep-ex/0207026); within a source the
   largest contribution is taken, and sources are added in quadrature.
     Estimator sources:  peak_window (k = 1.0, 2.0 vs nominal 1.5), t_binning (dt rebinned x2)
     Model sources:      fit_range (central 60% of the range), fit_weighting (weighted <-> unweighted)
   The model sources are non-zero only if dt(x) is not linear; also see 'chi2_ndf' (with
   bootstrap point errors, so chi2/ndf ~ 1 means a straight line describes the data) and
   'curvature' / 'curvature_signif' (quadratic term).

Not covered (needs re-filling the histograms): time-walk correction, track and fiducial cuts,
reference-time window. Compare the DS and SF reference results for a reference cross-check.

Usage
=====
  ./fit_cscint_boot.py -i /eos/user/i/idioniso/Timing/cscint/runs/run5120.root -o out.json -j 8
  ./fit_cscint_boot.py --input-dir /eos/user/i/idioniso/Timing/cscint/runs -r 5119 5120 -j 12
  ./fit_cscint_boot.py --selftest          # toy-MC closure test of bias and error coverage
"""

import os
for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")   # parallelism comes from worker processes
import re
import sys
import json
import time
import argparse
import multiprocessing
import numpy as np
from scipy.special import ndtr
from scipy import stats

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)


def get_channel_config(det_id: int, sipm: int):
    """(subsystem, fit_min, fit_max, side_sign, is_vertical) - identical to fit_cscint.get_channel_config."""
    subsys, pl, bar = det_id // 10000, (det_id % 10000) // 1000, det_id % 1000
    if subsys == 1:
        if pl >= 2:
            return "Veto", 13.0, 55.0, 1.0, True
        return "Veto", -42.0, -12.0, (1.0 if sipm < 8 else -1.0), False
    if subsys == 2:
        return "US", -55.0, -5.0, (1.0 if sipm < 8 else -1.0), False
    if subsys == 3:
        if bar >= 60:
            return "DS", 10.0, 66.0, 1.0, True
        return "DS", -55.0, -5.0, (1.0 if sipm == 0 else -1.0), False
    return "Unknown", -55.0, -5.0, (1.0 if sipm < 8 else -1.0), False


DEFAULTS = dict(
    n_boot=200,
    k_nominal=1.5,
    k_variations=(1.0, 2.0),
    prefit_half_width=1.0,     # ns, window of the wide pre-fit used to locate peaks and sigma_ch
    min_half_width_bins=3.5,   # nominal window is at least +-3.5 bins (7 bins); never below 5 bins
    min_slice_counts=30,       # counts in the fit window of the nominal histogram
    min_slices=8,
    min_entries=200,
    range_inner_frac=0.6,
    weighted=False,
    n_iter=15,
)

SYST_GROUPS = {
    "peak_window": "estimator",
    "t_binning": "estimator",
    "fit_range": "model",
    "fit_weighting": "model",
}

_INV_SQRT2PI = 1.0 / np.sqrt(2.0 * np.pi)


def _phi(z):
    return np.exp(-0.5 * z * z) * _INV_SQRT2PI


# ----------------------------------------------------------------------------------------
# Vectorised binned Poisson ML fit of a bin-integrated Gaussian
# ----------------------------------------------------------------------------------------
def fit_gauss_binned(n, lo, bw, mu0, s0, n_iter=15, s_min=0.02, s_max=5.0):
    """
    Fisher-scoring fit of B independent problems at once.
      n  : (B, W) counts in the window
      lo : (B, W) lower bin edges
    Model: lambda_j = N * [Phi((lo_j + bw - mu)/s) - Phi((lo_j - mu)/s)]
    Returns mu, sigma, mu_err (from the inverse Fisher information), ok mask.
    """
    B, W = n.shape
    hi = lo + bw
    ntot = n.sum(1)
    mu = np.asarray(mu0, dtype=float).copy()
    s = np.clip(np.asarray(s0, dtype=float), s_min, s_max).copy()
    ok = ntot > 0

    def terms(mu, s):
        zl = (lo - mu[:, None]) / s[:, None]
        zh = (hi - mu[:, None]) / s[:, None]
        P = np.clip(ndtr(zh) - ndtr(zl), 1e-300, None)
        return zl, zh, P

    _, _, P = terms(mu, s)
    N = ntot / np.clip(P.sum(1), 1e-6, None)

    def fisher(mu, s, N):
        # score g and the 6 independent entries of the symmetric Fisher matrix
        zl, zh, P = terms(mu, s)
        lam = np.clip(N[:, None] * P, 1e-300, None)
        fl, fh = _phi(zl), _phi(zh)
        J0 = P
        J1 = N[:, None] * (fl - fh) / s[:, None]
        J2 = N[:, None] * (zl * fl - zh * fh) / s[:, None]
        r = n / lam - 1.0
        g = np.stack([(r * J0).sum(1), (r * J1).sum(1), (r * J2).sum(1)], axis=1)
        w = 1.0 / lam
        wJ0, wJ1 = w * J0, w * J1
        I = ((wJ0 * J0).sum(1), (wJ0 * J1).sum(1), (wJ0 * J2).sum(1),
             (wJ1 * J1).sum(1), (wJ1 * J2).sum(1), (w * J2 * J2).sum(1))
        return g, I

    def inv_sym3(I):
        a, b, c, d, e, f = I            # [[a b c] [b d e] [c e f]]
        with np.errstate(all="ignore"):
            A, Bc, Cc = d * f - e * e, c * e - b * f, b * e - c * d
            det = a * A + b * Bc + c * Cc
            inv = np.stack([A, Bc, Cc,
                            Bc, a * f - c * c, b * c - a * e,
                            Cc, b * c - a * e, a * d - b * b], axis=1).reshape(-1, 3, 3) / det[:, None, None]
        good = np.isfinite(inv).all(axis=(1, 2)) & (det > 0) & (a > 0) & (d > 0) & (f > 0)
        return inv, good

    for _ in range(n_iter):
        g, I = fisher(mu, s, N)
        inv, good = inv_sym3(I)
        good &= ok & np.isfinite(g).all(axis=1)
        d = np.where(good[:, None], np.einsum("bkl,bl->bk", np.nan_to_num(inv), np.nan_to_num(g)), 0.0)
        dmu = np.clip(d[:, 1], -0.5 * s, 0.5 * s)
        ds = np.clip(d[:, 2], -0.5 * s, 0.5 * s)
        newN = N + d[:, 0]
        N = np.where(newN > 0, newN, 0.5 * N)
        mu = mu + dmu
        s = np.clip(s + ds, s_min, s_max)
        ok = ok & good
        if not np.any(np.abs(dmu[ok]) > 1e-7):
            break

    g, I = fisher(mu, s, N)
    inv, good = inv_sym3(I)
    good &= ok
    mu_err = np.sqrt(np.clip(np.where(good, inv[:, 1, 1], np.nan), 0, None))
    win_lo, win_hi = lo[:, 0], hi[:, -1]
    ok = good & np.isfinite(mu) & (mu > win_lo) & (mu < win_hi) & (s > s_min * 1.01) & (s < s_max * 0.99)
    return mu, s, mu_err, ok


def _window_fit(C, te, half_width, mu_start, s_start, n_iter):
    """Fit every row of C (M, nt) in a window of fixed width centred on mu_start."""
    M, nt = C.shape
    bw = te[1] - te[0]
    W = int(min(nt, max(5, int(round(2.0 * half_width / bw)))))
    start = np.rint((mu_start - te[0]) / bw - 0.5 * W)
    start = np.clip(np.nan_to_num(start, nan=0.0), 0, nt - W).astype(int)
    idx = start[:, None] + np.arange(W)[None, :]
    n = np.take_along_axis(C, idx, axis=1)
    lo = te[0] + idx * bw
    mu, s, mu_err, ok = fit_gauss_binned(n, lo, bw, mu_start, s_start, n_iter=n_iter)
    return mu, s, mu_err, ok, n.sum(1)


def locate_peaks(C, te, k, cfg, sigma_ch=None):
    """
    Peak positions for all rows of C with shape (R+1, P, nt); row 0 is the nominal histogram.
    Returns dict with mu (R+1, P) [NaN where the fit failed], nominal window counts, sigma_ch.
    """
    R1, P, nt = C.shape
    flat = C.reshape(R1 * P, nt)
    bw = te[1] - te[0]
    tc = 0.5 * (te[1:] + te[:-1])
    # start: mode of the [1,2,1]-smoothed slice
    sm = flat.copy()
    sm[:, 1:-1] = flat[:, :-2] + 2 * flat[:, 1:-1] + flat[:, 2:]
    mu_init = tc[np.argmax(sm, axis=1)]
    # wide pre-fit -> peak position and core width
    mu0, s0, _, ok0, _ = _window_fit(flat, te, max(cfg["prefit_half_width"], 3 * bw),
                                     mu_init, np.full(len(mu_init), 0.3), cfg["n_iter"])
    mu0 = np.where(ok0, mu0, mu_init)
    s0 = np.where(ok0, s0, 0.3)
    if sigma_ch is None:
        s_nom = s0.reshape(R1, P)[0][ok0.reshape(R1, P)[0]]
        sigma_ch = float(np.median(s_nom)) if len(s_nom) else 0.3
    k_nom = cfg["k_nominal"]
    h = (k / k_nom) * max(k_nom * sigma_ch, cfg["min_half_width_bins"] * bw)
    # fit, re-centre, fit
    mu1, s1, _, ok1, _ = _window_fit(flat, te, h, mu0, s0, cfg["n_iter"])
    mu1 = np.where(ok1, mu1, mu0)
    mu2, s2, err2, ok2, ncnt = _window_fit(flat, te, h, mu1, np.where(ok1, s1, s0), cfg["n_iter"])
    mu2 = np.where(ok2, mu2, np.nan)
    return {
        "mu": mu2.reshape(R1, P),
        "mu_err_fisher": err2.reshape(R1, P)[0],
        "sigma": s2.reshape(R1, P)[0],
        "win_counts": ncnt.reshape(R1, P)[0],
        "sigma_ch": sigma_ch,
        "half_width": h,
    }


# ----------------------------------------------------------------------------------------
# Batched weighted polynomial fits
# ----------------------------------------------------------------------------------------
def _robust_std(a, axis=0):
    q75, q25 = np.nanpercentile(a, [75, 25], axis=axis)
    return (q75 - q25) / 1.349


def wls_line(X, Y, w):
    """Weighted straight-line fit of each row of Y (M, P) [NaN = missing]. X centred internally."""
    x0 = X.mean()
    Xc = X - x0
    Wm = np.where(np.isfinite(Y), w[None, :], 0.0)
    Yz = np.nan_to_num(Y)
    S, Sx, Sxx = Wm.sum(1), (Wm * Xc).sum(1), (Wm * Xc * Xc).sum(1)
    Sy, Sxy = (Wm * Yz).sum(1), (Wm * Xc * Yz).sum(1)
    D = S * Sxx - Sx ** 2
    with np.errstate(invalid="ignore", divide="ignore"):
        b = (S * Sxy - Sx * Sy) / D
        a_c = (Sxx * Sy - Sx * Sxy) / D
        b_err = np.sqrt(S / D)
        chi2 = (Wm * (Yz - a_c[:, None] - b[:, None] * Xc[None, :]) ** 2).sum(1)
    ndf = (Wm > 0).sum(1) - 2
    return {"a": a_c - b * x0, "b": b, "b_err": b_err, "chi2": chi2, "ndf": ndf}


def wls_quad_curvature(X, Y, w):
    """Quadratic coefficient of a weighted parabola fit for each row of Y."""
    Xc = (X - X.mean())
    Wm = np.where(np.isfinite(Y), w[None, :], 0.0)
    Yz = np.nan_to_num(Y)
    V = np.stack([np.ones_like(Xc), Xc, Xc * Xc], axis=1)            # (P, 3)
    A = np.einsum("mp,pk,pl->mkl", Wm, V, V)
    rhs = np.einsum("mp,pk,mp->mk", Wm, V, Yz)
    good = np.linalg.slogdet(A)[0] > 0
    A = np.where(good[:, None, None], A, np.eye(3))
    beta = np.linalg.solve(A, rhs[..., None])[..., 0]
    return np.where(good, beta[:, 2], np.nan)


# ----------------------------------------------------------------------------------------
# One histogram
# ----------------------------------------------------------------------------------------
def fit_histogram(H, xe, te, fit_min, fit_max, side_sign, rng, cfg=DEFAULTS, save_points=False):
    xc = 0.5 * (xe[1:] + xe[:-1])
    sel = (xc >= fit_min) & (xc <= fit_max)
    C0 = np.asarray(H, dtype=float)[sel]
    X_all = xc[sel]
    if C0.sum() < cfg["min_entries"]:
        return None
    # drop near-empty slices before bootstrapping (cheap pre-selection)
    pre = C0.sum(1) >= cfg["min_slice_counts"]
    if pre.sum() < cfg["min_slices"]:
        return None
    C0, X_all = C0[pre], X_all[pre]
    R = cfg["n_boot"]
    P, nt = C0.shape

    C = np.empty((R + 1, P, nt))
    C[0] = C0
    C[1:] = rng.poisson(C0, size=(R, P, nt))

    # Nominal and estimator variations
    est = {"nominal": locate_peaks(C, te, cfg["k_nominal"], cfg)}
    for k in cfg["k_variations"]:
        est[f"window_k{k:g}"] = locate_peaks(C, te, k, cfg, sigma_ch=est["nominal"]["sigma_ch"])
    nt2 = (nt // 2) * 2
    C2 = C[..., :nt2].reshape(R + 1, P, nt2 // 2, 2).sum(-1)
    est["t_rebin2"] = locate_peaks(C2, te[: nt2 + 1 : 2], cfg["k_nominal"], cfg)
    del C, C2

    # Common slice set: nominal fit valid everywhere with enough counts in the window
    keep = est["nominal"]["win_counts"] >= cfg["min_slice_counts"]
    for e in est.values():
        keep &= np.isfinite(e["mu"][0])
    if keep.sum() < cfg["min_slices"]:
        return None
    X = X_all[keep]
    Y = {name: e["mu"][:, keep] for name, e in est.items()}
    sig = {name: _robust_std(y[1:], axis=0) for name, y in Y.items()}
    for name in sig:
        sig[name] = np.where(np.isfinite(sig[name]) & (sig[name] > 0), sig[name], np.nan)
    # slices whose bootstrap spread is undefined get dropped everywhere
    good_sig = np.all([np.isfinite(s) for s in sig.values()], axis=0)
    if good_sig.sum() < cfg["min_slices"]:
        return None
    X = X[good_sig]
    Y = {k: v[:, good_sig] for k, v in Y.items()}
    sig = {k: v[good_sig] for k, v in sig.items()}

    span_c = 0.5 * (fit_min + fit_max)
    inner = np.abs(X - span_c) <= 0.5 * cfg["range_inner_frac"] * (fit_max - fit_min)

    def c_of(fit):
        with np.errstate(divide="ignore", invalid="ignore"):
            return side_sign / fit["b"]

    # Weights for the straight-line fits: bootstrap variance (weighted) or equal (default)
    wt = {name: (1.0 / sig[name] ** 2 if cfg["weighted"] else np.ones_like(sig[name])) for name in sig}
    alt_w = np.ones_like(X) if cfg["weighted"] else 1.0 / sig["nominal"] ** 2
    fits = {
        "nominal": wls_line(X, Y["nominal"], wt["nominal"]),
        "t_rebin2": wls_line(X, Y["t_rebin2"], wt["t_rebin2"]),
        "fit_weighting": wls_line(X, Y["nominal"], alt_w),
    }
    for k in cfg["k_variations"]:
        nm = f"window_k{k:g}"
        fits[nm] = wls_line(X, Y[nm], wt[nm])
    if inner.sum() >= max(5, cfg["min_slices"] // 2):
        fits["fit_range"] = wls_line(X[inner], Y["nominal"][:, inner], wt["nominal"][inner])

    nom = fits["nominal"]
    c = {name: c_of(f) for name, f in fits.items()}
    c_nom = float(c["nominal"][0])
    if not np.isfinite(c_nom) or c_nom <= 0 or c_nom > 50:
        return None
    # Goodness of fit of the nominal line using the bootstrap point errors
    resid = Y["nominal"][0] - (nom["a"][0] + nom["b"][0] * X)
    chi2_honest = float(np.sum((resid / sig["nominal"]) ** 2))
    ndf_honest = int(len(X) - 2)
    # Analytic slope error for the chosen weights with the bootstrap point variances (sandwich)
    wv, xv = wt["nominal"], X - np.sum(wt["nominal"] * X) / np.sum(wt["nominal"])
    b_err_analytic = float(np.sqrt(np.sum((wv * xv) ** 2 * sig["nominal"] ** 2)) / np.sum(wv * xv ** 2))
    c_boot = c["nominal"][1:]
    c_boot = c_boot[np.isfinite(c_boot)]
    delta_stat = float(np.std(c_boot, ddof=1))
    b0, b0_err = float(nom["b"][0]), b_err_analytic

    # Systematic variations: Barlow-corrected shifts from correlated replicas
    variations = {}
    source_contrib = {}
    for name, cv in c.items():
        if name == "nominal":
            continue
        diff = cv[1:] - c["nominal"][1:]
        diff = diff[np.isfinite(diff)]
        shift = float(cv[0] - c_nom)
        shift_stat = float(np.std(diff, ddof=1)) if len(diff) > 2 else np.nan
        contrib = float(np.sqrt(max(0.0, shift ** 2 - shift_stat ** 2))) if np.isfinite(shift_stat) else abs(shift)
        variations[name] = {"c": float(cv[0]), "shift": shift, "shift_stat": shift_stat,
                            "significance": shift / shift_stat if shift_stat and shift_stat > 0 else None,
                            "contribution": contrib}
        source = "peak_window" if name.startswith("window_k") else ("t_binning" if name == "t_rebin2" else name)
        source_contrib[source] = max(source_contrib.get(source, 0.0), contrib)

    syst_est = float(np.sqrt(sum(v ** 2 for s, v in source_contrib.items() if SYST_GROUPS[s] == "estimator")))
    syst_mod = float(np.sqrt(sum(v ** 2 for s, v in source_contrib.items() if SYST_GROUPS[s] == "model")))
    syst = float(np.hypot(syst_est, syst_mod))

    curv = wls_quad_curvature(X, Y["nominal"], 1.0 / sig["nominal"] ** 2)
    curv_err = float(np.nanstd(curv[1:], ddof=1))
    chi2, ndf = chi2_honest, ndf_honest

    res = {
        "c_scint": c_nom,
        "delta_c_stat": delta_stat,
        "delta_c_syst": syst,
        "delta_c_tot": float(np.hypot(delta_stat, syst)),
        "delta_c_syst_estimator": syst_est,
        "delta_c_syst_model": syst_mod,
        "delta_c_fit": delta_stat,                      # alias for code reading the old JSON format
        "delta_c_stat_analytic": abs(b0_err / b0 ** 2),
        "c_boot_mean": float(np.mean(c_boot)),
        "c_boot_q16": float(np.percentile(c_boot, 16)),
        "c_boot_q84": float(np.percentile(c_boot, 84)),
        "n_boot_valid": int(len(c_boot)),
        "syst_sources": source_contrib,
        "variations": variations,
        "slope": b0,
        "slope_err": b0_err,
        "slope_err_boot": float(np.nanstd(nom["b"][1:], ddof=1)),
        "intercept": float(nom["a"][0]),
        "chi2": chi2,
        "ndf": ndf,
        "chi2_ndf": chi2 / max(ndf, 1),
        "chi2_pvalue": float(stats.chi2.sf(chi2, max(ndf, 1))),
        "curvature": float(curv[0]),
        "curvature_err": curv_err,
        "curvature_signif": float(curv[0] / curv_err) if curv_err > 0 else None,
        "n_points": int(len(X)),
        "weighted_fit": bool(cfg["weighted"]),
        "sigma_core": float(est["nominal"]["sigma_ch"]),
        "window_half_width": float(est["nominal"]["half_width"]),
        "n_entries": float(C0.sum()),
        "fit_min": fit_min,
        "fit_max": fit_max,
    }
    if save_points:
        res["points"] = {"x": X.tolist(), "y": Y["nominal"][0].tolist(), "ey": sig["nominal"].tolist()}
    return res


# ----------------------------------------------------------------------------------------
# File level
# ----------------------------------------------------------------------------------------
_G = {}


def _init_worker(root_path, cfg, seed, run_nr, refs, save_points):
    import uproot
    _G.update(f=uproot.open(root_path), cfg=cfg, seed=seed, run=run_nr, refs=refs, save_points=save_points)


def _process_channel(key):
    f, cfg = _G["f"], _G["cfg"]
    det_id, sipm = (int(p) for p in key.split("_"))
    subsys, fmin, fmax, side_sign, is_vert = get_channel_config(det_id, sipm)
    out = {}
    for ref_i, ref in enumerate(_G["refs"]):
        name = f"{key}/dt-{ref}"
        try:
            H, xe, te = f[name].to_numpy()
        except Exception:
            continue
        rng = np.random.default_rng([_G["seed"], _G["run"], det_id, sipm, ref_i])
        try:
            r = fit_histogram(H, xe, te, fmin, fmax, side_sign, rng, cfg, _G["save_points"])
        except Exception as e:  # keep going, but record the failure
            print(f"[WARN] {name}: {e}", file=sys.stderr)
            r = None
        if r is not None:
            r.update(sipm=sipm, detID=det_id, subsystem=subsys, is_vertical=is_vert)
            out[ref] = r
    return key, out


def _summary(results):
    summ = {}
    for ref, chans in results.items():
        summ[ref] = {"n_channels": len(chans), "subsystems": {}}
        for sub in ("Veto", "US", "DS"):
            v = [r for r in chans.values() if r["subsystem"] == sub]
            if not v:
                continue
            g = lambda k: float(np.median([r[k] for r in v]))
            summ[ref]["subsystems"][sub] = {
                "n_channels": len(v), "median_c": g("c_scint"), "median_delta_c_stat": g("delta_c_stat"),
                "median_delta_c_syst": g("delta_c_syst"), "median_chi2_ndf": g("chi2_ndf"),
            }
    return summ


def fit_file(root_path, n_jobs=4, cfg=DEFAULTS, seed=12345, refs=("DS", "SF"),
             channels=None, save_points=False, verbose=False):
    import uproot
    m = re.search(r"run(\d+)", os.path.basename(root_path))
    run_nr = int(m.group(1)) if m else 0
    with uproot.open(root_path) as f:
        keys = sorted({k.split("/")[0].split(";")[0] for k in f.keys(recursive=False)})
    keys = [k for k in keys if re.fullmatch(r"\d+_\d+", k) and k != "21005_15"]
    if channels:
        keys = [k for k in keys if k in set(channels)]
    t0 = time.time()
    results = {ref: {} for ref in refs}
    init_args = (root_path, cfg, seed, run_nr, refs, save_points)
    if n_jobs > 1:
        ctx = multiprocessing.get_context("fork")
        with ctx.Pool(n_jobs, initializer=_init_worker, initargs=init_args) as pool:
            it = pool.imap_unordered(_process_channel, keys, chunksize=4)
            for i, (key, out) in enumerate(it, 1):
                for ref, r in out.items():
                    results[ref][key] = r
                if verbose and i % 100 == 0:
                    print(f"   run {run_nr}: {i}/{len(keys)} channels ({time.time() - t0:.0f} s)", flush=True)
    else:
        _init_worker(*init_args)
        for i, key in enumerate(keys, 1):
            _, out = _process_channel(key)
            for ref, r in out.items():
                results[ref][key] = r
            if verbose and i % 100 == 0:
                print(f"   run {run_nr}: {i}/{len(keys)} channels ({time.time() - t0:.0f} s)", flush=True)
    for ref in refs:
        results[ref] = dict(sorted(results[ref].items()))
    results["summary"] = _summary({r: results[r] for r in refs})
    results["method"] = {
        "script": "fit_cscint_boot.py", "seed": seed, "run": run_nr, "input": root_path,
        "config": {k: (list(v) if isinstance(v, tuple) else v) for k, v in cfg.items()},
        "elapsed_s": round(time.time() - t0, 1),
    }
    return results


# ----------------------------------------------------------------------------------------
# Toy-MC closure test
# ----------------------------------------------------------------------------------------
def _toy_hist(rng, X, xe, te, c_true, side_sign, sigma, n_per_slice, tail_frac, tail_tau, offset):
    H = np.zeros((len(xe) - 1, len(te) - 1))
    ix = np.searchsorted(xe, X) - 1
    for x, i in zip(X, ix):
        n = rng.poisson(n_per_slice)
        t = offset + side_sign * x / c_true + rng.normal(0, sigma, n)
        is_tail = rng.random(n) < tail_frac
        t[is_tail] -= rng.exponential(tail_tau, is_tail.sum())
        H[i] = np.histogram(t, bins=te)[0]
    return H


def selftest(n_toys=40, n_boot=100, seed=1):
    cfg = dict(DEFAULTS, n_boot=n_boot)
    xe = np.arange(-60.0, 0.0 + 1e-9, 1.0)
    te = np.linspace(-27.5, 27.5, 221)
    fit_min, fit_max = -55.0, -5.0
    X = 0.5 * (xe[1:] + xe[:-1])
    X = X[(X >= fit_min) & (X <= fit_max)]
    scenarios = [
        # name, c_true, sigma [ns], events/slice, tail fraction, tail tau [ns]
        ("US-like (sigma 0.45, left tail)", 13.8, 0.45, 30000, 0.15, 0.8),
        ("DS-like (sigma 0.12 < 0.25 ns bin)", 14.5, 0.12, 4000, 0.05, 0.5),
        ("low stats (sigma 0.4, 200/slice)", 14.0, 0.40, 200, 0.10, 0.8),
    ]
    rng = np.random.default_rng(seed)
    print(f"Toy-MC closure: {n_toys} toys x {n_boot} bootstrap replicas per scenario\n")
    print(f"{'scenario':38s} {'bias [cm/ns]':>13s} {'bias/sigma':>10s} {'<delta_stat>':>12s} "
          f"{'toy RMS':>9s} {'RMS/<d_stat>':>12s} {'<chi2/ndf>':>10s} {'<syst>':>8s}")
    for name, c_true, sigma, nps, tf, tau in scenarios:
        cs, ds, chi, sy = [], [], [], []
        for t in range(n_toys):
            H = _toy_hist(rng, X, xe, te, c_true, 1.0, sigma, nps, tf, tau, offset=rng.uniform(5, 6))
            r = fit_histogram(H, xe, te, fit_min, fit_max, 1.0, np.random.default_rng([seed, t]), cfg)
            if r is None:
                continue
            cs.append(r["c_scint"]); ds.append(r["delta_c_stat"]); chi.append(r["chi2_ndf"]); sy.append(r["delta_c_syst"])
        cs, ds = np.array(cs), np.array(ds)
        bias, rms, md = cs.mean() - c_true, cs.std(ddof=1), ds.mean()
        print(f"{name:38s} {bias:+13.4f} {bias / (rms / np.sqrt(len(cs))):+10.2f} {md:12.4f} "
              f"{rms:9.4f} {rms / md:12.2f} {np.mean(chi):10.2f} {np.mean(sy):8.4f}")
    print("\nExpect: bias/sigma ~ +-2 (bias in units of its own MC error), RMS/<d_stat> ~ 1, chi2/ndf ~ 1, "
          "syst ~ stat-sized or smaller (line is exactly linear in the toys).")


# ----------------------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-i", "--input", help="merged run ROOT file (runs/run<RUN>.root)")
    ap.add_argument("--input-dir", default="/eos/user/i/idioniso/Timing/cscint/runs")
    ap.add_argument("-r", "--runs", nargs="+", type=int, help="runs to process from --input-dir")
    ap.add_argument("-o", "--output", default="/eos/user/i/idioniso/Timing/cscint/fits_boot",
                    help="output JSON file (single input) or directory")
    ap.add_argument("-j", "--jobs", type=int, default=8)
    ap.add_argument("-B", "--n-boot", type=int, default=DEFAULTS["n_boot"])
    ap.add_argument("--seed", type=int, default=12345)
    ap.add_argument("--k-nominal", type=float, default=DEFAULTS["k_nominal"])
    ap.add_argument("--k-variations", type=float, nargs="+", default=list(DEFAULTS["k_variations"]))
    ap.add_argument("--min-slice-counts", type=int, default=DEFAULTS["min_slice_counts"])
    ap.add_argument("--weighted", action="store_true",
                    help="nominal line fit weighted by the slice variances (default: equal weights)")
    ap.add_argument("--refs", nargs="+", default=["DS", "SF"], choices=["DS", "SF"])
    ap.add_argument("--channels", nargs="+", help="only these channels (e.g. 20002_3), for testing")
    ap.add_argument("--save-points", action="store_true", help="store slice points (x, y, ey) in the JSON")
    ap.add_argument("-f", "--force", action="store_true", help="overwrite existing output")
    ap.add_argument("--selftest", action="store_true", help="run the toy-MC closure test and exit")
    ap.add_argument("--toys", type=int, default=40)
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()

    cfg = dict(DEFAULTS, n_boot=a.n_boot, k_nominal=a.k_nominal, k_variations=tuple(a.k_variations),
               min_slice_counts=a.min_slice_counts, weighted=a.weighted)
    if a.selftest:
        selftest(n_toys=a.toys, n_boot=min(a.n_boot, 100), seed=a.seed)
        return

    if a.input:
        inputs = [a.input]
    elif a.runs:
        inputs = [os.path.join(a.input_dir, f"run{r}.root") for r in a.runs]
    else:
        inputs = sorted(f for f in (os.path.join(a.input_dir, x) for x in os.listdir(a.input_dir))
                        if re.fullmatch(r"run\d+\.root", os.path.basename(f)))

    single_file_out = a.output.endswith(".json") and len(inputs) == 1
    if not single_file_out:
        os.makedirs(a.output, exist_ok=True)
    for path in inputs:
        if not os.path.exists(path):
            print(f"[ERROR] missing input {path}", file=sys.stderr)
            continue
        run = re.search(r"run(\d+)", os.path.basename(path)).group(1)
        out = a.output if single_file_out else os.path.join(a.output, f"run{run}_cscint.json")
        if os.path.exists(out) and not a.force:
            print(f"[SKIP] {out} exists (use -f to overwrite)")
            continue
        print(f"[RUN {run}] {path} -> {out}  (B={cfg['n_boot']}, jobs={a.jobs})", flush=True)
        res = fit_file(path, n_jobs=a.jobs, cfg=cfg, seed=a.seed, refs=tuple(a.refs),
                       channels=a.channels, save_points=a.save_points, verbose=a.verbose)
        tmp = out + ".tmp"
        with open(tmp, "w") as jf:
            json.dump(res, jf, indent=1)
        os.replace(tmp, out)
        s = res["summary"]
        for ref in a.refs:
            for sub, v in s.get(ref, {}).get("subsystems", {}).items():
                print(f"   {ref}/{sub:4s}: {v['n_channels']:4d} ch | c~{v['median_c']:.2f} | "
                      f"stat {v['median_delta_c_stat']:.3f} | syst {v['median_delta_c_syst']:.3f} | "
                      f"chi2/ndf {v['median_chi2_ndf']:.2f}")
        print(f"   done in {res['method']['elapsed_s']} s", flush=True)


if __name__ == "__main__":
    main()
