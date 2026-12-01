#!/bin/bash
# ==============================================================================
# Build (and optionally submit) a DAGMan workflow  fill -> merge -> fit  for one run
#
#   ./make_dag.sh RUN [options]
#
#   --partitions FILE   partition list "run partition category" (default: lines of
#                       args_partitions_all.txt for this run; falls back to all partitions
#                       found in args_partitions_catII*/catIII* lists)
#   -B N                bootstrap replicas of the fit (default 100)
#   --extra "ARGS"      extra arguments for fit_tw_cscint.py
#   --delete-parts      delete partition files after a verified, complete merge
#   -f, --force         redo existing partitions / merge / fit (FORCE=1)
#   --flavour F         JobFlavour for all stages (default workday)
#   --maxjobs N         max concurrently queued jobs of the DAG (default 1000)
#   --submit            condor_submit_dag the result (default: only write the files)
#
# Files go to dags/run<RUN>/ ; EOS output as in README.md.
# On failure DAGMan writes a rescue DAG; resubmitting the same .dag resumes it, and
# finished fills/merges/fits are skipped by the workers anyway.
# ==============================================================================
set -eo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; cd "${DIR}"
RUN="${1:-}"; [[ "${RUN}" =~ ^[0-9]+$ ]] || { sed -n 2,22p "$0"; exit 1; }; shift
PARTS=""; NBOOT=100; EXTRA=""; DELETE=0; FORCE=0; FLAVOUR="workday"; MAXJOBS=1000; SUBMIT=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --partitions) PARTS="$(readlink -f "$2")"; shift 2 ;;
        -B) NBOOT="$2"; shift 2 ;;
        --extra) EXTRA="$2"; shift 2 ;;
        --delete-parts) DELETE=1; shift ;;
        -f|--force) FORCE=1; shift ;;
        --flavour) FLAVOUR="$2"; shift 2 ;;
        --maxjobs) MAXJOBS="$2"; shift 2 ;;
        --submit) SUBMIT=1; shift ;;
        *) echo "[ERROR] unknown option $1" >&2; exit 1 ;;
    esac
done

OUTD="${DIR}/dags/run${RUN}"; mkdir -p "${OUTD}" out err log
PL="${OUTD}/args_partitions.txt"
if [ -n "${PARTS}" ]; then
    awk -v r="${RUN}" '$1==r' "${PARTS}" > "${PL}"
else
    awk -v r="${RUN}" '$1==r' args_partitions_all.txt > "${PL}"
fi
N=$(wc -l < "${PL}")
[ "${N}" -gt 0 ] || { echo "[ERROR] no partitions for run ${RUN} (use --partitions FILE)" >&2; exit 1; }
CAT=$(awk 'NR==1{print $3}' "${PL}")
echo "${RUN} ${CAT}" > "${OUTD}/args_runs.txt"

DAG="${OUTD}/tw_run${RUN}.dag"
cat > "${DAG}" <<DAGEOF
# TW pipeline for run ${RUN} (${CAT}): fill (${N} partition jobs) -> merge (hadd) -> fit (B=${NBOOT})
CONFIG ${OUTD}/dagman.config

JOB FILL  ${DIR}/tw_fill.sub
VARS FILL args_file="${PL}" flavour="${FLAVOUR}" force="${FORCE}"
RETRY FILL 2

JOB MERGE ${DIR}/tw_merge.sub
VARS MERGE args_file="${OUTD}/args_runs.txt" expected_args="${PL}" flavour="${FLAVOUR}" force="${FORCE}" delete_parts="${DELETE}"
RETRY MERGE 2

JOB FIT   ${DIR}/tw_fit.sub
VARS FIT args_file="${OUTD}/args_runs.txt" flavour="${FLAVOUR}" force="${FORCE}" n_boot="${NBOOT}" extra="${EXTRA}"
RETRY FIT 2

PARENT FILL  CHILD MERGE
PARENT MERGE CHILD FIT
DAGEOF
echo "DAGMAN_MAX_JOBS_SUBMITTED = ${MAXJOBS}" > "${OUTD}/dagman.config"

echo " ~ wrote ${DAG}  (${N} fill jobs -> 1 merge -> 1 fit, ${CAT}, flavour ${FLAVOUR}, B=${NBOOT})"
if [ "${SUBMIT}" -eq 1 ]; then
    cd "${OUTD}" && condor_submit_dag -f "${DAG}"
else
    echo " ~ submit with:  cd ${OUTD} && condor_submit_dag ${DAG}   (or rerun with --submit)"
fi
