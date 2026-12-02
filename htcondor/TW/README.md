# TW: joint time-walk + c_scint extraction

One pass over the raw data fills, for every SiPM, a 3D histogram of **position along the bar
× QDC × raw Δt** (no propagation and no time-walk correction). Both references are kept
separately: `dt-DS` uses t₀ from the DS track, `dt-SF` uses t₀ from SciFi. A fit then extracts
$c_\mathrm{scint}$ and the time-walk curve **together** for each SiPM, so the two are not
iterated against each other.

| stage | script | output (`/eos/user/i/idioniso/Timing/TW/…`) |
|---|---|---|
| fill (1 job / partition) | `scripts/tw_cscint_fill.py` | `parts/<cat>/run<RUN>/part_<P>.root` |
| merge (1 job / run) | `hadd` | `runs/run<RUN>.root` |
| fit (1 job / run, 8 cores) | `scripts/fit_tw_cscint.py` | `fits/run<RUN>_tw_cscint.json` |

## Workflow (from lxplus)

```bash
cd /afs/cern.ch/work/i/idioniso/snd-veto-us/htcondor/TW

# pilot first: run 5120 (catII, 116 partitions) + run 9622 (catIII 2024, 40 partitions)
./submit_fill.sh args_partitions_pilot.txt
./submit_merge.sh args_runs_pilot.txt     # after the fill jobs finish
./submit_fit.sh args_runs_pilot.txt       # after the merges finish (only merged runs are submitted)

./submit_fill.sh --dry-run            # all 73 runs: catII all partitions + catIII 40/run (4989 jobs)
./submit_fill.sh                      # or: catII | catIII | catIII_max15 | 2023..2026 | <args file>
./status_tw.sh                        # progress per run
./submit_fill.sh -m                   # resubmit missing partitions

./submit_merge.sh                     # hadd per run; add --delete-parts to free EOS space
./submit_fit.sh                       # only runs whose merged file exists; -B 200, --extra "--unweighted"

# refit existing merged runs with the current fit (fits are overwritten; old ones are in fits_v1_nocurv/)
./submit_fit.sh args_runs_refit.txt -f
```

A fit job takes about 2–5 h on 8 cores (≈ 2400 histograms, B = 100). If the workday flavour (8 h) is too tight
on a loaded node, add `--flavour tomorrow`.

`--delete-parts` removes a run's partition files only if all expected partitions were present
and the merged event counter equals the sum over partitions.

## Histogram layout

```
<system>/Plane<p>/Bar<b>_<H|V>/<sipm><side>/dt-DS, dt-SF     (TH3F: x = position, y = QDC, z = raw dt)
meta/counters                                                 (events, selections, hits filled)
meta/sigx_sum, meta/sigx_n                                    (sum of extrapolation sigma² and hit count per plane; since the σ_x update)
```
Side: `L`/`R` for horizontal bars (US and Veto: SiPM < 8 → L; DS: SiPM 0 → L, 1 → R), `T` for
vertical bars (read out on top). Examples: `24007_6` → `US/Plane4/Bar7_H/6L`,
`11004_8` → `Veto/Plane1/Bar4_H/8R`, `30061_0` → `DS/Plane0/Bar61_V/0T`.

| axis | binning |
|---|---|
| position | 2 cm; Veto H [−54, −6], Veto V [10, 60], US [−60, 0], DS H [−64, 0], DS V [8, 68] |
| QDC | 33 bins on [0, 200]: 1-unit bins up to 12, then widening |
| raw Δt | 0.2 ns; DS ref [−12, 16] ns, SF ref [−26, 4] ns (from the measured 0.5–99.5 % ranges, all years) |

The selection is that of `scripts/mufilter_cscint.py`, with one change: t₀^DS is computed only
from a *qualified* DS track. The old code fell back to any DS track.

## Fit model (`scripts/fit_tw_cscint.py`)

Peak of raw Δt in each (position, QDC) cell:

$$\mu(x,Q) = a + m\,(x-x_0) + q_2\,(x-x_0)^2 + \frac{\alpha}{Q-Q_0} + \gamma Q,\qquad c_\mathrm{scint} = \pm 1/m$$

c is the slope at x₀, the centre of the fit range. The curvature term (`--no-curvature` removes it) takes out a
QDC-independent bend of Δt(x), which dominates χ² for the Veto. Version 1 of the fit (no q₂) is kept in `fits_v1_nocurv/`.

This is the time-walk form of `fit_timewalk.py` with β fixed to 1: α/(βQ−Q₀) depends only on
α/β and Q₀/β. The JSON stores `alpha`, `beta = 1`, `qdc0`, `gamma`, `t0`, so
`cscint_tw.get_tw_shift()` can use the result directly.

- **Cell peaks:** bin-integrated Gaussian ML fit (as in `fit_cscint_boot.py`), with one fixed
  window width per SiPM. Cells with QDC < 2 are excluded by default (`--q-min`); in the lowest
  bins time-walk changes by ~0.5 ns *within* a bin.
- **Surface fit:** Q₀ is profiled on a grid; for fixed Q₀ the model is linear and solved exactly
  (no starting values). The 1/(Q−Q₀) term is averaged over each QDC bin. Cells are weighted by
  their bootstrap variance (`--unweighted` for equal weights).
- **Track extrapolation uncertainty σ_x:** position is the DS (or SciFi, for the Veto) track extrapolated to the bar plane.
  σ_x is the propagated fitted-track covariance (multiple scattering not included): US0 0.96 cm, US1 0.82, US2 0.68, US3 0.54,
  US4 0.40; DS 0.17–0.35; Veto 0.04. The fit replaces the bin centre by E[x_true | x_meas] and E[x_true² | x_meas]
  (Gaussian σ_x, prior = measured density), which removes the slope bias at the edges of the illuminated range. In toys
  with 1 cm smearing this reduces the bias of c from +0.055 to +0.010 cm/ns. σ_x comes from `meta/sigx_*` of the file
  (new fills) or else from `config/tw_sigma_x.json`; `--no-xres` switches it off. The systematic `x_resolution`
  varies σ_x → 0 and 2σ_x.
- **Statistical errors:** Poisson bootstrap of the 3D histogram (default 100 replicas), full chain.
- **Systematics on c:** `peak_window` (k = 1.0, 2.0), `fit_weighting`, `fit_range` (central 60 %),
  `q_range` (QDC ≥ 4 only), `x_resolution` (σ_x → 0, 2σ_x). Each is evaluated on the same replicas, Barlow-corrected, and the
  sources are added in quadrature.

- **QDC range:** `--q-min` (default 2) and `--q-max` (default none) select the cells used. Scans on run 5408 (30 Veto and 30 US SiPMs) show that the
  Veto model fails below QDC ~6 and that the US c rises by about 0.07 / 0.13 / 0.19 cm/ns when q_min goes 2 → 6 / 8 / 10 (the slope depends on QDC).
- **Alternative fits (`alt_fits`):** every SiPM also stores 16 alternative fits (17 with `baseline`) on the same cell peaks (`--no-alt-fits` switches them off, ~12 KB per SiPM and reference):
  extra time-walk terms `lnq` (b ln(Q/20)), `inv2` (second term A2 ((Q_floor-Q0)/(Q-Q0))^2), `quadq` (d (Q/100)^2), `xlnq` (slope depends on QDC, c is c(Q=20)),
  combinations, `lowq_flat` / `lowq_flat_lnq` (see below), and QDC ranges `qmin4/6/8`, `qmax60/100`, `qmin6_qmax100`, plus a `baseline`. Per variant: c, χ²/ndf, all parameters, the time-walk curve on `alt_q`
  (without a(x0)), and the rms residual of the cells inside the fit range (`rms_in`), below it (`rms_low`), above it (`rms_high`) and in QDC 8–100 (`rms_core`).
  Extrapolated curves of poorly constrained variants can be unstable; check `tw` before using one.
- **Free exponent (`--alt-fits all`):** `pexp`, `lowq_flat_pexp`, `lowq_flat_pexp_lnq` fit A/(Q-Q0)^p with p profiled on 0.4–3. On run 5408 (30 SiPMs per group) they were no better than `lnq` and p sits at the grid edge for 30–97 % of SiPMs, so they are not stored by default.
- **`lowq_flat`:** QDC bins in which fewer than 5 cells pass the 30-count threshold (typically the lowest QDC bins, sometimes the top ones) are replaced by one point each:
  the position terms of the nominal fit are removed from every position bin (replica by replica, so the slope uncertainty is propagated), the position bins are summed and
  the peak is located. The point constrains a + TW(Q) only, not the slope. Stored with `n_flat`, `rms_flat` and `flat_points`. Because the flattening uses the nominal slope, a QDC-dependent
  slope (a few %, see `xlnq`) leaves a small error in these points.

Diagnostics in the JSON, per SiPM and reference:

| field | meaning |
|---|---|
| `c_scint_noTW` | c from the QDC-integrated projection (the 2D method). `c_scint − c_scint_noTW` is the time-walk bias of the 2D method |
| `c_qbins`, `c_qbins_chi2_ndf`, `c_qbins_trend_signif` | slope fitted separately in each QDC bin (time-walk free). χ²/ndf ≈ 1 and no trend: position and QDC effects separate |
| `chi2_ndf` | goodness of the joint model with bootstrap cell errors |
| `tw_curve`, `tw_span` | time-walk at reference QDC values; span between low QDC and QDC 100, with errors |
| `corr_m_A` | bootstrap correlation of slope and time-walk amplitude (identifiability) |
| `pole_at_grid_boundary` | Q₀ hit the edge of the scan (time-walk unconstrained or nearly linear) |

Toy-MC closure (`./scripts/fit_tw_cscint.py --selftest`), with QDC attenuated along the bar:
- **Joint fit:** c within +0.01 cm/ns of the truth (about 1.5 ps at the bar edge); error
  coverage 0.96; α, Q₀, γ recovered.
- **2D method:** c biased by +0.93 cm/ns.

## Resources (measured locally, run 5120)

| | 20 k events | 100 k events | full partition (~1 M events, extrapolated) |
|---|---|---|---|
| wall time (shared machine) | 2.3 min | 6.9 min | ~1 h |
| memory (RSS) | 2.0 GB | 2.5 GB | < 4 GB requested |
| output size | 4.2 MB | 5.8 MB | ~25 MB |

All 4989 partitions: ~125 GB in `parts/` until merged (`--delete-parts` frees it). Merged run files
approach the dense size (~2400 histograms × ~140 k bins) and are estimated at a few hundred MB each.
Check the pilot's sizes before submitting everything.
