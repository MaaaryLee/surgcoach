#!/usr/bin/env bash
#SBATCH --job-name=score-sun
#SBATCH --partition=defq
#SBATCH --gres=gpu:4  # Gemma 3 27B is ~54 GB in bf16; 4x A5000 = 96 GB
#SBATCH --cpus-per-task=8
#SBATCH --output=score-sun-%j.out
#SBATCH --error=score-sun-%j.err

# Score a generated batch with a judge model -- the SUNFLOWER copy of
# score_rubric.sbatch. Self-test only:
#   BATCH=<dir> SELF_TEST_ONLY=1 sbatch scripts/score_rubric_sunflower.sbatch
#
# Submitted rather than run interactively because the cluster is rarely free: an
# salloc for 4 GPUs sat in (Resources) behind two jobs that had been running for
# 2 days. A batch job waits without anyone watching it.
#
#   BATCH=outputs/event_qa_30298 sbatch scripts/score_rubric.sbatch
#   BATCH=outputs/event_qa_30298 JUDGE=some/other-model sbatch scripts/score_rubric.sbatch
#
# Pass variables as an environment prefix, NOT through --export. sbatch's export
# list is comma separated, so --export=ALL,X="a,b" silently sets X=a. That cost a
# job once already.
#
# GPU sizing. Gemma 3 27B is ~54 GB in bf16, so 2 A6000s (96 GB) is comfortable and
# 2 is deliberately the default rather than 4: a 2-GPU job schedules on a node's
# leftovers, where a 4-GPU job waits for most of a node to clear. With one user
# holding mirage on a 14-day allocation that difference was days.
#
# DeepSeek-V4-Flash was the original judge and does not work here at all. It ships
# FP8; FP8 needs compute capability >= 8.9 and an A6000 is 8.6, so transformers
# dequantizes to bf16 -- turning 148.7 GB into roughly 296 GB against 192 GB of VRAM
# on 4 GPUs. Job 30458 surfaced it as `module 'torch' has no attribute
# 'float8_e8m0fnu'`, which reads like a version problem and is not one: a newer torch
# would reach the same wall one step later. It needs 8 GPUs and a newer torch, and is
# not worth either.
#
#   MIN_FREE_GPUS=2 sbatch --gres=gpu:4 scripts/score_rubric.sbatch   # a larger judge

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ ! -f "$HERE/cluster_env_event_qa.sh" ]; then
  HERE="${SLURM_SUBMIT_DIR:-$PWD}/scripts"
fi
if [ ! -f "$HERE/cluster_env_event_qa.sh" ]; then
  echo "ERROR: cannot find the repo's scripts/ directory (tried $HERE)" >&2
  exit 1
fi
# Sunflower: the same four differences as run_multibypass_qa_sunflower.sbatch --
# defq, no --mem (Slurm reports 1 MB per node), /mnt/sun is /data here, and the
# shared torch needs the uv Python 3.10 on /mnt/meg.
SUN_PY="${SUN_PY:-/mnt/meg/paneric/.python/uv-pythons/cpython-3.10-linux-x86_64-gnu}"
export PATH="$SUN_PY/bin:$PATH"
export PYDEV_ROOT="${PYDEV_ROOT:-$SUN_PY/include}"
export SHARED="${SHARED:-/data/shared/datasets/surgical_skill}"
export QWEN36_PACKAGE_DIR="${QWEN36_PACKAGE_DIR:-$SHARED/.python/qwen36/site-packages}"
export HF_HOME="${HF_HOME:-/mnt/meg/paneric/.cache/huggingface}"
if [ "$(python3 -c 'import sys; print(sys.version_info[:2] == (3, 10))')" != "True" ]; then
  echo "ERROR: python3 is $(python3 --version 2>&1), not 3.10." >&2
  exit 1
fi
. "$HERE/cluster_env_event_qa.sh"
printf '%s' "$CLUSTER_NOTES"

BATCH="${BATCH:-outputs/event_qa_30298}"
JUDGE="${JUDGE:-google/gemma-3-27b-it}"
RUBRIC="${RUBRIC:-Prompts_And_Pipeline/llm-rubric-v4.md}"
FAULTS_ONLY="${FAULTS_ONLY:-}"
# Where the scores land. The default is what score_rubric.py would pick anyway, but
# naming it here makes it settable -- and a batch scored under two rubric versions
# needs that. outputs/event_qa_30298 has been scored three times; the reports were
# once byte-identical because only the report filename changed while both runs read
# rubric_scores.jsonl. Pass OUT when rescoring a batch that already has scores:
#   OUT=outputs/event_qa_30298/rubric_scores_v4.jsonl sbatch scripts/score_rubric.sbatch
OUT="${OUT:-$BATCH/rubric_scores.jsonl}"
echo "BATCH               $BATCH"
echo "JUDGE               $JUDGE"
echo "RUBRIC              $RUBRIC"
echo "OUT                 $OUT"

cd "$WORK_DIR"
[ -f "$BATCH/qa_records.jsonl" ] || { echo "ERROR: no records at $BATCH" >&2; exit 1; }
[ -f "$RUBRIC" ] || { echo "ERROR: no rubric at $RUBRIC" >&2; exit 1; }
if [ -f "$OUT" ] && [ -z "${OVERWRITE:-}" ]; then
  echo "ERROR: $OUT already exists. A rescore under a new rubric should not" >&2
  echo "       overwrite the old scores -- the comparison between them is the" >&2
  echo "       point. Pass OUT=<new path>, or OVERWRITE=1 to replace it." >&2
  exit 1
fi

# The judge must not be the model that wrote the answers. v4 removed rationale_score,
# which was the original reason for this guard -- every remaining check has its ground
# truth in the prompt. The guard stays because cause_check inherited the problem in a
# narrower form: it asks whether the inferred cause claims something unobservable, and
# the model that WROTE that cause wrote it believing it was fine. Asking it to catch
# its own rule violation is the one question it is worst placed to answer.
GEN_MODEL=$(python3 - "$BATCH/qa_records.jsonl" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as f:
    for line in f:
        if line.strip():
            print((json.loads(line).get("model") or {}).get("model_id", "?")); break
PY
)
echo "GENERATED BY        $GEN_MODEL"
if [ "$GEN_MODEL" = "$JUDGE" ]; then
  echo "ERROR: the judge is the model that generated these answers." >&2
  echo "       cause_check would ask it to catch its own rule violations. Pass a" >&2
  echo "       different JUDGE, or set ALLOW_SELF_JUDGE=1 to override deliberately." >&2
  [ -n "${ALLOW_SELF_JUDGE:-}" ] || exit 1
fi

# How much memory a GPU may already have on it and still count as free. 2000 MiB was
# hardcoded, and on a shared node that is too strict rather than too safe. Job 30487
# spent its life in the poll loop below -- "poll 3: only 1 free GPUs" -- on an 8-GPU
# node where it needed two. Of the eight: four held this project's other job, one held
# another user's, and two carried ~2.5 GB of residue each. Those two had 45 GB free,
# ample for a model wanting 26 GB per GPU, and were rejected anyway. One GPU qualified.
#
# The default stays 2000 so the guard keeps its original strictness where that has been
# working. Raise it when the node is busy and the model is small relative to a card:
#   FREE_MB=8000 sbatch scripts/score_rubric.sbatch
FREE_MB="${FREE_MB:-2000}"

# Same GPU discipline as the generation job: neither cluster isolates GPUs between
# jobs, so pin the ones actually free rather than trusting the allocation, and wait
# instead of dying if too few are.
#
# But only among the GPUs SLURM ASSIGNED: scanning for any free card put two
# generation jobs on the same four GPUs on sunflower (35572, 35573) and both died.
GIVEN="${SLURM_STEP_GPUS:-${SLURM_JOB_GPUS:-${CUDA_VISIBLE_DEVICES:-}}}"
export CUDA_DEVICE_ORDER=PCI_BUS_ID
echo "SLURM ASSIGNED GPUS ${GIVEN:-<none reported; scanning all>}"
NUM_FREE=0; FREE_GPUS=""
for attempt in $(seq 1 "${GPU_WAIT_TRIES:-40}"); do
  FREE_GPUS=$(nvidia-smi --query-gpu=index,memory.used --format=csv,noheader,nounits \
              | awk -F', ' -v lim="$FREE_MB" -v given="$GIVEN" '
                  BEGIN { n = split(given, g, ","); for (i = 1; i <= n; i++) ok[g[i]] = 1 }
                  $2 < lim && (n == 0 || ($1 in ok)) { print $1 }' | paste -sd, -)
  NUM_FREE=$(echo "$FREE_GPUS" | tr ',' '\n' | grep -c . || true)
  if [ "$NUM_FREE" -ge "${MIN_FREE_GPUS:-4}" ]; then break; fi
  echo "poll $attempt: only $NUM_FREE free GPUs; sleeping 300s"
  sleep 300
done
if [ "$NUM_FREE" -lt "${MIN_FREE_GPUS:-4}" ]; then
  echo "ERROR: still only $NUM_FREE free GPUs; giving up" >&2; exit 1
fi
FREE_GPUS=$(echo "$FREE_GPUS" | tr ',' '\n' \
            | head -n "${MAX_GPUS:-${SLURM_GPUS_ON_NODE:-4}}" | paste -sd, -)
echo "using GPUs: [$FREE_GPUS]"
export CUDA_VISIBLE_DEVICES="$FREE_GPUS"

# The self-test is a gate, not a formality. It feeds the judge records that
# each break exactly one domain; a judge that scores those 2 would score the whole
# batch 2, and the output would be indistinguishable from a clean result. So the
# full run only happens if the judge demonstrably fails things it should fail.
echo
echo "=== self-test: can this judge fail a broken record? ==="
# Exit 2 means the judge ran and failed; anything else nonzero means it never got
# far enough to be judged. Conflating those cost real time on job 30458, which died
# loading the model and was reported as a rubric problem.
gate=0
python3 -u scripts/score_rubric.py "$BATCH" \
      --rubric "$RUBRIC" --backend transformers --judge-model "$JUDGE" --self-test \
  || gate=$?
case "$gate" in
  0)
    echo "self-test passed"
    ;;
  2)
    echo "ERROR: the judge scored at least one deliberately broken record as good." >&2
    echo "       It loaded and answered -- this is a judge or rubric problem, not a" >&2
    echo "       setup one. Read the MISSED and FLAGGED lines above: MISSED names a" >&2
    echo "       defect it let through, FLAGGED a correct record it marked down. Both" >&2
    echo "       disqualify. Fix that field's wording in $RUBRIC, or try another" >&2
    echo "       judge -- and read rubric-history.md first: explaining a distinction" >&2
    echo "       more forcefully made one draft 16x worse." >&2
    echo "       SKIP_SELF_TEST=1 proceeds anyway, for scores you know not to trust." >&2
    [ -n "${SKIP_SELF_TEST:-}" ] || exit 1
    ;;
  *)
    echo "ERROR: the self-test did not run (exit $gate). The judge never scored" >&2
    echo "       anything, so nothing above says whether the rubric works." >&2
    echo "       Read score-rubric-${SLURM_JOB_ID:-}.err for the traceback; it is" >&2
    echo "       usually the model failing to load. Not skippable: there is no" >&2
    echo "       partial result here to proceed past." >&2
    exit 1
    ;;
esac

if [ -n "${SELF_TEST_ONLY:-}" ]; then
  echo "SELF_TEST_ONLY set: stopping after the self-test."
  exit 0
fi

echo
echo "=== scoring $BATCH ==="
python3 -u scripts/score_rubric.py "$BATCH" \
  --rubric "$RUBRIC" \
  --backend transformers \
  --judge-model "$JUDGE" \
  --output "$OUT" \
  ${FAULTS_ONLY:+--faults-only}

echo "done. scores at $OUT"
