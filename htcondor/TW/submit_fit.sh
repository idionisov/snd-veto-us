#!/bin/bash
# ==============================================================================
# Submit joint c_scint + time-walk fits (one per merged run)
#   ./submit_fit.sh [all|catII|catIII|<runs file>] [-f] [-B N] [--extra "--unweighted ..."] [--out DIR] [--dry-run]
# ==============================================================================
set -eo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; cd "${DIR}"
SEL="all"; FORCE=0; NBOOT=100; EXTRA=""; DRY_RUN=0; FLAVOUR="workday"
OUT="/eos/user/i/idioniso/Timing/TW/fits"
while [[ $# -gt 0 ]]; do
    case "$1" in
        -f|--force) FORCE=1; shift ;;
        -B|--n-boot) NBOOT="$2"; shift 2 ;;
        --extra) EXTRA="$2"; shift 2 ;;
        --out) OUT="$2"; shift 2 ;;
        --flavour) FLAVOUR="$2"; shift 2 ;;
        --dry-run) DRY_RUN=1; shift ;;
        -h|--help) sed -n 2,5p "$0"; exit 0 ;;
        *) SEL="$1"; shift ;;
    esac
done
case "${SEL}" in
    all|catII|catIII) ARGS="${DIR}/args_runs_${SEL}.txt" ;;
    *) ARGS="$(readlink -f "${SEL}")" ;;
esac
[ -f "${ARGS}" ] || { echo "[ERROR] runs file not found: ${SEL}" >&2; exit 1; }
# only runs whose merged file exists
READY="${DIR}/args_runs_fit_ready.txt"
while read -r run cat; do
    [ -s "/eos/user/i/idioniso/Timing/TW/runs/run${run}.root" ] && echo "${run} ${cat}"
done < "${ARGS}" > "${READY}"
echo " ~ TW fit: $(wc -l < "${READY}") of $(wc -l < "${ARGS}") runs merged and ready (B=${NBOOT}, extra='${EXTRA}', out ${OUT})"
[ "${DRY_RUN}" -eq 1 ] && { head -5 "${READY}"; echo " ~ dry run"; exit 0; }
[ -s "${READY}" ] || { echo " ~ nothing to submit"; exit 0; }
condor_submit tw_fit.sub args_file="${READY}" force="${FORCE}" n_boot="${NBOOT}" extra="${EXTRA}" \
    out_dir="${OUT}" flavour="${FLAVOUR}"
