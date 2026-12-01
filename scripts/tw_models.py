#!/usr/bin/env python3
"""
Alternative surface models for the joint time-walk + c_scint fit (used by notebooks/TW.ipynb).

mu(x, Q) = a + m (x - x0) + A <1/(Q - Qp)>_bin + gamma Q  +  [extra terms]

Extra terms (all linear in their coefficients, Qp profiled on a grid as in fit_tw_cscint.py):
  xlogq : k  * (x - x0) * ln(Q/Q_REF)     slope depends on QDC  ->  c(Q) = side / (m + k ln(Q/Q_REF))
  xinv  : kw * (x - x0) * <1/(Q - Qp)>    slope couples to the time-walk shape
  x2    : q2 * (x - x0)^2                 curvature of dt(x) independent of QDC
  x2logq: q2l* (x - x0)^2 * ln(Q/Q_REF)   curvature depends on QDC
"""
import os
import sys

import numpy as np

_THIS = os.path.dirname(os.path.abspath(__file__))
if _THIS not in sys.path:
    sys.path.insert(0, _THIS)
from fit_tw_cscint import DEFAULTS, _bin_avg_inv, _robust_std, locate_peaks, x_effective, load_sigma_x, sigma_x_key  # noqa: E402

Q_REF = 20.0

MODELS = {
    "M0 no curvature":     (),
    "M1 +x2 (production)": ("x2",),
    "M2 +x2 +x lnQ":       ("x2", "xlogq"),
    "M3 +x2 +x lnQ +x2 lnQ": ("x2", "xlogq", "x2logq"),
    "M4 +x2 +x TW shape":  ("x2", "xinv"),          # degenerate with the time-walk term, shown for reference
}


def cell_peaks(H3, xe, qe, te, fit_min, fit_max, n_boot=30, rng=None, cfg=None, q_min=None):
    """Peak position of every (x, Q) cell with bootstrap errors. Returns dict or None."""
    cfg = dict(DEFAULTS if cfg is None else cfg)
    cfg["n_boot"] = n_boot
    if q_min is not None:
        cfg["q_min"] = q_min
    rng = np.random.default_rng(1) if rng is None else rng
    H3 = np.asarray(H3, float)
    xc = 0.5 * (xe[1:] + xe[:-1])
    selx = (xc >= fit_min) & (xc <= fit_max)
    ql_all, qh_all = np.asarray(qe[:-1], float), np.asarray(qe[1:], float)
    selq = ql_all >= cfg["q_min"]
    H = H3[selx][:, selq]
    nx, nq, nt = H.shape
    Xg, IQg = np.meshgrid(xc[selx], np.arange(nq), indexing="ij")
    X, IQ = Xg.ravel(), IQg.ravel()
    QL, QH = ql_all[selq][IQ], qh_all[selq][IQ]
    C0 = H.reshape(nx * nq, nt)
    pre = C0.sum(1) >= cfg["min_cell_counts"]
    if pre.sum() < cfg["min_cells"]:
        return None
    C0, X, IQ, QL, QH = C0[pre], X[pre], IQ[pre], QL[pre], QH[pre]
    P = len(X)
    C = np.empty((n_boot + 1, P, nt))
    C[0] = C0
    C[1:] = rng.poisson(C0, size=(n_boot, P, nt))
    est = locate_peaks(C, te, cfg["k_nominal"], cfg)
    keep = (est["win_counts"] >= cfg["min_cell_counts"]) & np.isfinite(est["mu"][0])
    Y = est["mu"][:, keep]
    sig = _robust_std(Y[1:], axis=0)
    ok = np.isfinite(sig) & (sig > 0)
    return dict(X=X[keep][ok], IQ=IQ[keep][ok], QL=QL[keep][ok], QH=QH[keep][ok],
                Y=Y[:, ok], sig=sig[ok], counts=C0[keep][ok].sum(1), xe=np.asarray(xe, float),
                marg=H3.sum(axis=(1, 2)), fit_min=fit_min, fit_max=fit_max)


def effective_x(cp, sigma):
    """Effective regressors (E[x], E[x^2]) of the cells of `cell_peaks` for position error sigma (None: exact)."""
    if sigma is None:
        return cp["X"], cp["X"] ** 2
    E1, E2 = x_effective(cp["xe"], cp["marg"], sigma)
    xc = 0.5 * (cp["xe"][1:] + cp["xe"][:-1])
    ib = np.clip(np.round((cp["X"] - xc[0]) / (cp["xe"][1] - cp["xe"][0])).astype(int), 0, len(xc) - 1)
    return E1[ib], E2[ib]


def fit_surface_models(X, ql, qh, Y, w, terms=(), eta_grid=None, side_sign=1.0, X2=None, x0=None):
    """
    Fit every row of Y (M, P) with base + extra terms, Qp profiled on eta_grid.
    Returns dict with params (name -> (M,)), qp, chi2, ndf, c_ref (c at Q_REF), slope function.
    """
    eta_grid = DEFAULTS["eta_grid"] if eta_grid is None else eta_grid
    M, P = Y.shape
    x0 = float(X.mean()) if x0 is None else float(x0)       # slope c is defined at x0 (centre of the fit range)
    Xc = X - x0
    X2 = X * X if X2 is None else X2
    X2c = X2 - 2.0 * x0 * X + x0 * x0
    qc = 0.5 * (ql + qh)
    lq = np.log(qc / Q_REF)
    q_floor = float(ql.min())
    Wm = np.where(np.isfinite(Y), w[None, :], 0.0)
    Yz = np.nan_to_num(Y)
    names = ["a", "m", "A", "gamma"] + [{"xlogq": "k", "xinv": "kw", "x2": "q2", "x2logq": "q2l"}[t] for t in terms]
    K = len(names)
    eye = np.eye(K)

    def design(qp):
        g = _bin_avg_inv(ql, qh, qp)
        F = np.empty((M, P, K))
        F[..., 0], F[..., 1], F[..., 2], F[..., 3] = 1.0, Xc[None, :], g, qc[None, :]
        for j, t in enumerate(terms, start=4):
            F[..., j] = {"xlogq": (Xc * lq)[None, :], "xinv": Xc[None, :] * g,
                         "x2": X2c[None, :], "x2logq": (X2c * lq)[None, :]}[t]
        return F

    def solve(qp):
        F = design(qp)
        WF = Wm[..., None] * F
        A = np.matmul(WF.transpose(0, 2, 1), F)
        b = np.matmul(WF.transpose(0, 2, 1), Yz[..., None])[..., 0]
        good = np.linalg.slogdet(A)[0] > 0
        beta = np.linalg.solve(np.where(good[:, None, None], A, eye), b[..., None])[..., 0]
        res = Yz - np.einsum("mpk,mk->mp", F, beta)
        return beta, np.where(good, (Wm * res * res).sum(1), np.inf), res

    etas = np.asarray(eta_grid)
    chi_grid = np.empty((len(etas), M))
    for i, e in enumerate(etas):
        chi_grid[i] = solve(np.full(M, q_floor - np.exp(e)))[1]
    ib = np.argmin(chi_grid, axis=0)
    i0 = np.clip(ib, 1, len(etas) - 2)
    ar = np.arange(M)
    cm, c0, cp = chi_grid[i0 - 1, ar], chi_grid[i0, ar], chi_grid[i0 + 1, ar]
    with np.errstate(all="ignore"):
        den = cm - 2 * c0 + cp
        sh = np.where(np.isfinite(den) & (den > 0), 0.5 * (cm - cp) / den, 0.0)
    eta = np.where((ib == 0) | (ib == len(etas) - 1), etas[ib],
                   etas[i0] + np.clip(sh, -1, 1) * (etas[1] - etas[0]))
    qp = q_floor - np.exp(eta)
    beta, chi2, res = solve(qp)
    out = {n: beta[:, i] for i, n in enumerate(names)}
    k = out.get("k", 0.0)
    with np.errstate(all="ignore"):
        out["c_ref"] = side_sign / out["m"]                       # c at Q_REF (xlogq vanishes there)
    out.update(qp=qp, chi2=chi2, ndf=(Wm > 0).sum(1) - K - 1, x0=x0, res=res, terms=terms, side=side_sign)
    out["slope_at"] = lambda q: out["m"] + (k if "xlogq" in terms else 0.0) * np.log(q / Q_REF)
    return out


def c_of_q(fit, q, row=0):
    """c_scint(Q) implied by a fit (row 0 = nominal): side / (m + k ln(Q/Q_REF)); xinv ignored (qp dependent)."""
    m = fit["m"][row]
    k = fit["k"][row] if "k" in fit else 0.0
    return fit["side"] / (m + k * np.log(np.asarray(q, float) / Q_REF))


def fit_free_q(X, IQ, Y, w, side_sign=1.0, slope_per_q=False, curv=False, X2=None, x0=None):
    """
    Non-parametric in QDC: free offset a_q per QDC bin, common slope m (or free slope m_q if slope_per_q).
    Tests the time-walk *shape* (offset per bin) separately from position-QDC coupling (slope per bin).
    Optional common curvature (x - x0)^2. Vectorised over rows of Y (M, P).
    """
    M, P = Y.shape
    uq = np.unique(IQ)
    nq = len(uq)
    x0 = float(X.mean()) if x0 is None else float(x0)
    Xc = X - x0
    X2 = X * X if X2 is None else X2
    X2c = X2 - 2.0 * x0 * X + x0 * x0
    cols = [(IQ == q).astype(float) for q in uq]
    if slope_per_q:
        cols += [Xc * (IQ == q) for q in uq]
    else:
        cols += [Xc]
    if curv:
        cols += [X2c]
    F = np.stack(cols, axis=1)                       # (P, K)
    K = F.shape[1]
    Wm = np.where(np.isfinite(Y), w[None, :], 0.0)
    Yz = np.nan_to_num(Y)
    WF = Wm[..., None] * F[None]
    A = np.matmul(WF.transpose(0, 2, 1), F[None])
    b = np.matmul(WF.transpose(0, 2, 1), Yz[..., None])[..., 0]
    beta = np.linalg.solve(A + 1e-12 * np.eye(K), b[..., None])[..., 0]
    res = Yz - np.einsum("pk,mk->mp", F, beta)
    chi2 = (Wm * res * res).sum(1)
    out = dict(chi2=chi2, ndf=(Wm > 0).sum(1) - K, res=res, uq=uq, x0=x0)
    out["offsets"] = beta[:, :nq]
    if slope_per_q:
        out["m_q"] = beta[:, nq:2 * nq]
        with np.errstate(all="ignore"):
            out["c_q"] = side_sign / out["m_q"]
    else:
        out["m"] = beta[:, nq]
        with np.errstate(all="ignore"):
            out["c_ref"] = side_sign / out["m"]
    return out
