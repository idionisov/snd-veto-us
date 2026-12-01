#!/bin/bash
# ==============================================================================
# Submit TW fill jobs (one per raw-data partition)
#   ./submit_fill.sh [all|catII|catIII|catIII_max15|2023|2024|2025|2026|<args file>] [options]
# ==============================================================================
set -eo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; cd "${DIR}"
FLAVOUR="workday"; FORCE=0; MISSING_ONLY=0; DRY_RUN=0; SEL="all"
OUT_BASE="/eos/user/i/idioniso/Timing/TW/parts"

usage() {
    cat <<USAGE
Usage: $0 [selection] [options]
Selection: all (default: catII all partitions + catIII 40/run), catII, catIII, catIII_max15,
           2023, 2024, 2025, 2026 (catIII year, 40/run), or a path to an args file "run partition category"
Options:
  -m, --missing-only   only partitions without an output file on EOS
  -f, --force          re-process existing partitions (FORCE=1)
  --flavour F          HTCondor JobFlavour (default: workday)
  --dry-run            show what would be submitted
USAGE
    exit 0
}
while [[ $# -gt 0 ]]; do
    case "$1" in
        -m|--missing-only) MISSING_ONLY=1; shift ;;
        -f|--force) FORCE=1; shift ;;
        --flavour) FLAVOUR="$2"; shift 2 ;;
        --dry-run) DRY_RUN=1; shift ;;
        -h|--help) usage ;;
        *) SEL="$1"; shift ;;
    esac
done
case "${SEL}" in
    all) ARGS="${DIR}/args_partitions_all.txt" ;;
    catII) ARGS="${DIR}/args_partitions_catII.txt" ;;
    catIII) ARGS="${DIR}/args_partitions_catIII_max40.txt" ;;
    catIII_max15) ARGS="${DIR}/args_partitions_catIII_max15.txt" ;;
    2023|2024|2025|2026) ARGS="${DIR}/args_partitions_catIII_${SEL}_max40.txt" ;;
    *) ARGS="$(readlink -f "${SEL}")" ;;
esac
[ -f "${ARGS}" ] || { echo "[ERROR] args file not found: ${ARGS}" >&2; exit 1; }

if [ "${MISSING_ONLY}" -eq 1 ]; then
    MISSING="${DIR}/args_partitions_missing.txt"
    awk -v base="${OUT_BASE}" '{print $0 " " base "/" $3 "/run" $1 "/part_" $2 ".root"}' "${ARGS}" |
        while read -r run part cat path; do
            [ -s "${path}" ] || echo "${run} ${part} ${cat}"
        done > "${MISSING}"
    echo " ~ $(wc -l < "${MISSING}") of $(wc -l < "${ARGS}") partitions missing"
    ARGS="${MISSING}"
fi
N=$(wc -l < "${ARGS}")
echo " ~ TW fill: ${N} jobs from ${ARGS} (flavour ${FLAVOUR}, force ${FORCE})"
if [ "${DRY_RUN}" -eq 1 ]; then head -5 "${ARGS}"; echo " ~ dry run, nothing submitted"; exit 0; fi
[ "${N}" -gt 0 ] || { echo " ~ nothing to submit"; exit 0; }
condor_submit tw_fill.sub args_file="${ARGS}" flavour="${FLAVOUR}" force="${FORCE}"
