#!/bin/bash
# ==============================================================================
# One DAGMan workflow for several runs: per run  FILL_<run> -> MERGE_<run> -> FIT_<run>
# Runs are independent chains, so a failed run does not block the others.
#
#   ./make_dag_multi.sh NAME RUN [RUN ...] [options]     (or: NAME @runs.txt, one run per line)
#
#   --partitions FILE  partition list "run partition category" (default args_partitions_all.txt)
#   -B N               bootstrap replicas (default 100)      --extra "ARGS"  extra fit args
#   --delete-parts     delete partition files after a verified, complete merge
#   -f, --force        redo existing outputs                 --flavour F     (default workday)
#   --maxjobs N        max jobs queued at once (default 1000)
#   --submit           condor_submit_dag the result
# Files: dags/NAME/ . Single-run version: make_dag.sh
# ==============================================================================
set -eo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; cd "${DIR}"
NAME="${1:-}"; [ -n "${NAME}" ] && [[ "${NAME}" != -* ]] || { sed -n 2,16p "$0"; exit 1; }; shift
PARTS="${DIR}/args_partitions_all.txt"; NBOOT=100; EXTRA=""; DELETE=0; FORCE=0; FLAVOUR="workday"; MAXJOBS=1000; SUBMIT=0
RUNS=()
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
        @*) mapfile -t -O "${#RUNS[@]}" RUNS < <(awk 'NF{print $1}' "${1#@}"); shift ;;
        [0-9]*) RUNS+=("$1"); shift ;;
        *) echo "[ERROR] unknown option $1" >&2; exit 1 ;;
    esac
done
[ "${#RUNS[@]}" -gt 0 ] || { echo "[ERROR] no runs given" >&2; exit 1; }

OUTD="${DIR}/dags/${NAME}"; mkdir -p "${OUTD}" out err log
DAG="${OUTD}/tw_${NAME}.dag"
echo "# TW pipeline ${NAME}: ${#RUNS[@]} runs, fill -> merge -> fit (B=${NBOOT}, flavour ${FLAVOUR})" > "${DAG}"
echo "CONFIG ${OUTD}/dagman.config" >> "${DAG}"
echo "DAGMAN_MAX_JOBS_SUBMITTED = ${MAXJOBS}" > "${OUTD}/dagman.config"
TOT=0
for RUN in "${RUNS[@]}"; do
    PL="${OUTD}/args_partitions_${RUN}.txt"
    awk -v r="${RUN}" '$1==r' "${PARTS}" > "${PL}"
    N=$(wc -l < "${PL}"); [ "${N}" -gt 0 ] || { echo "[ERROR] no partitions for run ${RUN} in ${PARTS}" >&2; exit 1; }
    CAT=$(awk 'NR==1{print $3}' "${PL}"); echo "${RUN} ${CAT}" > "${OUTD}/args_run_${RUN}.txt"
    TOT=$((TOT+N))
    cat >> "${DAG}" <<DAGEOF

# ---- run ${RUN} (${CAT}, ${N} partitions)
JOB FILL_${RUN} ${DIR}/tw_fill.sub
VARS FILL_${RUN} args_file="${PL}" flavour="${FLAVOUR}" force="${FORCE}"
RETRY FILL_${RUN} 2
JOB MERGE_${RUN} ${DIR}/tw_merge.sub
VARS MERGE_${RUN} args_file="${OUTD}/args_run_${RUN}.txt" expected_args="${PL}" flavour="${FLAVOUR}" force="${FORCE}" delete_parts="${DELETE}"
RETRY MERGE_${RUN} 2
JOB FIT_${RUN} ${DIR}/tw_fit.sub
VARS FIT_${RUN} args_file="${OUTD}/args_run_${RUN}.txt" flavour="${FLAVOUR}" force="${FORCE}" n_boot="${NBOOT}" extra="${EXTRA}"
RETRY FIT_${RUN} 2
PARENT FILL_${RUN} CHILD MERGE_${RUN}
PARENT MERGE_${RUN} CHILD FIT_${RUN}
DAGEOF
done
cat "${OUTD}"/args_partitions_*.txt > "${OUTD}/args_partitions.txt"
echo " ~ wrote ${DAG}: ${#RUNS[@]} runs, ${TOT} fill jobs, ${#RUNS[@]} merges, ${#RUNS[@]} fits"
if [ "${SUBMIT}" -eq 1 ]; then cd "${OUTD}" && condor_submit_dag -f "${DAG}"
else echo " ~ submit:  cd ${OUTD} && condor_submit_dag tw_${NAME}.dag   (or rerun with --submit)"; fi
