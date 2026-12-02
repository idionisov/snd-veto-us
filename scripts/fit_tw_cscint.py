#!/usr/bin/env python3
"""
fit_tw_cscint.py
----------------
Joint fit of the effective signal speed c_scint and the time-walk curve for every SiPM, from
the 3D histograms (position x QDC x raw dt) filled by scripts/tw_cscint_fill.py.
DS-reference (dt-DS) and SciFi-reference (dt-SF) histograms are fitted separately.

Model for the peak position of raw dt in a (position, QDC) cell:

    mu(x, Q) = a + m * (x - x0) + A / (Q - Qp) + gamma * Q ,     c_scint = side_sign / m

This is the time-walk form of fit_timewalk.py, alpha / (beta*Q - QDC0) + gamma*Q, with the
scale degeneracy of (alpha, beta, QDC0) removed: A = alpha/beta, Qp = QDC0/beta. The output also
lists it as alpha = A, beta = 1, qdc0 = Qp, gamma, so cscint_tw.get_tw_shift() works unchanged.

Method
======
1. Cells: every (position bin, QDC bin) inside the position fit range with QDC >= q_min.
   The dt peak of each cell is found with the bin-integrated Gaussian ML fit of
   fit_cscint_boot.py (fixed window +-max(1.5 sigma_ch, 3.5 bins) per channel).
2. Surface fit: for fixed Qp the model is linear in (a, m, A, gamma), so Qp is profiled on a
   grid (refined parabolically) and the linear part is solved exactly. The 1/(Q - Qp) term is
   averaged over each QDC bin (the curve is steep at low QDC); the other terms are linear in
   their variable, so bin centres are exact. Nominal: cells weighted by their bootstrap
   variance (the joint model is meant to describe the data; chi2/ndf tells whether it does).
3. Statistical errors: Poisson bootstrap of the 3D histogram, full chain repeated per replica.
4. Systematics on c_scint (same replicas, Barlow-corrected shifts, as in fit_cscint_boot.py):
     peak_window (k = 1.0, 2.0), fit_weighting (unweighted cells), fit_range (central 60 % in
     position), q_range (cells with QDC >= q_min_syst only: tests the time-walk shape at low QDC).
5. Diagnostics:
     c_qbins          slope fitted separately in each QDC bin. At fixed QDC the time-walk is
                      constant, so these are time-walk free. 'c_qbins_chi2_ndf' ~ 1 and
                      'c_qbins_trend_signif' ~ 0 mean position and QDC effects are separable.
     c_scint_noTW     c from the QDC-integrated 2D projection (what fit_cscint_boot.py measures).
                      c_scint - c_scint_noTW is the bias that time-walk introduced in the 2D fit.
     corr_m_A         bootstrap correlation of slope and time-walk amplitude (identifiability).
     tw_curve         time-walk A/(Q-Qp)+gamma*Q at reference QDC values with bootstrap errors.

Usage
=====
  ./fit_tw_cscint.py -i /eos/user/i/idioniso/Timing/TW/runs/run5120.root -j 8
  ./fit_tw_cscint.py -r 5120 5122 -j 8 -B 100
  ./fit_tw_cscint.py --selftest             # toy-MC closure test
"""

import os
import warnings
for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")
import re
import sys
import json
import time
import argparse
import multiprocessing
import numpy as np

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from fit_cscint_boot import locate_peaks, wls_line, fit_histogram, get_channel_config, _robust_std  # noqa: E402
from fit_cscint_boot import DEFAULTS as BOOT_DEFAULTS  # noqa: E402
from tw_cscint_fill import parse_channel_path  # noqa: E402

DEFAULTS = dict(
    n_boot=100,
    k_nominal=1.5,
    k_variations=(1.0, 2.0),
    prefit_half_width=1.0,
    min_half_width_bins=3.5,
    n_iter=15,
    min_cell_counts=30,
    min_cells=20,
    min_qbins=3,
    q_min=2.0,                 # lowest QDC bin edge used (QDC bins 1-2 bias the time-walk shape, see selftest)
    q_min_syst=4.0,
    q_max=None,                # highest QDC bin edge used (None = no upper cut)
    alt_fits="default",        # alternative surface models / QDC ranges stored per SiPM ("default", "none", or a dict)
    range_inner_frac=0.6,
    weighted=True,
    eta_grid=tuple(np.linspace(np.log(0.02), np.log(400.0), 90)),
    min_xcells_per_q=5,
    tw_q_points=(1.5, 3.0, 5.0, 10.0, 20.0, 50.0, 100.0),
    with_2d=True,
    n_boot_2d=100,
    curvature=True,            # add q2 (x - x0)^2 to the surface (QDC-independent curvature of dt(x))
    sigma_x=None,              # track extrapolation uncertainty [cm] of this SiPM's plane; None = ignore
    x_res_variations=(0.0, 2.0),   # sigma_x multipliers for the "x_resolution" systematic
)

SYST_GROUPS = {"peak_window": "estimator", "fit_weighting": "model", "fit_range": "model", "q_range": "model",
               "x_resolution": "model"}


# ----------------------------------------------------------------------------------------
# Surface fit, vectorised over bootstrap replicas
# ----------------------------------------------------------------------------------------
def _bin_avg_inv(ql, qh, qp):
    """Mean of 1/(Q - qp) over [ql, qh]; ql, qh: (P,), qp: (M,) -> (M, P)."""
    with np.errstate(invalid="ignore", divide="ignore"):       # NaN where the pole lies above a cell edge (outside a fit's own range)
        return np.log((qh[None, :] - qp[:, None]) / (ql[None, :] - qp[:, None])) / (qh - ql)[None, :]


Q_REF = 20.0
EXTRA_TERMS = ("lnq", "inv2", "quadq", "xlnq")
#   lnq   : b  * ln(Q / 20)
#   inv2  : A2 * ((q_floor - Qp) / (Q - Qp))^2        (second, steeper time-walk component with the same pole)
#   quadq : d  * (Q / 100)^2
#   xlnq  : k  * (x - x0) * ln(Q / 20)            slope depends on QDC: c(Q) = side / (m + k ln(Q/20)); c_scint is c at Q = 20
#   pexp    : time-walk A / (Q - Qp)^p with a free exponent p (profiled on P_GRID with the nominal replica; the other replicas use that p)
#   lowq_flat: QDC bins that lose (almost) all their cells (< min_xcells_per_q survive) are replaced by ONE point each: the position terms of the
#              nominal fit are removed from every position bin (replica by replica), the position bins are summed and the peak is located.
#              The point constrains a + TW(Q) only (no slope information). Often the lowest QDC bins, sometimes the top ones.
ALT_Q_GRID = (2, 3, 4, 6, 8, 10, 15, 20, 30, 50, 75, 100, 150, 200)
DEFAULT_ALT_FITS = {
    "lnq": dict(extra=("lnq",)),
    "inv2": dict(extra=("inv2",)),
    "quadq": dict(extra=("quadq",)),
    "lnq_inv2": dict(extra=("lnq", "inv2")),
    "xlnq": dict(extra=("xlnq",)),
    "lnq_xlnq": dict(extra=("lnq", "xlnq")),
    "qmin4": dict(q_min=4.0), "qmin6": dict(q_min=6.0), "qmin8": dict(q_min=8.0),
    "qmax60": dict(q_max=60.0), "qmax100": dict(q_max=100.0),
    "qmin6_qmax100": dict(q_min=6.0, q_max=100.0),
    "lnq_qmin4": dict(q_min=4.0, extra=("lnq",)),
    "lnq_qmax100": dict(q_max=100.0, extra=("lnq",)),
    "lowq_flat": dict(lowq_flat=True),
    "lowq_flat_lnq": dict(lowq_flat=True, extra=("lnq",)),
}
# Free-exponent variants: tested on run 5408 (30 SiPMs per group), no better than lnq and the exponent sits at the grid edge for 30-97 % of SiPMs,
# so they are not stored by default (--alt-fits all).
EXTRA_ALT_FITS = {
    "pexp": dict(pexp=True),
    "lowq_flat_pexp": dict(lowq_flat=True, pexp=True),
    "lowq_flat_pexp_lnq": dict(lowq_flat=True, pexp=True, extra=("lnq",)),
}


def _round_floats(o, nd=6):
    """6 significant digits for the stored alternative fits (keeps the JSON small)."""
    if isinstance(o, float):
        return float(f"{o:.{nd}g}") if np.isfinite(o) else None
    if isinstance(o, dict):
        return {k: _round_floats(v, nd) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_round_floats(v, nd) for v in o]
    return o


def _extra_cols(extra, ql, qh, qc, qp, q_floor, Xc=None):
    """Columns of the extra time-walk terms, shape (M, P) each."""
    out = []
    for t in extra:
        if t == "lnq":
            out.append(np.broadcast_to(np.log(qc / Q_REF)[None, :], (len(qp), len(qc))))
        elif t == "inv2":
            s2 = ((q_floor - qp) ** 2)[:, None]
            out.append(s2 * (1.0 / (ql[None, :] - qp[:, None]) - 1.0 / (qh[None, :] - qp[:, None])) / (qh - ql)[None, :])
        elif t == "quadq":
            out.append(np.broadcast_to(((qc / 100.0) ** 2)[None, :], (len(qp), len(qc))))
        elif t == "xlnq":
            out.append(np.broadcast_to((Xc * np.log(qc / Q_REF))[None, :], (len(qp), len(qc))))
        else:
            raise ValueError(t)
    return out


def tw_eval(f, q, row=None, extra=()):
    """Time-walk part (without the offset a) of a fit_surface result at QDC q (1-D). Returns (M, len(q))."""
    q = np.asarray(q, float)[None, :]
    sl = slice(None) if row is None else slice(row, row + 1)
    qp = f["qp"][sl][:, None]
    with np.errstate(invalid="ignore", divide="ignore"):
        v = f["A"][sl][:, None] / (q - qp) ** f.get("p", 1.0) + f["gamma"][sl][:, None] * q
    for t in extra:
        if t == "xlnq":                       # slope coupling, no pure time-walk part
            continue
        c = f["extra"][t][sl][:, None]
        if t == "lnq":
            v = v + c * np.log(q / Q_REF)
        elif t == "inv2":
            v = v + c * ((f["q_floor"] - qp) / (q - qp)) ** 2
        elif t == "quadq":
            v = v + c * (q / 100.0) ** 2
    return np.where(q > qp, v, np.nan)          # NaN at or below the pole (meaningless)


def surface_predict(f, row, X, X2, ql, qh, curv=True, extra=()):
    """Model value at every cell for replica `row` of a fit_surface result."""
    x0 = f["x0"]; Xc = X - x0; X2c = X2 - 2.0 * x0 * X + x0 * x0
    qc = 0.5 * (ql + qh); qp = f["qp"][row:row + 1]
    g = _bin_avg_pow(ql, qh, qp, f.get("p", 1.0))[0]
    v = f["a"][row] + f["m"][row] * Xc + f["A"][row] * g + f["gamma"][row] * qc
    if curv:
        v = v + f["q2"][row] * X2c
    for t, col in zip(extra, _extra_cols(extra, ql, qh, qc, qp, f["q_floor"], Xc)):
        v = v + f["extra"][t][row] * col[0]
    return v


P_GRID = (0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.2, 1.5, 2.0, 3.0)


def _bin_avg_pow(ql, qh, qp, p):
    """Mean of (Q - qp)^(-p) over [ql, qh]; p = 1 is _bin_avg_inv. ql, qh: (P,), qp: (M,) -> (M, P)."""
    if abs(p - 1.0) < 1e-9:
        return _bin_avg_inv(ql, qh, qp)
    with np.errstate(invalid="ignore", divide="ignore"):
        return ((qh[None, :] - qp[:, None]) ** (1.0 - p) - (ql[None, :] - qp[:, None]) ** (1.0 - p)) / ((1.0 - p) * (qh - ql)[None, :])


def fit_surface(X, ql, qh, Y, w, eta_grid, X2=None, curv=True, x0=None, extra=(), p=1.0):
    """
    Fit mu = a + m (x - x0) [+ q2 (x - x0)^2] + A <1/(Q-Qp)>_bin + gamma Q_centre to every row of Y (M, P).
    X, X2 are the (effective) regressors E[x] and E[x^2] of every cell (X2 = X^2 when the position is exact).
    NaN entries of Y are ignored. Qp = min(ql) - exp(eta), eta profiled on eta_grid.
    """
    M, P = Y.shape
    x0 = float(X.mean()) if x0 is None else float(x0)       # c is the slope at x0 (centre of the fit range)
    Xc = X - x0
    X2 = X * X if X2 is None else X2
    X2c = X2 - 2.0 * x0 * X + x0 * x0                  # E[(x - x0)^2]
    K = (5 if curv else 4) + len(extra)
    qc = 0.5 * (ql + qh)
    q_floor = float(ql.min())
    Wm = np.where(np.isfinite(Y), w[None, :], 0.0)
    Yz = np.nan_to_num(Y)
    eye = np.eye(K)

    def solve(qp):
        g = _bin_avg_pow(ql, qh, qp, p)
        F = np.empty((M, P, K))
        F[..., 0] = 1.0
        F[..., 1] = Xc[None, :]
        F[..., 2] = g
        F[..., 3] = qc[None, :]
        if curv:
            F[..., 4] = X2c[None, :]
        for j, col in enumerate(_extra_cols(extra, ql, qh, qc, qp, q_floor, Xc), start=5 if curv else 4):
            F[..., j] = col
        WF = Wm[..., None] * F
        A = np.matmul(WF.transpose(0, 2, 1), F)
        b = np.matmul(WF.transpose(0, 2, 1), Yz[..., None])[..., 0]
        good = np.linalg.slogdet(A)[0] > 0
        beta = np.linalg.solve(np.where(good[:, None, None], A, eye), b[..., None])[..., 0]
        res = Yz - np.einsum("mpk,mk->mp", F, beta)
        chi2 = np.where(good, (Wm * res * res).sum(1), np.inf)
        return beta, chi2

    etas = np.asarray(eta_grid)
    chi_grid = np.empty((len(etas), M))
    for i, e in enumerate(etas):
        chi_grid[i] = solve(np.full(M, q_floor - np.exp(e)))[1]
    ib = np.argmin(chi_grid, axis=0)
    i0 = np.clip(ib, 1, len(etas) - 2)
    ar = np.arange(M)
    cm, c0, cp = chi_grid[i0 - 1, ar], chi_grid[i0, ar], chi_grid[i0 + 1, ar]
    with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
        den = cm - 2.0 * c0 + cp
        sh = np.where(np.isfinite(den) & (den > 0), 0.5 * (cm - cp) / den, 0.0)
    eta = etas[i0] + np.clip(sh, -1.0, 1.0) * (etas[1] - etas[0])
    at_bound = (ib == 0) | (ib == len(etas) - 1)
    eta = np.where(at_bound, etas[ib], eta)
    qp = q_floor - np.exp(eta)
    beta, chi2 = solve(qp)
    return {"a": beta[:, 0], "m": beta[:, 1], "A": beta[:, 2], "gamma": beta[:, 3],
            "q2": beta[:, 4] if curv else np.zeros(M), "qp": qp,
            "extra": {t: beta[:, (5 if curv else 4) + j] for j, t in enumerate(extra)}, "q_floor": q_floor, "p": p,
            "chi2": chi2, "ndf": (Wm > 0).sum(1) - K - 1, "x0": x0, "at_boundary": at_bound}


try:
    from scipy.special import ndtr as _ndtr
except Exception:                                       # pragma: no cover
    from math import erf
    _ndtr = np.vectorize(lambda z: 0.5 * (1.0 + erf(z / np.sqrt(2.0))))


def x_effective(xe, marg, sigma, grid_step=0.1):
    """
    Effective regressors of every measured-position bin when the position has Gaussian error sigma [cm].
    E[x_true | bin] and E[x_true^2 | bin] with prior = measured position density `marg` (counts per bin of
    edges xe) and P(bin | x_true) = Phi((hi - x_true)/sigma) - Phi((lo - x_true)/sigma).
    sigma -> 0 gives the bin-integrated density weighting without resolution. Returns (E1, E2) per bin.
    """
    xe = np.asarray(xe, float)
    nb = len(xe) - 1
    xt = np.arange(xe[0] - 6.0 * max(sigma, 0.0) - 0.5, xe[-1] + 6.0 * max(sigma, 0.0) + 0.5, grid_step) + 0.5 * grid_step
    ib = np.clip(np.searchsorted(xe, xt, side="right") - 1, 0, nb - 1)
    inside = (xt >= xe[0]) & (xt < xe[-1])
    rho = np.where(inside, np.asarray(marg, float)[ib] / np.diff(xe)[ib], 0.0)
    sg = max(sigma, 1e-3)
    E1, E2 = np.empty(nb), np.empty(nb)
    for i in range(nb):
        p = rho * (_ndtr((xe[i + 1] - xt) / sg) - _ndtr((xe[i] - xt) / sg))
        tot = p.sum()
        if tot <= 0:
            E1[i], E2[i] = 0.5 * (xe[i] + xe[i + 1]), (0.5 * (xe[i] + xe[i + 1])) ** 2
        else:
            E1[i], E2[i] = (p * xt).sum() / tot, (p * xt * xt).sum() / tot
    return E1, E2


def _shift_matrix(te, s):
    """(nt, nt) matrix moving counts of old dt bin j to new bins i for dt' = dt - s (uniform inside a bin)."""
    lo, hi = te[:-1] - s, te[1:] - s
    ov = np.clip(np.minimum(hi[:, None], te[None, 1:]) - np.maximum(lo[:, None], te[None, :-1]), 0, None)
    return ov / (te[1] - te[0])


def lowq_flat_points(H, te, E1, E2, x0, nom, thin, rng, cfg, sigma_ch):
    """
    Position-flattened peak of every QDC bin in `thin` (bins that lost their cells).
    The position terms of the nominal fit (replica by replica) are removed from every position bin of H (nx, nq, nt),
    the position bins are summed, and the peak of the sum is located. Returns (mu (R+1, n), win_counts (n,)).
    """
    R1 = len(nom["m"])
    Ht = H[:, thin, :]
    nx, nth, nt = Ht.shape
    C = np.empty((R1, nth, nt))
    lin, quad = E1 - x0, E2 - 2.0 * x0 * E1 + x0 * x0
    for r in range(R1):
        Hr = Ht if r == 0 else rng.poisson(Ht)
        sh = nom["m"][r] * lin + nom["q2"][r] * quad
        out = np.zeros((nth, nt))
        for ix in range(nx):
            out += Hr[ix] @ _shift_matrix(te, sh[ix])
        C[r] = out
    est = locate_peaks(C, te, cfg["k_nominal"], cfg, sigma_ch=sigma_ch)
    return est["mu"], est["win_counts"]


def tw_value(fit, q):
    return fit["A"] / (q - fit["qp"]) + fit["gamma"] * q


# ----------------------------------------------------------------------------------------
# One SiPM
# ----------------------------------------------------------------------------------------
def fit_channel(H3, xe, qe, te, fit_min, fit_max, side_sign, rng, cfg=DEFAULTS, save_points=False):
    H3 = np.asarray(H3, dtype=float)
    xc = 0.5 * (xe[1:] + xe[:-1])
    selx = (xc >= fit_min) & (xc <= fit_max)
    ql_all, qh_all = np.asarray(qe[:-1], float), np.asarray(qe[1:], float)
    selq = (ql_all >= cfg["q_min"]) & (qh_all <= (np.inf if cfg.get("q_max") is None else cfg["q_max"]) + 1e-9)
    H = H3[selx][:, selq]
    nx, nq, nt = H.shape
    if H.sum() < cfg["min_cells"] * cfg["min_cell_counts"]:
        return None
    Xg, IQg = np.meshgrid(xc[selx], np.arange(nq), indexing="ij")
    X, IQ = Xg.ravel(), IQg.ravel()
    QL, QH = ql_all[selq][IQ], qh_all[selq][IQ]
    C0 = H.reshape(nx * nq, nt)
    pre = C0.sum(1) >= cfg["min_cell_counts"]
    if pre.sum() < cfg["min_cells"]:
        return None
    C0, X, IQ, QL, QH = C0[pre], X[pre], IQ[pre], QL[pre], QH[pre]

    R = cfg["n_boot"]
    P = len(X)
    C = np.empty((R + 1, P, nt))
    C[0] = C0
    C[1:] = rng.poisson(C0, size=(R, P, nt))
    est = {"nominal": locate_peaks(C, te, cfg["k_nominal"], cfg)}
    for k in cfg["k_variations"]:
        est[f"window_k{k:g}"] = locate_peaks(C, te, k, cfg, sigma_ch=est["nominal"]["sigma_ch"])
    del C

    keep = est["nominal"]["win_counts"] >= cfg["min_cell_counts"]
    for e in est.values():
        keep &= np.isfinite(e["mu"][0])
    if keep.sum() < cfg["min_cells"]:
        return None
    Y = {n: e["mu"][:, keep] for n, e in est.items()}
    sig = {n: _robust_std(y[1:], axis=0) for n, y in Y.items()}
    ok = np.all([np.isfinite(s) & (s > 0) for s in sig.values()], axis=0)
    X, IQ, QL, QH = X[keep][ok], IQ[keep][ok], QL[keep][ok], QH[keep][ok]
    Y = {n: v[:, ok] for n, v in Y.items()}
    # effective position regressors (track extrapolation uncertainty)
    sx = cfg.get("sigma_x")
    curv = bool(cfg.get("curvature", True))
    ibin = np.clip(np.round((X - xc[0]) / (xe[1] - xe[0])).astype(int), 0, len(xc) - 1)
    if sx is None:
        Xe_, X2e_ = X, X * X
    else:
        marg = H3.sum(axis=(1, 2))
        E1, E2 = x_effective(xe, marg, sx)
        Xe_, X2e_ = E1[ibin], E2[ibin]
    x_alt = {}
    if sx is not None:
        marg = H3.sum(axis=(1, 2))
        for f in cfg.get("x_res_variations", ()):
            E1, E2 = x_effective(xe, marg, f * sx)
            x_alt[f"x_res{f:g}"] = (E1[ibin], E2[ibin])
    sig = {n: v[ok] for n, v in sig.items()}
    if len(X) < cfg["min_cells"] or len(np.unique(IQ)) < cfg["min_qbins"]:
        return None

    eta = cfg["eta_grid"]
    span_c = 0.5 * (fit_min + fit_max)
    wfun = (lambda s: 1.0 / s ** 2) if cfg["weighted"] else (lambda s: np.ones_like(s))
    alt_w = (lambda s: np.ones_like(s)) if cfg["weighted"] else (lambda s: 1.0 / s ** 2)

    fits = {"nominal": fit_surface(Xe_, QL, QH, Y["nominal"], wfun(sig["nominal"]), eta, X2e_, curv, x0=span_c),
            "fit_weighting": fit_surface(Xe_, QL, QH, Y["nominal"], alt_w(sig["nominal"]), eta, X2e_, curv, x0=span_c)}
    for k in cfg["k_variations"]:
        nm = f"window_k{k:g}"
        fits[nm] = fit_surface(Xe_, QL, QH, Y[nm], wfun(sig[nm]), eta, X2e_, curv, x0=span_c)
    for nm, (e1, e2) in x_alt.items():
        fits[nm] = fit_surface(e1, QL, QH, Y["nominal"], wfun(sig["nominal"]), eta, e2, curv, x0=span_c)
    inner = np.abs(X - span_c) <= 0.5 * cfg["range_inner_frac"] * (fit_max - fit_min)
    if inner.sum() >= cfg["min_cells"] // 2 and len(np.unique(IQ[inner])) >= cfg["min_qbins"]:
        fits["fit_range"] = fit_surface(Xe_[inner], QL[inner], QH[inner], Y["nominal"][:, inner],
                                        wfun(sig["nominal"][inner]), eta, X2e_[inner], curv, x0=span_c)
    hiq = QL >= cfg["q_min_syst"]
    if (~hiq).any() and hiq.sum() >= cfg["min_cells"] // 2 and len(np.unique(IQ[hiq])) >= cfg["min_qbins"]:
        fits["q_range"] = fit_surface(Xe_[hiq], QL[hiq], QH[hiq], Y["nominal"][:, hiq],
                                      wfun(sig["nominal"][hiq]), eta, X2e_[hiq], curv, x0=span_c)

    with np.errstate(divide="ignore", invalid="ignore"):
        c = {n: side_sign / f["m"] for n, f in fits.items()}
    nom = fits["nominal"]
    c_nom = float(c["nominal"][0])
    if not np.isfinite(c_nom) or c_nom <= 0 or c_nom > 50:
        return None
    cb = c["nominal"][1:]
    cb = cb[np.isfinite(cb)]
    delta_stat = float(np.std(cb, ddof=1))

    variations, source = {}, {}
    for n, cv in c.items():
        if n == "nominal":
            continue
        diff = cv[1:] - c["nominal"][1:]
        diff = diff[np.isfinite(diff)]
        shift = float(cv[0] - c_nom)
        sstat = float(np.std(diff, ddof=1)) if len(diff) > 2 else np.nan
        contrib = float(np.sqrt(max(0.0, shift ** 2 - sstat ** 2))) if np.isfinite(sstat) else abs(shift)
        variations[n] = {"c": float(cv[0]), "shift": shift, "shift_stat": sstat,
                         "significance": shift / sstat if sstat and sstat > 0 else None, "contribution": contrib}
        src = "peak_window" if n.startswith("window_k") else ("x_resolution" if n.startswith("x_res") else n)
        source[src] = max(source.get(src, 0.0), contrib)
    syst_est = float(np.sqrt(sum(v ** 2 for s, v in source.items() if SYST_GROUPS[s] == "estimator")))
    syst_mod = float(np.sqrt(sum(v ** 2 for s, v in source.items() if SYST_GROUPS[s] == "model")))
    syst = float(np.hypot(syst_est, syst_mod))

    # Time-walk curve at reference QDC values inside the fitted range
    q_lo, q_hi = float(QL.min()), float(QH.max())
    tw_curve = []
    for q in cfg["tw_q_points"]:
        if q_lo <= q <= q_hi:
            v = tw_value(nom, q)
            tw_curve.append({"qdc": q, "tw": float(v[0]), "tw_err": float(np.nanstd(v[1:], ddof=1))})
    span = tw_value(nom, q_lo + 0.5) - tw_value(nom, min(q_hi, 100.0))

    # Separability check: slope in each QDC bin
    qb = []
    for iq in np.unique(IQ):
        s = IQ == iq
        if s.sum() < cfg["min_xcells_per_q"]:
            continue
        f = wls_line(Xe_[s], Y["nominal"][:, s], 1.0 / sig["nominal"][s] ** 2)
        with np.errstate(divide="ignore", invalid="ignore"):
            cq = side_sign / f["b"]
        err = float(np.nanstd(cq[1:], ddof=1))
        if np.isfinite(cq[0]) and err > 0:
            qb.append({"qdc_lo": float(QL[s][0]), "qdc_hi": float(QH[s][0]), "n_cells": int(s.sum()),
                       "c": float(cq[0]), "c_err": err})
    qb_chi2 = qb_trend = None
    if len(qb) >= 3:
        cq = np.array([q["c"] for q in qb])
        eq = np.array([q["c_err"] for q in qb])
        wq = 1.0 / eq ** 2
        mean = np.sum(wq * cq) / np.sum(wq)
        qb_chi2 = float(np.sum(wq * (cq - mean) ** 2) / (len(cq) - 1))
        lq = np.log([0.5 * (q["qdc_lo"] + q["qdc_hi"]) for q in qb])
        f = wls_line(lq, cq[None, :], wq)
        qb_trend = float(f["b"][0] / f["b_err"][0]) if f["b_err"][0] > 0 else None

    mb, Ab = nom["m"][1:], nom["A"][1:]
    okb = np.isfinite(mb) & np.isfinite(Ab)
    corr = float(np.corrcoef(mb[okb], Ab[okb])[0, 1]) if okb.sum() > 5 else None

    chi2, ndf = float(nom["chi2"][0]), int(nom["ndf"][0])
    m0 = float(nom["m"][0])

    # Alternative surface models / QDC ranges on the same cell peaks, stored for later comparison
    alt = {}
    spec_all = cfg.get("alt_fits", "default")
    if spec_all == "default":
        spec_all = DEFAULT_ALT_FITS
    elif spec_all == "all":
        spec_all = dict(DEFAULT_ALT_FITS, **EXTRA_ALT_FITS)
    elif spec_all in (None, "none"):
        spec_all = {}
    qcell = 0.5 * (QL + QH)
    flat = None                                             # position-flattened points of the thin QDC bins (lowq_flat)
    if any(sp.get("lowq_flat") for sp in spec_all.values()):
        ql_s, qh_s = ql_all[selq], qh_all[selq]
        thin = np.where(np.bincount(IQ, minlength=len(ql_s)) < cfg["min_xcells_per_q"])[0]
        if len(thin):
            if sx is None:
                E1f, E2f = xc[selx], xc[selx] ** 2
            else:
                E1a, E2a = x_effective(xe, H3.sum(axis=(1, 2)), sx)
                E1f, E2f = E1a[selx], E2a[selx]
            muf, wcf = lowq_flat_points(H, te, E1f, E2f, span_c, nom, thin, rng, cfg, est["nominal"]["sigma_ch"])
            sgf = _robust_std(muf[1:], axis=0)
            okf = np.isfinite(muf[0]) & np.isfinite(sgf) & (sgf > 0) & (wcf >= cfg["min_cell_counts"])
            if okf.any():
                flat = dict(iq=thin[okf], ql=ql_s[thin[okf]], qh=qh_s[thin[okf]], Y=muf[:, okf], sig=sgf[okf])
    for nm, spec in dict(baseline={}, **spec_all).items():
        qmn = float(spec.get("q_min", cfg["q_min"])); qmx = float(spec.get("q_max") or np.inf)
        extra = tuple(spec.get("extra", ()))
        msk = (QL >= qmn - 1e-9) & (QH <= qmx + 1e-9)
        use_flat = bool(spec.get("lowq_flat")) and flat is not None
        if spec.get("lowq_flat") and not use_flat:
            continue
        if use_flat:                                        # replace the thin bins' cells by one flattened point each
            msk = msk & ~np.isin(IQ, flat["iq"])
        if msk.sum() < cfg["min_cells"] // 2 or len(np.unique(IQ[msk])) < cfg["min_qbins"] + len(extra):
            continue
        if use_flat:
            nf = len(flat["ql"])
            Xf = np.concatenate([Xe_[msk], np.full(nf, span_c)]); X2f = np.concatenate([X2e_[msk], np.full(nf, span_c ** 2)])
            qlf = np.concatenate([QL[msk], flat["ql"]]); qhf = np.concatenate([QH[msk], flat["qh"]])
            Yf = np.concatenate([Y["nominal"][:, msk], flat["Y"]], axis=1)
            sgf_all = np.concatenate([sig["nominal"][msk], flat["sig"]])
        else:
            Xf, X2f, qlf, qhf, Yf, sgf_all = Xe_[msk], X2e_[msk], QL[msk], QH[msk], Y["nominal"][:, msk], sig["nominal"][msk]
        p_use, p_scan = 1.0, None
        if spec.get("pexp"):                                # profile the exponent with the nominal replica only
            chis = [float(fit_surface(Xf, qlf, qhf, Yf[:1], wfun(sgf_all), eta, X2f, curv, x0=span_c, extra=extra, p=pp)["chi2"][0])
                    for pp in P_GRID]
            p_use = float(P_GRID[int(np.argmin(chis))]); p_scan = chis
        fa = fit_surface(Xf, qlf, qhf, Yf, wfun(sgf_all), eta, X2f, curv, x0=span_c, extra=extra, p=p_use)
        pred_f = surface_predict(fa, 0, Xf, X2f, qlf, qhf, curv, extra)
        with np.errstate(divide="ignore", invalid="ignore"):
            ca = side_sign / fa["m"]
        cbo = ca[1:][np.isfinite(ca[1:])]
        pred = surface_predict(fa, 0, Xe_, X2e_, QL, QH, curv, extra)
        rr = Y["nominal"][0] - pred

        def _rms(sel):
            sel = sel & np.isfinite(rr)
            return float(np.sqrt(np.mean(rr[sel] ** 2))) if sel.sum() >= 3 else None
        twv = tw_eval(fa, ALT_Q_GRID, None, extra)
        with np.errstate(invalid="ignore"), warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            tw_err = np.nanstd(twv[1:], axis=0, ddof=1)
        alt[nm] = {
            "q_min": qmn, "q_max": None if not np.isfinite(qmx) else qmx, "extra": list(extra),
            "n_cells": int(msk.sum()) + (len(flat["ql"]) if use_flat else 0),
            "qdc_range": [float(min(QL[msk].min(), flat["ql"].min() if use_flat else np.inf)),
                          float(max(QH[msk].max(), flat["qh"].max() if use_flat else 0.0))],
            "c_scint": float(ca[0]), "delta_c_stat": float(np.std(cbo, ddof=1)) if len(cbo) > 2 else None,
            "chi2_ndf": float(fa["chi2"][0] / max(int(fa["ndf"][0]), 1)), "ndf": int(fa["ndf"][0]),
            "a_at_x0": float(fa["a"][0]), "slope": float(fa["m"][0]), "q2": float(fa["q2"][0]),
            "alpha": float(fa["A"][0]), "qdc0": float(fa["qp"][0]), "gamma": float(fa["gamma"][0]),
            "q_floor": float(fa["q_floor"]), "extra_coef": {t: float(v[0]) for t, v in fa["extra"].items()},
            "pole_at_grid_boundary": bool(fa["at_boundary"][0]),
            "rms_in": _rms(msk), "rms_low": _rms(~msk & (QL < qmn - 1e-9)), "rms_high": _rms(~msk & (QH > qmx + 1e-9)),
            "rms_core": _rms((qcell >= 8) & (qcell <= 100)),
            "tw": [float(x) for x in twv[0]], "tw_err": [float(x) for x in tw_err],
        }
        alt[nm]["p"] = p_use
        if p_scan is not None:
            alt[nm]["p_scan_chi2"] = [float(x) for x in p_scan]
        if use_flat:
            rf = Yf[0, -len(flat["ql"]):] - pred_f[-len(flat["ql"]):]
            alt[nm]["n_flat"] = int(len(flat["ql"]))
            alt[nm]["rms_flat"] = float(np.sqrt(np.mean(rf ** 2)))
            alt[nm]["flat_points"] = [{"ql": float(a), "qh": float(b), "mpv": float(y), "err": float(e)}
                                      for a, b, y, e in zip(flat["ql"], flat["qh"], flat["Y"][0], flat["sig"])]
        alt[nm] = _round_floats(alt[nm])
        if cfg.get("alt_cell_resid"):          # per-cell residuals (diagnostic scans only; large)
            alt[nm]["resid"] = {"qc": qcell.tolist(), "x": Xe_.tolist(), "r": [float(x) for x in rr], "s": [float(x) for x in sig["nominal"]]}

    res = {
        "c_scint": c_nom,
        "delta_c_stat": delta_stat,
        "delta_c_syst": syst,
        "delta_c_tot": float(np.hypot(delta_stat, syst)),
        "delta_c_syst_estimator": syst_est,
        "delta_c_syst_model": syst_mod,
        "delta_c_fit": delta_stat,
        "c_boot_q16": float(np.percentile(cb, 16)),
        "c_boot_q84": float(np.percentile(cb, 84)),
        "syst_sources": source,
        "variations": variations,
        "slope": m0,
        "slope_err": float(np.nanstd(nom["m"][1:], ddof=1)),
        "x0": nom["x0"],
        "t0": float(nom["a"][0] - m0 * nom["x0"]),
        "a_at_x0": float(nom["a"][0]),
        "alpha": float(nom["A"][0]), "alpha_err": float(np.nanstd(nom["A"][1:], ddof=1)),
        "beta": 1.0,
        "qdc0": float(nom["qp"][0]), "qdc0_err": float(np.nanstd(nom["qp"][1:], ddof=1)),
        "gamma": float(nom["gamma"][0]), "gamma_err": float(np.nanstd(nom["gamma"][1:], ddof=1)),
        "q2": float(nom["q2"][0]), "q2_err": float(np.nanstd(nom["q2"][1:], ddof=1)),
        "curvature": curv, "sigma_x": sx,
        "pole_at_grid_boundary": bool(nom["at_boundary"][0]),
        "tw_curve": tw_curve,
        "tw_span": float(span[0]), "tw_span_err": float(np.nanstd(span[1:], ddof=1)),
        "corr_m_A": corr,
        "chi2": chi2, "ndf": ndf, "chi2_ndf": chi2 / max(ndf, 1),
        "c_qbins": qb, "c_qbins_chi2_ndf": qb_chi2, "c_qbins_trend_signif": qb_trend,
        "n_cells": int(len(X)), "n_qbins": int(len(np.unique(IQ))),
        "qdc_range": [q_lo, q_hi],
        "sigma_core": float(est["nominal"]["sigma_ch"]),
        "window_half_width": float(est["nominal"]["half_width"]),
        "n_entries": float(H.sum()),
        "fit_min": fit_min, "fit_max": fit_max, "weighted_fit": bool(cfg["weighted"]),
        "alt_fits": alt, "alt_q": list(ALT_Q_GRID),
    }

    if cfg["with_2d"]:
        H2 = H.sum(axis=1)                                  # (nx, nt) over selected QDC bins
        cfg2 = dict(BOOT_DEFAULTS, n_boot=cfg["n_boot_2d"])
        r2 = fit_histogram(H2, xe[np.r_[np.where(selx)[0], np.where(selx)[0][-1] + 1]], te,
                           fit_min, fit_max, side_sign, rng, cfg2)
        if r2 is not None:
            res.update(c_scint_noTW=r2["c_scint"], delta_c_stat_noTW=r2["delta_c_stat"],
                       delta_c_syst_noTW=r2["delta_c_syst"], chi2_ndf_noTW=r2["chi2_ndf"],
                       curvature_signif_noTW=r2["curvature_signif"])
    if save_points:
        res["points"] = {"x": X.tolist(), "qdc_lo": QL.tolist(), "qdc_hi": QH.tolist(),
                         "y": Y["nominal"][0].tolist(), "ey": sig["nominal"].tolist()}
    return res


# ----------------------------------------------------------------------------------------
# File level
# ----------------------------------------------------------------------------------------
_G = {}
SIGMA_X_JSON = os.path.join(_THIS_DIR, "..", "config", "tw_sigma_x.json")


def sigma_x_key(path):
    """'US/Plane2/Bar5_H/3L' -> 'US/Plane2' ; 'DS/Plane1/Bar8_H/1R' -> 'DS/Plane1/H'."""
    p = path.split("/")
    return f"{p[0]}/{p[1]}" + (f"/{p[2].split('_')[1]}" if p[0] == "DS" else "")


def load_sigma_x(root_path, json_path=SIGMA_X_JSON):
    """Per-plane track extrapolation sigma [cm]: config JSON, overridden by meta/sigx_* of the file if present."""
    table = {}
    if json_path and os.path.exists(json_path):
        table = {k: float(v) for k, v in json.load(open(json_path)).items() if not k.startswith("_")}
    import uproot
    try:
        with uproot.open(root_path) as f:
            s, n = f["meta/sigx_sum"].values(), f["meta/sigx_n"].values()
        for i in range(64):
            if n[i] < 500:
                continue
            if i < 20:
                key = f"Veto/Plane{i - 10}"
            elif i < 30:
                key = f"US/Plane{i - 20}"
            else:
                key = f"DS/Plane{(i - 30) // 2}/{'V' if i % 2 else 'H'}"
            table[key] = float(np.sqrt(s[i] / n[i]))
    except Exception:
        pass
    return table


def _init_worker(root_path, cfg, seed, run_nr, refs, save_points):
    import uproot
    _G.update(f=uproot.open(root_path), cfg=cfg, seed=seed, run=run_nr, refs=refs, save_points=save_points,
              sigx=load_sigma_x(root_path) if cfg.get("use_sigma_x", True) else {})


def _process(path):
    f, cfg = _G["f"], _G["cfg"]
    det_id, sipm = parse_channel_path(path)
    subsys, fmin, fmax, side_sign, is_vert = get_channel_config(det_id, sipm)
    cfg = dict(cfg, sigma_x=_G["sigx"].get(sigma_x_key(path)))
    out = {}
    for ref_i, ref in enumerate(_G["refs"]):
        try:
            H, xe, qe, te = f[f"{path}/dt-{ref}"].to_numpy()
        except Exception:
            continue
        rng = np.random.default_rng([_G["seed"], _G["run"], det_id, sipm, ref_i])
        try:
            r = fit_channel(H, xe, qe, te, fmin, fmax, side_sign, rng, cfg, _G["save_points"])
        except Exception as e:
            print(f"[WARN] {path}/dt-{ref}: {type(e).__name__}: {e}", file=sys.stderr)
            r = None
        if r is not None:
            r.update(channel=f"{det_id}_{sipm}", path=path, sipm=sipm, detID=det_id,
                     subsystem=subsys, is_vertical=is_vert)
            out[ref] = r
    return path, out


def list_channels(root_path):
    import uproot
    with uproot.open(root_path) as f:
        keys = f.keys(recursive=True, cycle=False)
    paths = sorted({k.rsplit("/", 1)[0] for k in keys if k.endswith("/dt-DS") or k.endswith("/dt-SF")})
    return paths


def _summary(results, refs):
    summ = {}
    for ref in refs:
        ch = results[ref]
        summ[ref] = {"n_channels": len(ch), "subsystems": {}}
        for sub in ("Veto", "US", "DS"):
            v = [r for r in ch.values() if r["subsystem"] == sub]
            if not v:
                continue
            med = lambda k: float(np.nanmedian([r.get(k, np.nan) if r.get(k) is not None else np.nan for r in v]))
            summ[ref]["subsystems"][sub] = {
                "n_channels": len(v), "median_c": med("c_scint"), "median_c_noTW": med("c_scint_noTW"),
                "median_delta_c_stat": med("delta_c_stat"), "median_delta_c_syst": med("delta_c_syst"),
                "median_chi2_ndf": med("chi2_ndf"), "median_tw_span": med("tw_span"),
                "median_c_qbins_chi2_ndf": med("c_qbins_chi2_ndf"),
            }
    return summ


def fit_file(root_path, n_jobs=8, cfg=DEFAULTS, seed=12345, refs=("DS", "SF"), channels=None,
             save_points=False, verbose=False):
    m = re.search(r"run(\d+)", os.path.basename(root_path))
    run_nr = int(m.group(1)) if m else 0
    paths = list_channels(root_path)
    if channels:
        want = set(channels)
        paths = [p for p in paths if p in want or "%d_%d" % parse_channel_path(p) in want]
    t0 = time.time()
    results = {ref: {} for ref in refs}
    init = (root_path, cfg, seed, run_nr, refs, save_points)

    def collect(it):
        for i, (path, out) in enumerate(it, 1):
            for ref, r in out.items():
                results[ref][path] = r
            if verbose and i % 50 == 0:
                print(f"   run {run_nr}: {i}/{len(paths)} SiPMs ({time.time() - t0:.0f} s)", flush=True)

    if n_jobs > 1:
        with multiprocessing.get_context("fork").Pool(n_jobs, initializer=_init_worker, initargs=init) as pool:
            collect(pool.imap_unordered(_process, paths, chunksize=2))
    else:
        _init_worker(*init)
        collect(map(_process, paths))
    for ref in refs:
        results[ref] = dict(sorted(results[ref].items()))
    results["summary"] = _summary(results, refs)
    results["method"] = {
        "script": "fit_tw_cscint.py", "seed": seed, "run": run_nr, "input": root_path,
        "model": "mu = a + m (x - x0) + q2 (x - x0)^2 + alpha/(Q - qdc0) + gamma Q ; c = side/m (slope at x0)",
        "config": {k: (list(v) if isinstance(v, tuple) else v) for k, v in cfg.items() if k != "eta_grid"},
        "elapsed_s": round(time.time() - t0, 1),
    }
    return results


# ----------------------------------------------------------------------------------------
# Toy-MC closure test
# ----------------------------------------------------------------------------------------
def _toy(rng, c_true, A, Qp, gamma, sigma, n_events, att_len=60.0, q2=0.0, sigma_x=0.0):
    xe = np.arange(-60.0, 0.0 + 1e-9, 2.0)
    qe = np.array([0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 14, 16, 18, 20, 23, 26, 30, 35, 40,
                   46, 53, 61, 70, 80, 92, 106, 122, 140, 160, 180, 200], float)
    te = np.arange(-12.0, 16.0 + 1e-9, 0.2)
    x = rng.uniform(-56.0, -4.0, n_events)
    dist = x + 60.0                                                 # distance from the SiPM end
    q = rng.lognormal(np.log(12.0), 0.8, n_events) * np.exp(-dist / att_len)   # Landau-like, attenuated
    t = 4.0 + x / c_true + q2 * (x + 30.0) ** 2 + A / (q - Qp) + gamma * q + rng.normal(0, sigma, n_events)
    xm = x + rng.normal(0, sigma_x, n_events) if sigma_x > 0 else x     # measured (extrapolated) position
    H, _ = np.histogramdd(np.c_[xm, q, t], bins=(xe, qe, te))
    return H, xe, qe, te


def selftest(n_toys=20, n_boot=50, seed=1, q2=2e-4, sigma_x=1.0, use_sigma=True, curvature=True):
    cfg = dict(DEFAULTS, n_boot=n_boot, n_boot_2d=n_boot, sigma_x=sigma_x if use_sigma and sigma_x > 0 else None,
               curvature=curvature)
    truth = dict(c_true=13.8, A=-2.0, Qp=-0.5, gamma=0.004, sigma=0.4, q2=q2, sigma_x=sigma_x)
    rng = np.random.default_rng(seed)
    print(f"Toy-MC closure: {n_toys} toys, {n_boot} replicas, truth {truth}, 1.5M events/toy\n")
    rows = []
    for t in range(n_toys):
        H, xe, qe, te = _toy(rng, n_events=1_500_000, **truth)
        r = fit_channel(H, xe, qe, te, -55.0, -5.0, 1.0, np.random.default_rng([seed, t]), cfg)
        if r is None:
            continue
        rows.append((r["c_scint"], r["delta_c_stat"], r.get("c_scint_noTW", np.nan), r["alpha"], r["qdc0"],
                     r["gamma"], r["chi2_ndf"], r["c_qbins_chi2_ndf"] or np.nan, r["tw_span"], r["tw_span_err"]))
    a = np.array(rows)
    c, dc, c2 = a[:, 0], a[:, 1], a[:, 2]
    q_hi = 100.0
    q_lo = 2.5
    span_true = (truth["A"] / (q_lo - truth["Qp"]) + truth["gamma"] * q_lo) - (truth["A"] / (q_hi - truth["Qp"]) + truth["gamma"] * q_hi)
    print(f"  joint fit  c: mean - true = {c.mean() - truth['c_true']:+.4f} cm/ns "
          f"({(c.mean() - truth['c_true']) / (c.std(ddof=1) / np.sqrt(len(c))):+.2f} sigma_mean); "
          f"toy RMS / <delta_stat> = {c.std(ddof=1) / dc.mean():.2f};  <delta_stat> = {dc.mean():.4f}")
    print(f"  2D fit (no TW) c: mean - true = {np.nanmean(c2) - truth['c_true']:+.4f} cm/ns  <- time-walk bias of the 2D method")
    print(f"  alpha {a[:, 3].mean():+.3f} (true {truth['A']}), qdc0 {a[:, 4].mean():+.3f} (true {truth['Qp']}), "
          f"gamma {a[:, 5].mean():+.5f} (true {truth['gamma']})")
    print(f"  TW span Q=1.5..100: {a[:, 8].mean():+.3f} +- {a[:, 9].mean():.3f} ns (true {span_true:+.3f})")
    print(f"  <chi2/ndf> = {a[:, 6].mean():.2f};  <c_qbins chi2/ndf> = {np.nanmean(a[:, 7]):.2f}")


# ----------------------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-i", "--input", help="merged run ROOT file (TW/runs/run<RUN>.root)")
    ap.add_argument("--input-dir", default="/eos/user/i/idioniso/Timing/TW/runs")
    ap.add_argument("-r", "--runs", nargs="+", type=int)
    ap.add_argument("-o", "--output", default="/eos/user/i/idioniso/Timing/TW/fits",
                    help="output JSON file (single input) or directory")
    ap.add_argument("-j", "--jobs", type=int, default=8)
    ap.add_argument("-B", "--n-boot", type=int, default=DEFAULTS["n_boot"])
    ap.add_argument("--seed", type=int, default=12345)
    ap.add_argument("--q-min", type=float, default=DEFAULTS["q_min"], help="lowest QDC bin edge used")
    ap.add_argument("--q-min-syst", type=float, default=DEFAULTS["q_min_syst"])
    ap.add_argument("--q-max", type=float, default=None, help="highest QDC bin edge used (default: no cut)")
    ap.add_argument("--no-alt-fits", action="store_true", help="do not store the alternative models / QDC ranges")
    ap.add_argument("--alt-fits", choices=["default", "all"], default="default", help="'all' adds the free-exponent variants")
    ap.add_argument("--min-cell-counts", type=int, default=DEFAULTS["min_cell_counts"])
    ap.add_argument("--unweighted", action="store_true", help="nominal surface fit with equal cell weights")
    ap.add_argument("--no-2d", action="store_true", help="skip the QDC-integrated comparison fit")
    ap.add_argument("--no-curvature", action="store_true", help="drop the q2 (x-x0)^2 term")
    ap.add_argument("--no-xres", action="store_true", help="ignore the track extrapolation uncertainty")
    ap.add_argument("--toy-q2", type=float, default=2e-4)
    ap.add_argument("--toy-sigma-x", type=float, default=1.0)
    ap.add_argument("--refs", nargs="+", default=["DS", "SF"], choices=["DS", "SF"])
    ap.add_argument("--channels", nargs="+", help="only these SiPMs (path or detID_sipm)")
    ap.add_argument("--save-points", action="store_true")
    ap.add_argument("-f", "--force", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--toys", type=int, default=20)
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()

    cfg = dict(DEFAULTS, n_boot=a.n_boot, q_min=a.q_min, q_min_syst=a.q_min_syst,
               min_cell_counts=a.min_cell_counts, weighted=not a.unweighted, with_2d=not a.no_2d,
               curvature=not a.no_curvature, use_sigma_x=not a.no_xres, q_max=a.q_max,
               alt_fits="none" if a.no_alt_fits else a.alt_fits)
    if a.selftest:
        selftest(n_toys=a.toys, n_boot=min(a.n_boot, 50), seed=a.seed, q2=a.toy_q2, sigma_x=a.toy_sigma_x,
                 use_sigma=not a.no_xres, curvature=not a.no_curvature)
        return

    if a.input:
        inputs = [a.input]
    elif a.runs:
        inputs = [os.path.join(a.input_dir, f"run{r}.root") for r in a.runs]
    else:
        inputs = sorted(os.path.join(a.input_dir, x) for x in os.listdir(a.input_dir) if re.fullmatch(r"run\d+\.root", x))
    single = a.output.endswith(".json") and len(inputs) == 1
    if not single:
        os.makedirs(a.output, exist_ok=True)
    for path in inputs:
        if not os.path.exists(path):
            print(f"[ERROR] missing {path}", file=sys.stderr)
            continue
        run = re.search(r"run(\d+)", os.path.basename(path)).group(1)
        out = a.output if single else os.path.join(a.output, f"run{run}_tw_cscint.json")
        if os.path.exists(out) and not a.force:
            print(f"[SKIP] {out} exists (use -f)")
            continue
        print(f"[RUN {run}] {path} -> {out} (B={cfg['n_boot']}, jobs={a.jobs})", flush=True)
        res = fit_file(path, a.jobs, cfg, a.seed, tuple(a.refs), a.channels, a.save_points, a.verbose)
        tmp = out + ".tmp"
        with open(tmp, "w") as jf:
            json.dump(res, jf, indent=1)
        os.replace(tmp, out)
        for ref in a.refs:
            for sub, v in res["summary"][ref]["subsystems"].items():
                print(f"   {ref}/{sub:4s}: {v['n_channels']:4d} SiPMs | c {v['median_c']:.2f} (2D {v['median_c_noTW']:.2f}) | "
                      f"stat {v['median_delta_c_stat']:.3f} syst {v['median_delta_c_syst']:.3f} | chi2/ndf {v['median_chi2_ndf']:.2f} | "
                      f"TW span {v['median_tw_span']:+.2f} ns | c(Q) chi2/ndf {v['median_c_qbins_chi2_ndf']:.2f}")
        print(f"   done in {res['method']['elapsed_s']} s", flush=True)


if __name__ == "__main__":
    main()
