#!/bin/bash
set -eo pipefail
# ==============================================================================
# SND@LHC HTCondor Worker: per-event SiPM table (tw_events_fill.py) for one raw-data partition
#   $1 RUN   $2 PARTITION   $3 OUT_BASE   (env FORCE=1 to redo)
# Output: <OUT_BASE>/run<RUN>/ev_<PARTITION>.npz
# ==============================================================================
RUN="${1:?run}"; PARTITION="${2:?partition}"
OUT_BASE="${3:-/eos/user/i/idioniso/Timing/TW/events}"; FORCE="${FORCE:-0}"
WORK_DIR="/afs/cern.ch/work/i/idioniso/snd-veto-us"
TARGET_DIR="${OUT_BASE}/run${RUN}"; TARGET_FILE="${TARGET_DIR}/ev_${PARTITION}.npz"
echo " TW events | host $(hostname) | run ${RUN} partition ${PARTITION} -> ${TARGET_FILE}  $(date '+%F %T')"
if [ "${FORCE}" != "1" ] && [ -f "${TARGET_FILE}" ] && [ "$(stat -c%s "${TARGET_FILE}")" -gt 1000 ]; then
    echo "[INFO] exists, skipping"; exit 0; fi
source "${WORK_DIR}/sndswEnv.sh"
SCRATCH_DIR="${_CONDOR_SCRATCH_DIR:-/tmp}/twev_${RUN}_${PARTITION}_$$"; mkdir -p "${SCRATCH_DIR}"
trap 'rm -rf "${SCRATCH_DIR}"' EXIT
cd "${SCRATCH_DIR}"
python3 -X faulthandler "${WORK_DIR}/scripts/tw_events_fill.py" -r "${RUN}" -P "${PARTITION}" \
    --windows-json "${WORK_DIR}/config/ref_time_windows.json" -o "${SCRATCH_DIR}/ev.npz"
SIZE=$(stat -c%s "${SCRATCH_DIR}/ev.npz" 2>/dev/null || echo 0)
[ "${SIZE}" -gt 1000 ] || { echo "[ERROR] output too small (${SIZE})" >&2; exit 1; }
mkdir -p "${TARGET_DIR}"; cp -f "${SCRATCH_DIR}/ev.npz" "${TARGET_FILE}.tmp"; mv -f "${TARGET_FILE}.tmp" "${TARGET_FILE}"
echo "[SUCCESS] ${TARGET_FILE} (${SIZE} bytes)  $(date '+%F %T')"
