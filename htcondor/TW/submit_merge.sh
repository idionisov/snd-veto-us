#!/bin/bash
# ==============================================================================
# Submit TW merge jobs (one per run): parts/<cat>/run<RUN>/part_*.root -> runs/run<RUN>.root
#   ./submit_merge.sh [all|catII|catIII|<runs file "run category">] [-f] [--delete-parts] [--dry-run]
# ==============================================================================
set -eo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; cd "${DIR}"
SEL="all"; FORCE=0; DELETE=0; DRY_RUN=0; FLAVOUR="workday"
while [[ $# -gt 0 ]]; do
    case "$1" in
        -f|--force) FORCE=1; shift ;;
        --delete-parts) DELETE=1; shift ;;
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
echo " ~ TW merge: $(wc -l < "${ARGS}") runs from ${ARGS} (force ${FORCE}, delete parts ${DELETE})"
[ "${DRY_RUN}" -eq 1 ] && { head -5 "${ARGS}"; echo " ~ dry run"; exit 0; }
condor_submit tw_merge.sub args_file="${ARGS}" force="${FORCE}" delete_parts="${DELETE}" flavour="${FLAVOUR}"
