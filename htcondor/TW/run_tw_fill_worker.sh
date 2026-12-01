#!/bin/bash
set -eo pipefail
# ==============================================================================
# SND@LHC HTCondor Worker: TW fill for one raw-data partition
#   $1 RUN   $2 PARTITION   $3 CATEGORY   $4 OUT_BASE
#   env FORCE=1 to redo an existing partition
# ==============================================================================
RUN="${1:?run}"
PARTITION="${2:?partition}"
CATEGORY="${3:?category}"
OUT_BASE="${4:-/eos/user/i/idioniso/Timing/TW/parts}"
FORCE="${FORCE:-0}"

WORK_DIR="/afs/cern.ch/work/i/idioniso/snd-veto-us"
PY_SCRIPT="${WORK_DIR}/scripts/tw_cscint_fill.py"
WINDOWS_JSON="${WORK_DIR}/config/ref_time_windows.json"
TARGET_DIR="${OUT_BASE}/${CATEGORY}/run${RUN}"
TARGET_FILE="${TARGET_DIR}/part_${PARTITION}.root"

echo "======================================================================"
echo " TW fill | host $(hostname) | run ${RUN} partition ${PARTITION} (${CATEGORY})"
echo " -> ${TARGET_FILE}   $(date '+%Y-%m-%d %H:%M:%S')"
echo "======================================================================"

if [ "${FORCE}" != "1" ] && [ -f "${TARGET_FILE}" ] && [ "$(stat -c%s "${TARGET_FILE}")" -gt 1000 ]; then
    echo "[INFO] ${TARGET_FILE} exists, skipping (FORCE=1 to redo)."
    exit 0
fi

source "${WORK_DIR}/sndswEnv.sh"

SCRATCH_DIR="${_CONDOR_SCRATCH_DIR:-/tmp}/tw_${RUN}_part${PARTITION}_$$"
mkdir -p "${SCRATCH_DIR}"
trap 'rm -rf "${SCRATCH_DIR}"' EXIT
TEMP_OUT="${SCRATCH_DIR}/part_${PARTITION}.root"

cd "${SCRATCH_DIR}"
python3 -X faulthandler "${PY_SCRIPT}" -r "${RUN}" -P "${PARTITION}" \
    --windows-json "${WINDOWS_JSON}" -o "${TEMP_OUT}"

SIZE=$(stat -c%s "${TEMP_OUT}" 2>/dev/null || echo 0)
if [ "${SIZE}" -lt 1000 ]; then
    echo "[ERROR] output ${TEMP_OUT} missing or too small (${SIZE} bytes)" >&2
    exit 1
fi

mkdir -p "${TARGET_DIR}"
cp -f "${TEMP_OUT}" "${TARGET_FILE}.tmp"
mv -f "${TARGET_FILE}.tmp" "${TARGET_FILE}"
echo "[SUCCESS] ${TARGET_FILE} (${SIZE} bytes)  $(date '+%Y-%m-%d %H:%M:%S')"
