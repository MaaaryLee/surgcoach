#!/usr/bin/env bash
#SBATCH --job-name=mb140-qa
#SBATCH --partition=a6000
#SBATCH --gres=gpu:4
#SBATCH --cpus-per-task=8
#SBATCH --mem=160G
#SBATCH --time=8:00:00
#SBATCH --output=mb140-qa-%j.out
#SBATCH --error=mb140-qa-%j.err

# Severity questions over MultiBypass140, from its intraoperative adverse event labels.
#
#   sbatch scripts/run_multibypass_qa.sbatch              # all 472 records
#   LIMIT=20 sbatch scripts/run_multibypass_qa.sbatch     # a sample across grades
#   BALANCE=50 sbatch scripts/run_multibypass_qa.sbatch   # cap per type/grade
#
# Splitting one batch across several short jobs, which is how to get past a busy
# queue -- Slurm will backfill a 2h job into a gap it will not give an 8h one:
#   for i in 1 2 3 4; do
#     LIMIT=80 SHARD=$i/4 sbatch --time=2:00:00 scripts/run_multibypass_qa.sbatch
#   done
# Every shard makes the same selection and takes every nth record of it, so the
# four output directories reassemble into exactly the batch one job would give.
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
# shellcheck source=cluster_env_event_qa.sh
. "$HERE/cluster_env_event_qa.sh"
printf '%s' "$CLUSTER_NOTES"

MODEL_ID="${MODEL_ID:-Qwen/Qwen3.6-35B-A3B}"
MAX_NEW_TOKENS="${MAX_NEW_TOKENS:-9000}"
TEMPERATURE="${TEMPERATURE:-0.7}"
MAX_RETRIES="${MAX_RETRIES:-3}"
MB140_ROOT="${MB140_ROOT:-/mnt/sun/shared/datasets/surgical_skill/MultiBypass140}"
OUT_ROOT="${OUT_ROOT:-$WORK_DIR/outputs/multibypass_qa_${SLURM_JOB_ID:-manual}}"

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
echo "MB140_ROOT          $MB140_ROOT"
echo "OUT_ROOT            $OUT_ROOT"

if [ ! -d "$MB140_ROOT/IAE" ]; then
  echo "ERROR: no IAE labels at $MB140_ROOT/IAE. The adverse-event labels are a" >&2
  echo "       separate download from the phase/step labels; without them this" >&2
  echo "       dataset supports no severity question at all." >&2
  exit 1
fi

ARGS=(--root "$MB140_ROOT")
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
python3 -u scripts/multibypass_questions.py "${ARGS[@]}" --questions-only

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
  if [ "$NUM_FREE" -ge "${MIN_FREE_GPUS:-3}" ]; then break; fi
  echo "poll $attempt/${GPU_WAIT_TRIES:-60}: only $NUM_FREE free GPUs (<${MIN_FREE_GPUS:-3}); sleeping 300s"
  sleep 300
done
if [ "$NUM_FREE" -lt "${MIN_FREE_GPUS:-3}" ]; then
  echo "ERROR: still only $NUM_FREE free GPUs after waiting; giving up" >&2
  exit 1
fi
FREE_GPUS=$(echo "$FREE_GPUS" | tr ',' '\n' | head -n "${MAX_GPUS:-${SLURM_GPUS_ON_NODE:-4}}" | paste -sd, -)
echo "using GPUs: [$FREE_GPUS]"
export CUDA_VISIBLE_DEVICES="$FREE_GPUS"

echo
echo "=== generating ==="
python3 -u scripts/multibypass_questions.py "${ARGS[@]}" \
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
