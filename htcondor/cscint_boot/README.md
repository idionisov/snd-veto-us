# Bootstrap c_scint fits (`scripts/fit_cscint_boot.py`)

Per-run extraction of the effective scintillator speed $c_\mathrm{scint}$ for every SiPM. It gives
**bootstrap statistical errors** and **variation-based systematic errors**. Input: the merged
`dt-DS` / `dt-SF` histograms in `/eos/user/i/idioniso/Timing/cscint/runs/run<RUN>.root`.
Output: `/eos/user/i/idioniso/Timing/cscint/fits_boot/run<RUN>_cscint.json`. This is the same layout as
`fits/` (`DS`, `SF`, `summary`), with extra per-channel fields.

## Method

1. **Slice peak:** each 1 cm position slice gets a binned Poisson maximum-likelihood fit of a
   Gaussian *integrated over each dt bin*. It is unbiased even for DS peaks narrower than the
   0.25 ns bin. The window is $\pm h$ with $h=\max(1.5\,\sigma_\mathrm{ch},\,3.5\ \mathrm{bins})$. Here
   $\sigma_\mathrm{ch}$ is the channel's median core width, so the window is the same for all
   slices of a channel and cannot bias the slope.
2. **Line fit:** $dt = a + m x$ over the fixed fit range, $c = \pm 1/m$. Every slice gets **equal
   weight** (nominal). $dt(x)$ is measurably curved, so a variance-weighted slope would depend on
   each run's beam profile. `--weighted` makes the weighted fit nominal instead.
3. **Statistical error:** Poisson bootstrap of the 2D histogram (default 200 replicas). The full
   chain is repeated on every replica. `delta_c_stat` = std of $c$ over the replicas.
4. **Systematic error:** each variation is evaluated on the *same* replicas. A shift $D$ therefore has
   its own statistical error $\sigma_D$, and contributes $\sqrt{\max(0, D^2-\sigma_D^2)}$
   (Barlow). Within a source the maximum is taken; sources are added in quadrature.

| source | variation | group |
|---|---|---|
| `peak_window` | window k = 1.0, 2.0 (nominal 1.5) | estimator |
| `t_binning` | dt rebinned x2 | estimator |
| `fit_range` | central 60 % of the range | model |
| `fit_weighting` | weighted ↔ unweighted line fit | model |

The model sources are non-zero only because $dt(x)$ is not straight. They quantify how much the
"effective" $c$ depends on how it is defined.

**Not covered** (needs re-filling the histograms): time-walk correction, track and fiducial cuts,
reference-time window. Compare DS- and SF-reference results as a reference cross-check.

## Key JSON fields (per channel)

| field | meaning |
|---|---|
| `c_scint` | nominal value [cm/ns] |
| `delta_c_stat` | bootstrap statistical error (`delta_c_fit` is an alias for old code) |
| `delta_c_stat_analytic` | propagated from the slice bootstrap errors (cross-check of the above) |
| `delta_c_syst`, `_estimator`, `_model` | total / per-group systematic |
| `syst_sources`, `variations` | per-source contribution; raw shift, its stat error and significance |
| `chi2_ndf`, `chi2_pvalue` | straight-line goodness of fit using bootstrap point errors |
| `curvature`, `curvature_signif` | quadratic term [ns/cm²] and its significance |
| `sigma_core`, `window_half_width` | peak core width and fit window [ns] |
| `points` | slice x, y, ey (only with `--save-points`) |

## Running

```bash
# closure test on toy MC (bias and error coverage); takes about 1 min
../../scripts/fit_cscint_boot.py --selftest

# one run locally
../../scripts/fit_cscint_boot.py -r 5120 -j 8

# HTCondor (from lxplus), 8 cores per run
condor_submit cscint_boot.sub                                        # all 73 runs
condor_submit cscint_boot.sub args_file=$PWD/args_catII_stable.txt   # 17 stable 2022 runs
condor_submit cscint_boot.sub n_boot=500 force=1                     # more replicas, overwrite
condor_submit cscint_boot.sub extra="--weighted" out_dir=/eos/user/i/idioniso/Timing/cscint/fits_boot_weighted
```

Runtime: about 0.7 s per histogram at B = 200 on one core, roughly 2400 histograms per run.
