#!/bin/bash
set -eo pipefail
# ==============================================================================
# SND@LHC HTCondor Worker: joint c_scint + time-walk fit of one run
#   $1 RUN   $2 OUT_DIR
#   env FORCE, N_BOOT, N_JOBS, EXTRA_ARGS (passed to fit_tw_cscint.py)
# ==============================================================================
RUN="${1:?run}"
OUT_DIR="${2:-/eos/user/i/idioniso/Timing/TW/fits}"
FORCE="${FORCE:-0}"
N_BOOT="${N_BOOT:-100}"
N_JOBS="${N_JOBS:-8}"
IN_FILE="/eos/user/i/idioniso/Timing/TW/runs/run${RUN}.root"
OUT_FILE="${OUT_DIR}/run${RUN}_tw_cscint.json"
SCRIPT="/afs/cern.ch/work/i/idioniso/snd-veto-us/scripts/fit_tw_cscint.py"

[ -f "${IN_FILE}" ] || { echo "[ERROR] missing ${IN_FILE}" >&2; exit 1; }
if [ "${FORCE}" != "1" ] && [ -s "${OUT_FILE}" ]; then
    echo "[INFO] ${OUT_FILE} exists, skipping (FORCE=1 to redo)."; exit 0
fi
mkdir -p "${OUT_DIR}"

SCRATCH="${_CONDOR_SCRATCH_DIR:-$(mktemp -d)}"
cp -f "${IN_FILE}" "${SCRATCH}/run${RUN}.root"
echo " ~ Run ${RUN}: B=${N_BOOT}, jobs=${N_JOBS}, extra='${EXTRA_ARGS}' on $(hostname)"
# system python3 (numpy/scipy/uproot from ~/.local); no sndsw needed
# shellcheck disable=SC2086
/usr/bin/python3 "${SCRIPT}" -i "${SCRATCH}/run${RUN}.root" -o "${SCRATCH}/run${RUN}_tw_cscint.json" \
    -B "${N_BOOT}" -j "${N_JOBS}" -f -v ${EXTRA_ARGS}

cp -f "${SCRATCH}/run${RUN}_tw_cscint.json" "${OUT_FILE}.tmp"
mv -f "${OUT_FILE}.tmp" "${OUT_FILE}"
rm -f "${SCRATCH}/run${RUN}.root" "${SCRATCH}/run${RUN}_tw_cscint.json"
echo "[SUCCESS] ${OUT_FILE}"
