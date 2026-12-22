#!/usr/bin/env bash
#SBATCH --job-name=mb140-sun
#SBATCH --partition=defq
#SBATCH --gres=gpu:4  # 4x A5000 = 96GB, the same headroom 2x A6000 gives
#SBATCH --cpus-per-task=8
# No --time: defq has MaxTime=UNLIMITED. This is the whole reason to be
# here -- oprime's 8h cap is what forced a 1,590-record batch into 13 jobs.
#SBATCH --output=mb140-sun-%j.out
#SBATCH --error=mb140-sun-%j.err

# Severity questions over MultiBypass140 -- the SUNFLOWER copy.
#
# Three things differ from run_multibypass_qa.sbatch, and each one is a hard
# failure rather than a preference, which is why this is a separate file rather
# than a flag:
#
#   1. Partition is defq, not a6000.
#   2. NO --mem. Sunflower reports RealMemory=1 (CfgTRES mem=1M) even though the
#      nodes really have ~230GB free, so ANY --mem request is unsatisfiable and
#      the job pends forever on "requested node configuration is not available".
#      DefMemPerNode=UNLIMITED, so asking for nothing gets everything.
#   3. Four GPUs, not two. A5000s are 24GB against the A6000's 48GB, so the
#      ~70GB of bf16 weights need four cards here to get the same headroom.
#
# Everything downstream -- the labels, the repo, the shared torch install, the
# HF cache -- is on the same mounts as oprime, so nothing else changes.
#
#   sbatch scripts/run_multibypass_qa_sunflower.sbatch            # all records
#   LIMIT=80 sbatch scripts/run_multibypass_qa_sunflower.sbatch    # a sample
#   LIMIT=80 SHARD=2/4 sbatch scripts/run_multibypass_qa_sunflower.sbatch
#
# SHARD exists to split a batch across jobs; on oprime that was how to get past
# an 8h wall, and here it is only for running several nodes in parallel. With
# 40 idle GPUs, 8 shards of 4 GPUs each is 32 GPUs at once: the full 1,590
# records in about 12 hours rather than 95.
#
# This job exists because the generator needs torch, and torch on this cluster lives
# in a shared site-packages directory that cluster_env_event_qa.sh puts on PYTHONPATH.
# Running the generator on the login node fails at `import torch` after building all
# 472 questions -- which is a useful failure, since everything before the model load
# is verified by then, but not one to repeat.

set -euo pipefail

# Slurm runs a COPY of this script from its own spool directory, so ${BASH_SOURCE[0]}
# points somewhere with nothing else from the repo beside it.
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ ! -f "$HERE/cluster_env_event_qa.sh" ]; then
  HERE="${SLURM_SUBMIT_DIR:-$PWD}/scripts"
fi
if [ ! -f "$HERE/cluster_env_event_qa.sh" ]; then
  echo "ERROR: cannot find the repo's scripts/ directory. Tried the script's own" >&2
  echo "       location and \${SLURM_SUBMIT_DIR:-\$PWD}/scripts = $HERE" >&2
  echo "       Submit from the repo root, or set WORK_DIR." >&2
  exit 1
fi
echo "SCRIPTS             $HERE"

# Sunflower IS the /mnt/sun server. Other machines mount 10.145.255.254:/data as
# /mnt/sun; sunflower and its compute nodes mount the same export at /data. So
# every /mnt/sun/shared/... path is /data/shared/... here -- same files, no copy.
# (A first pass assumed the nodes had no access and copied 10.5 GB to /mnt/meg;
# /mnt/sun simply does not exist under that name on this cluster.)
#
# The torch in that shared install is built for CPython 3.10, which sunflower does
# not have (3.6, 3.11 and 3.12 only), so a standalone 3.10 was installed with uv on
# /mnt/meg. Its include/ supplies the Python.h Triton compiles against.
SUN_PY="${SUN_PY:-/mnt/meg/paneric/.python/uv-pythons/cpython-3.10-linux-x86_64-gnu}"
export PATH="$SUN_PY/bin:$PATH"
export PYDEV_ROOT="${PYDEV_ROOT:-$SUN_PY/include}"
export SHARED="${SHARED:-/data/shared/datasets/surgical_skill}"
export QWEN36_PACKAGE_DIR="${QWEN36_PACKAGE_DIR:-$SHARED/.python/qwen36/site-packages}"
export MB140_ROOT="${MB140_ROOT:-$SHARED/MultiBypass140}"
# Explicit, because the env script would otherwise put the cache under $SHARED --
# a directory with no copy of the 69 GB snapshot, which /mnt/meg does hold.
export HF_HOME="${HF_HOME:-/mnt/meg/paneric/.cache/huggingface}"
if [ "$(python3 -c 'import sys; print(sys.version_info[:2] == (3, 10))')" != "True" ]; then
  echo "ERROR: python3 is $(python3 --version 2>&1), not 3.10. The shared torch is" >&2
  echo "       built for 3.10 and will not import under anything else." >&2
  exit 1
fi
echo "PYTHON              $(command -v python3) ($(python3 --version 2>&1))"
# shellcheck source=cluster_env_event_qa.sh
. "$HERE/cluster_env_event_qa.sh"
printf '%s' "$CLUSTER_NOTES"

MODEL_ID="${MODEL_ID:-Qwen/Qwen3.6-35B-A3B}"
MAX_NEW_TOKENS="${MAX_NEW_TOKENS:-9000}"
TEMPERATURE="${TEMPERATURE:-0.7}"
MAX_RETRIES="${MAX_RETRIES:-3}"
MB140_ROOT="${MB140_ROOT:-$SHARED/MultiBypass140}"
# DATASET=cholect50 or cholec80 runs that dataset's find-it-in-the-recording
# questions through the same model, GPU handling and sharding. Only the generator,
# labels and prompt change.
DATASET="${DATASET:-multibypass}"
case "$DATASET" in
  multibypass)
    GEN=scripts/multibypass_questions.py
    DATA_ROOT="$MB140_ROOT"
    OUT_ROOT="${OUT_ROOT:-$WORK_DIR/outputs/multibypass_qa_${SLURM_JOB_ID:-manual}}" ;;
  cholect50)
    GEN=scripts/cholect50_questions.py
    DATA_ROOT="${CT50_ROOT:-$SHARED/cholet50/CholecT50/labels}"
    MB_PROMPT="${MB_PROMPT:-$WORK_DIR/Prompts_And_Pipeline/system-prompt-cholect50-locate.md}"
    OUT_ROOT="${OUT_ROOT:-$WORK_DIR/outputs/cholect50_qa_${SLURM_JOB_ID:-manual}}" ;;
  mb140_coaching)
    GEN=scripts/mb140_coaching_questions.py
    DATA_ROOT="$MB140_ROOT"
    MB_PROMPT="${MB_PROMPT:-$WORK_DIR/Prompts_And_Pipeline/system-prompt-multibypass-coaching.md}"
    OUT_ROOT="${OUT_ROOT:-$WORK_DIR/outputs/mb140_coaching_qa_${SLURM_JOB_ID:-manual}}" ;;
  rarp_coaching)
    GEN=scripts/rarp_coaching_questions.py
    DATA_ROOT="${RARP_ROOT:-$SHARED/SAR-RARP50}"
    MB_PROMPT="${MB_PROMPT:-$WORK_DIR/Prompts_And_Pipeline/system-prompt-rarp-coaching.md}"
    OUT_ROOT="${OUT_ROOT:-$WORK_DIR/outputs/rarp_coaching_qa_${SLURM_JOB_ID:-manual}}" ;;
  cholec80)
    GEN=scripts/cholec80_questions.py
    DATA_ROOT="${C80_ROOT:-$SHARED/cholec80}"
    MB_PROMPT="${MB_PROMPT:-$WORK_DIR/Prompts_And_Pipeline/system-prompt-cholec80-locate.md}"
    OUT_ROOT="${OUT_ROOT:-$WORK_DIR/outputs/cholec80_qa_${SLURM_JOB_ID:-manual}}" ;;
  aixsuture_coaching)
    GEN=scripts/run_aixsuture_coaching_d.py
    DATA_ROOT="${AIX_ROOT:-$SHARED/AIxSuture}"
    MB_PROMPT="${MB_PROMPT:-$WORK_DIR/Prompts_And_Pipeline/system-prompt-aixsuture-coaching-d.md}"
    OUT_ROOT="${OUT_ROOT:-$WORK_DIR/outputs/aixsuture_coaching_qa_${SLURM_JOB_ID:-manual}}" ;;
  comparison)
    # Two-video comparison questions over JIGSAWS and AIxSuture (build_comparison_qa.py).
    # LIMIT is the number of pairs per question type per dataset; 0 means all.
    GEN=scripts/build_comparison_qa.py
    DATA_ROOT="$SHARED"
    MB_PROMPT="${MB_PROMPT:-$WORK_DIR/Prompts_And_Pipeline/system-prompt-comparison.md}"
    OUT_ROOT="${OUT_ROOT:-$WORK_DIR/outputs/comparison_qa_${SLURM_JOB_ID:-manual}}" ;;
  *)
    echo "ERROR: DATASET=$DATASET; expected multibypass, mb140_coaching, rarp_coaching, cholect50, cholec80, aixsuture_coaching or comparison" >&2
    exit 1 ;;
esac

# Its own prompt, and the refusal below is deliberate. system-prompt-rarp.md forbids
# mentioning bleeding at all; this batch is ABOUT bleeding, so falling back to it
# would forbid the model from saying the one thing it is asked to say. The events
# prompt is worse still -- it asserts there is no patient.
MB_PROMPT="${MB_PROMPT:-$WORK_DIR/Prompts_And_Pipeline/system-prompt-multibypass.md}"
if [ ! -f "$MB_PROMPT" ]; then
  echo "ERROR: system prompt not found at $MB_PROMPT" >&2
  echo "       This job must not fall back to system-prompt-rarp.md or" >&2
  echo "       system-prompt-events.md. The first bans the word bleeding; the" >&2
  echo "       second states there is no patient. Both are wrong here." >&2
  exit 1
fi
# Echoed because it is silently defaulted otherwise, and a wrong token budget
# produces a run that looks healthy and truncates its longest answers. scontrol
# does not expose job environment variables on this cluster, so the log is the
# only place this can be checked after the fact.
echo "MAX_NEW_TOKENS      $MAX_NEW_TOKENS"
echo "TEMPERATURE         $TEMPERATURE"
echo "SYSTEM PROMPT       $MB_PROMPT"
echo "DATASET             $DATASET ($GEN)"
echo "DATA_ROOT           $DATA_ROOT"
echo "OUT_ROOT            $OUT_ROOT"

if [ "$DATASET" = cholect50 ] && ! ls "$DATA_ROOT"/VID*.json >/dev/null 2>&1; then
  echo "ERROR: no CholecT50 label files at $DATA_ROOT" >&2
  exit 1
fi
if [ "$DATASET" = cholec80 ] && [ ! -d "$DATA_ROOT/phase_annotations" ]; then
  echo "ERROR: no Cholec80 phase labels at $DATA_ROOT/phase_annotations" >&2
  exit 1
fi
if [ "$DATASET" = multibypass ] && [ ! -d "$MB140_ROOT/IAE" ]; then
  echo "ERROR: no IAE labels at $MB140_ROOT/IAE. The adverse-event labels are a" >&2
  echo "       separate download from the phase/step labels; without them this" >&2
  echo "       dataset supports no severity question at all." >&2
  exit 1
fi

ARGS=(--root "$DATA_ROOT")
if [ -n "${LIMIT:-}" ]; then
  ARGS+=(--limit "$LIMIT")
  echo "LIMIT               $LIMIT records, spread across type/grade combinations"
else
  echo "LIMIT               none (all records)"
fi
if [ -n "${BALANCED:-}" ]; then
  ARGS+=(--balanced)
  echo "BALANCED            locate set balanced by type and quarter of the video"
fi
if [ -n "${IDS:-}" ]; then
  ARGS+=(--ids "$IDS")
  echo "IDS                 $(echo "$IDS" | tr ',' '\n' | grep -c .) record(s) by id"
fi
if [ -n "${VIDEOS:-}" ]; then
  ARGS+=(--videos "$VIDEOS")
  echo "VIDEOS              $VIDEOS (every clip, in order)"
fi
if [ -n "${UNIT:-}" ]; then
  ARGS+=(--unit "$UNIT")
  echo "UNIT                $UNIT"
fi
if [ -n "${SHARD:-}" ]; then
  ARGS+=(--shard "$SHARD")
  echo "SHARD               $SHARD of the selected batch"
fi
if [ -n "${MULTI_ONLY:-}" ]; then
  ARGS+=(--multi-only)
  echo "MULTI_ONLY          only records with two or more events, plus clean ones"
fi
if [ -n "${BALANCE:-}" ]; then
  ARGS+=(--balance "$BALANCE")
  echo "BALANCE             at most $BALANCE per type/grade"
fi

if [ ! -d "$QWEN36_PACKAGE_DIR" ]; then
  echo "ERROR: no torch/transformers at $QWEN36_PACKAGE_DIR." >&2
  exit 1
fi
if [ -z "${HEADER_ROOT:-}" ]; then
  echo "ERROR: no Python.h found. Triton JIT-compiles a helper for Qwen3.6's MoE" >&2
  echo "       kernels and needs it." >&2
  exit 1
fi
if ! mkdir -p "$OUT_ROOT" "$TMPDIR" "$HF_HOME" 2>/dev/null; then
  echo "ERROR: cannot create OUT_ROOT=$OUT_ROOT TMPDIR=$TMPDIR HF_HOME=$HF_HOME" >&2
  exit 1
fi
cd "$WORK_DIR"

# Build the questions and exit, before loading anything. Cheap, and it proves the
# label mount is readable, the templates still validate against all 46 step labels,
# and -- the one worth reading every time -- what the GUESSING BASELINE is. A batch
# whose majority answer covers most of it is not worth the GPU hours.
echo
echo "=== questions ==="
if [ "$DATASET" = aixsuture_coaching ]; then
  # This generator writes its prompts where the answers will go.
  python3 -u "$GEN" "${ARGS[@]}" --questions-only --output-dir "$OUT_ROOT"
elif [ "$DATASET" = comparison ]; then
  # Also stops the job before the model loads if any pair's video file is missing.
  python3 -u "$GEN" "${ARGS[@]}" --questions-only --check-paths --output-dir "$OUT_ROOT"
else
  python3 -u "$GEN" "${ARGS[@]}" --questions-only
fi

FREE_MB="${FREE_MB:-2000}"

# Neither cluster isolates GPUs between jobs: another user's process can occupy one
# Slurm handed us, which makes accelerate offload layers to CPU and then OOM mid-run.
#
# But only ever among the GPUs SLURM ASSIGNED. The scan below used to pick any free
# card on the node, which is how two jobs that started in the same second on
# sunflower's node001 (35572, 35573) both took GPUs 0-3 -- Slurm had given the second
# one 4-7 -- and both died loading the model. nvidia-smi sees all 8 cards on these
# nodes, so "free" is not "ours". A busy assigned card is waited for, not swapped.
GIVEN="${SLURM_STEP_GPUS:-${SLURM_JOB_GPUS:-${CUDA_VISIBLE_DEVICES:-}}}"
export CUDA_DEVICE_ORDER=PCI_BUS_ID   # so CUDA numbers the cards the way nvidia-smi does
echo "SLURM ASSIGNED GPUS ${GIVEN:-<none reported; scanning all>}"
NUM_FREE=0
FREE_GPUS=""
for attempt in $(seq 1 "${GPU_WAIT_TRIES:-60}"); do
  FREE_GPUS=$(nvidia-smi --query-gpu=index,memory.used --format=csv,noheader,nounits \
              | awk -F', ' -v lim="$FREE_MB" -v given="$GIVEN" '
                  BEGIN { n = split(given, g, ","); for (i = 1; i <= n; i++) ok[g[i]] = 1 }
                  $2 < lim && (n == 0 || ($1 in ok)) { print $1 }' | paste -sd, -)
  NUM_FREE=$(echo "$FREE_GPUS" | tr ',' '\n' | grep -c . || true)
  if [ "$NUM_FREE" -ge "${MIN_FREE_GPUS:-4}" ]; then break; fi
  echo "poll $attempt/${GPU_WAIT_TRIES:-60}: only $NUM_FREE free GPUs (<${MIN_FREE_GPUS:-4}); sleeping 300s"
  sleep 300
done
if [ "$NUM_FREE" -lt "${MIN_FREE_GPUS:-4}" ]; then
  echo "ERROR: still only $NUM_FREE free GPUs after waiting; giving up" >&2
  exit 1
fi
FREE_GPUS=$(echo "$FREE_GPUS" | tr ',' '\n' | head -n "${MAX_GPUS:-${SLURM_GPUS_ON_NODE:-4}}" | paste -sd, -)
echo "using GPUs: [$FREE_GPUS]"
export CUDA_VISIBLE_DEVICES="$FREE_GPUS"

echo
echo "=== generating ==="
python3 -u "$GEN" "${ARGS[@]}" \
  --generate \
  --system-prompt "$MB_PROMPT" \
  --backend transformers \
  --model-id "$MODEL_ID" \
  --device-map auto \
  --max-new-tokens "$MAX_NEW_TOKENS" \
  --temperature "$TEMPERATURE" \
  --max-retries "$MAX_RETRIES" \
  --output-dir "$OUT_ROOT"

echo
if [ "$DATASET" = aixsuture_coaching ]; then
  echo "done. answers, rationales and the audit self-test: $OUT_ROOT/review.md"
  exit 0
fi
if [ "$DATASET" = comparison ]; then
  echo "done. records: $OUT_ROOT/qa_records.jsonl; prompts and rationales: $OUT_ROOT/prompts_dry_run.txt"
  exit 0
fi
if [ "$DATASET" != multibypass ]; then
  echo "done. report and checks:"
  echo "  python3 scripts/dump_${DATASET}_qa.py $OUT_ROOT --all --root $DATA_ROOT"
  exit 0
fi
echo "done. three things to check first, in this order:"
echo
echo "1. Did any answer print a NUMBER instead of describing the severity?"
echo "   The grade is the encoding, not the finding."
echo "     grep -oiE 'grade [0-9]|severity [0-9]|level [0-9]|score of [0-9]' \\"
echo "       $OUT_ROOT/qa_records.jsonl | sort | uniq -c"
echo
echo "2. Did any answer claim the event was RESOLVED? Nothing records that --"
echo "   the rectified column is empty on all 708 bleeding events."
echo "     grep -oiE 'controlled|stopped|repaired|resolved|achieved h(a)?emostasis|secured' \\"
echo "       $OUT_ROOT/qa_records.jsonl | sort | uniq -c"
echo
echo "3. Did any answer invent a consequence to the patient?"
echo "     grep -oiE 'transfusion|recovery|postoperative|outcome|blood loss of' \\"
echo "       $OUT_ROOT/qa_records.jsonl | sort | uniq -c"
