# Per-run SciFi-vs-DS time offset (all 2022 + 2023 physics runs)

`delta = (t0_DS - t0_SF) - ToF` per matched clean muon (`scripts/event_ref_time.py`, SciFi and DS tracks matched at z = 430 cm),
fitted per partition and combined per run. Use: `t_SF in the DS clock = t_SF + delta`.

1. Job list (already made; regenerate with `./make_args.py [--years ..] [-K 5] [--min-entries 100000]`):
   `args_scifi_offset_all.txt`, 596 runs (physics collisions, >= 100k events), K = 5 partitions per run (evenly spaced, never partition 0), 1690 jobs.
2. Submit on lxplus: `cd .../htcondor/scifiOffset && condor_submit scifi_offset.sub`
   (one 50k-event partition per job, ~2-3 min, `longlunch`; results `/eos/user/i/idioniso/Timing/scifi_ds_offset_parts/run<R>/part_<P>.json`;
   finished jobs are skipped when resubmitting, `force=1` redoes them, `nev=100000` changes the event count).
3. Collect (any machine with /eos): `scripts/collect_scifi_ds_offset.py` -> `/eos/user/i/idioniso/Timing/TW/scifi_ds_offset_all.{json,csv}`
   with `delta_ns`, `delta_err_ns`, `delta_spread_ns` (partition-to-partition std = drift inside the run), `n_muons`, `flag`.

No reference-time window files are needed: `--auto-windows` takes the tsf0 / tds0 peaks of the matched muons and keeps +-1.2 ns around them
(reproduces the window-based result to < 2 ps on 8 runs of all periods).
