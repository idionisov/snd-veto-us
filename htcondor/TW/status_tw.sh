#!/bin/bash
# ==============================================================================
# Progress of the TW pipeline per run: partitions filled / expected, merged, fitted
#   ./status_tw.sh [args_partitions file]   (default: args_partitions_all.txt)
# ==============================================================================
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ARGS="${1:-${DIR}/args_partitions_all.txt}"
BASE="/eos/user/i/idioniso/Timing/TW"
printf "%-7s %-7s %12s %7s %7s\n" run cat "parts" merged fitted
tot_e=0; tot_d=0; n_m=0; n_f=0; n_r=0
while read -r run cat; do
    exp=$(awk -v r="${run}" '$1==r' "${ARGS}" | wc -l)
    done_n=$(find "${BASE}/parts/${cat}/run${run}" -maxdepth 1 -name "part_*.root" -size +1k 2>/dev/null | wc -l)
    m="-"; f="-"
    [ -s "${BASE}/runs/run${run}.root" ] && { m="yes"; n_m=$((n_m+1)); }
    [ -s "${BASE}/fits/run${run}_tw_cscint.json" ] && { f="yes"; n_f=$((n_f+1)); }
    printf "%-7s %-7s %5d / %-5d %7s %7s\n" "${run}" "${cat}" "${done_n}" "${exp}" "${m}" "${f}"
    tot_e=$((tot_e+exp)); tot_d=$((tot_d+done_n)); n_r=$((n_r+1))
done < <(awk '{print $1, $3}' "${ARGS}" | sort -u -k1,1n)
echo "----------------------------------------------------------"
echo "partitions ${tot_d}/${tot_e} | merged ${n_m}/${n_r} runs | fitted ${n_f}/${n_r} runs"
command -v condor_q >/dev/null && condor_q -totals 2>/dev/null | tail -2
