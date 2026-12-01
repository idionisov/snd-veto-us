#!/bin/bash
set -eo pipefail
# ==============================================================================
# SND@LHC HTCondor Worker: merge TW partitions of one run
#   $1 RUN   $2 CATEGORY
#   env FORCE=1 re-merge, DELETE_PARTS=1 delete partitions after a verified merge,
#       N_JOBS parallel hadd, EXPECTED_ARGS partition list used for the completeness check
# ==============================================================================
RUN="${1:?run}"
CAT="${2:?category}"
FORCE="${FORCE:-0}"
DELETE_PARTS="${DELETE_PARTS:-0}"
N_JOBS="${N_JOBS:-4}"
BASE="/eos/user/i/idioniso/Timing/TW"
IN_DIR="${BASE}/parts/${CAT}/run${RUN}"
OUT_DIR="${BASE}/runs"
OUT_FILE="${OUT_DIR}/run${RUN}.root"
HERE="/afs/cern.ch/work/i/idioniso/snd-veto-us/htcondor/TW"
EXPECTED_ARGS="${EXPECTED_ARGS:-${HERE}/args_partitions_all.txt}"

if [ "${FORCE}" != "1" ] && [ -s "${OUT_FILE}" ]; then
    echo "[INFO] ${OUT_FILE} exists, skipping (FORCE=1 to redo)."; exit 0
fi

source /afs/cern.ch/work/i/idioniso/snd-veto-us/sndswEnv.sh

mapfile -t PARTS < <(find "${IN_DIR}" -maxdepth 1 -name "part_*.root" 2>/dev/null | sort -V)
N_FOUND=${#PARTS[@]}
N_EXPECTED=$(awk -v r="${RUN}" '$1==r' "${EXPECTED_ARGS}" | wc -l)
echo " ~ Run ${RUN} (${CAT}): ${N_FOUND} partition files found, ${N_EXPECTED} expected"
if [ "${N_FOUND}" -eq 0 ]; then
    echo "[ERROR] no partitions in ${IN_DIR}" >&2; exit 1
fi
if [ "${N_FOUND}" -lt "${N_EXPECTED}" ]; then
    echo "[WARNING] merging an incomplete set (${N_FOUND}/${N_EXPECTED}); partitions will NOT be deleted"
    DELETE_PARTS=0
fi

SCRATCH="${_CONDOR_SCRATCH_DIR:-$(mktemp -d)}"
TMP_OUT="${SCRATCH}/run${RUN}.root"
hadd -f505 -k -j "${N_JOBS}" "${TMP_OUT}" "${PARTS[@]}" > "${SCRATCH}/hadd.log" 2>&1 || {
    tail -30 "${SCRATCH}/hadd.log" >&2; echo "[ERROR] hadd failed" >&2; exit 1; }

# Verify: merged event counter equals the sum over partitions
python3 - "${TMP_OUT}" "${PARTS[@]}" <<'PYEOF'
import sys, uproot
merged, parts = sys.argv[1], sys.argv[2:]
tot = sum(float(uproot.open(p)["meta/counters"].values()[0]) for p in parts)
got = float(uproot.open(merged)["meta/counters"].values()[0])
print(f" ~ events: merged {got:,.0f}, sum of partitions {tot:,.0f}")
sys.exit(0 if abs(got - tot) < 0.5 else 1)
PYEOF

mkdir -p "${OUT_DIR}"
cp -f "${TMP_OUT}" "${OUT_FILE}.tmp"
mv -f "${OUT_FILE}.tmp" "${OUT_FILE}"
echo "[SUCCESS] ${OUT_FILE} ($(stat -c%s "${OUT_FILE}") bytes)"

if [ "${DELETE_PARTS}" == "1" ]; then
    rm -f "${PARTS[@]}" && rmdir "${IN_DIR}" 2>/dev/null || true
    echo " ~ deleted ${N_FOUND} partition files"
fi
