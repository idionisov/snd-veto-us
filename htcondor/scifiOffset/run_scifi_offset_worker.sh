#!/bin/bash
set -eo pipefail
# ==============================================================================
# SND@LHC HTCondor worker: SciFi-vs-DS reference-time offset (event_ref_time.py --auto-windows)
# for one raw-data partition.   $1 RUN  $2 PARTITION  $3 YEAR  $4 OUT_BASE   (env FORCE=1, NEV=50000)
# Output: <OUT_BASE>/run<RUN>/part_<PARTITION>.{json,root}
# ==============================================================================
RUN="${1:?run}"; PARTITION="${2:?partition}"; YEAR="${3:?year}"
OUT_BASE="${4:-/eos/user/i/idioniso/Timing/scifi_ds_offset_parts}"
FORCE="${FORCE:-0}"; NEV="${NEV:-50000}"
WORK_DIR="/afs/cern.ch/work/i/idioniso/snd-veto-us"
TARGET_DIR="${OUT_BASE}/run${RUN}"; TARGET="${TARGET_DIR}/part_${PARTITION}"
echo " SciFi-DS offset | host $(hostname) | run ${RUN} part ${PARTITION} year ${YEAR} -> ${TARGET}.json  $(date '+%F %T')"
if [ "${FORCE}" != "1" ] && [ -s "${TARGET}.json" ]; then echo "[INFO] exists, skipping"; exit 0; fi
source "${WORK_DIR}/sndswEnv.sh"
SCRATCH_DIR="${_CONDOR_SCRATCH_DIR:-/tmp}/sfoff_${RUN}_${PARTITION}_$$"; mkdir -p "${SCRATCH_DIR}"
trap 'rm -rf "${SCRATCH_DIR}"' EXIT
cd "${SCRATCH_DIR}"
python3 -X faulthandler "${WORK_DIR}/scripts/event_ref_time.py" --worker --auto-windows \
    -r "${RUN}" -P "${PARTITION}" -n "${NEV}" -p "/eos/experiment/sndlhc/convertedData/physics/${YEAR}/" \
    --windows-json /nonexistent --ref-runs-dir /nonexistent -o "${SCRATCH_DIR}/res.root"
[ -s "${SCRATCH_DIR}/res.json" ] || { echo "[ERROR] no result json" >&2; exit 1; }
mkdir -p "${TARGET_DIR}"
cp -f "${SCRATCH_DIR}/res.root" "${TARGET}.root.tmp" && mv -f "${TARGET}.root.tmp" "${TARGET}.root"
cp -f "${SCRATCH_DIR}/res.json" "${TARGET}.json.tmp" && mv -f "${TARGET}.json.tmp" "${TARGET}.json"
echo "[SUCCESS] ${TARGET}.json  $(date '+%F %T')"
