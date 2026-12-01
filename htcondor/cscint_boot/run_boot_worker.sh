#!/bin/bash
set -eo pipefail
# ==============================================================================
# HTCondor worker: bootstrap c_scint fit of one run
#   $1 RUN   $2 IN_DIR   $3 OUT_DIR
#   env: FORCE (0/1), N_BOOT, N_JOBS, EXTRA_ARGS
# ==============================================================================
RUN="$1"
IN_DIR="${2:-/eos/user/i/idioniso/Timing/cscint/runs}"
OUT_DIR="${3:-/eos/user/i/idioniso/Timing/cscint/fits_boot}"
FORCE="${FORCE:-0}"
N_BOOT="${N_BOOT:-200}"
N_JOBS="${N_JOBS:-8}"
SCRIPT="/afs/cern.ch/work/i/idioniso/snd-veto-us/scripts/fit_cscint_boot.py"

IN_FILE="${IN_DIR}/run${RUN}.root"
OUT_FILE="${OUT_DIR}/run${RUN}_cscint.json"
[ -f "${IN_FILE}" ] || { echo "[ERROR] missing ${IN_FILE}" >&2; exit 1; }
if [ "${FORCE}" != "1" ] && [ -s "${OUT_FILE}" ]; then
    echo "[INFO] ${OUT_FILE} exists, skipping (FORCE=1 to redo)"; exit 0
fi
mkdir -p "${OUT_DIR}"

SCRATCH="${_CONDOR_SCRATCH_DIR:-$(mktemp -d)}"
cp -f "${IN_FILE}" "${SCRATCH}/run${RUN}.root"
echo " ~ Run ${RUN}: B=${N_BOOT}, jobs=${N_JOBS}, extra='${EXTRA_ARGS}' on $(hostname)"

# shellcheck disable=SC2086
/usr/bin/python3 "${SCRIPT}" -i "${SCRATCH}/run${RUN}.root" -o "${SCRATCH}/run${RUN}_cscint.json" \
    -B "${N_BOOT}" -j "${N_JOBS}" -f ${EXTRA_ARGS}

cp -f "${SCRATCH}/run${RUN}_cscint.json" "${OUT_FILE}.tmp"
mv -f "${OUT_FILE}.tmp" "${OUT_FILE}"
rm -f "${SCRATCH}/run${RUN}.root" "${SCRATCH}/run${RUN}_cscint.json"
echo " ~ Wrote ${OUT_FILE}"
