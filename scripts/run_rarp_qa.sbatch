#!/usr/bin/env bash
#SBATCH --job-name=rarp-qa
#SBATCH --partition=a6000
#SBATCH --gres=gpu:4
#SBATCH --cpus-per-task=8
#SBATCH --mem=160G
#SBATCH --time=8:00:00
#SBATCH --output=rarp-qa-%j.out
#SBATCH --error=rarp-qa-%j.err

# Locate questions over SAR-RARP50, from SEDMamba's frame-level error labels.
#
# The counterpart of run_event_qa_jigsaws.sbatch, and much shorter because this
# dataset has no tasks to loop over and no kinematics to validate: one action
# transcription and one binary error file per video, joined by frame index.
#
#   sbatch scripts/run_rarp_qa.sbatch                  # all 183 records
#   LIMIT=9 sbatch scripts/run_rarp_qa.sbatch          # a sample across videos
#
# This file exists because the same run was submitted three times with
# `sbatch --wrap` and failed three times on the wrapper rather than the work.
# --wrap bodies execute under /bin/sh, which on this cluster is dash, where
# `source` does not exist -- job 30477 died on "source: not found" after four
# seconds. cluster_env_event_qa.sh also uses $'\n', so `.` instead of `source`
# would not have saved it either: the env file needs bash. A real script with a
# bash shebang has neither problem, and gets the log paths above for free.
#
# Pass variables as an environment prefix, NOT through --export -- sbatch's
# --export list is comma separated, so --export=ALL,LIMIT=9 works but anything
# containing a comma silently truncates. See the longer note in the JIGSAWS job.

set -euo pipefail

# Slurm runs a COPY of this script from its own spool directory, so ${BASH_SOURCE[0]}
# points at /var/lib/slurm/slurmd/jobNNNNN/ with nothing else from the repo beside it.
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
# Sampling rather than greedy, for the reason given in the JIGSAWS job: records
# built from one video share an underlying comparison, and greedy decoding was
# observed converging on near-identical phrasing across them.
TEMPERATURE="${TEMPERATURE:-0.7}"
MAX_RETRIES="${MAX_RETRIES:-3}"
OUT_ROOT="${OUT_ROOT:-$WORK_DIR/outputs/rarp_qa_${SLURM_JOB_ID:-manual}}"

# Its own prompt, not system-prompt-events.md. These are real prostatectomies, so
# the events prompt's blanket ban on mentioning patients, anatomy and bleeding --
# written on the explicit grounds that there is no patient -- inverts here.
RARP_PROMPT="${RARP_PROMPT:-$WORK_DIR/Prompts_And_Pipeline/system-prompt-rarp.md}"
if [ ! -f "$RARP_PROMPT" ]; then
  echo "ERROR: system prompt not found at $RARP_PROMPT" >&2
  echo "       This job must not fall back to system-prompt-events.md; that file" >&2
  echo "       forbids naming anatomy on the grounds that there is no patient." >&2
  exit 1
fi
echo "SYSTEM PROMPT       $RARP_PROMPT"
echo "OUT_ROOT            $OUT_ROOT"

# Fail before the model load if either source is missing. rarp_questions.py resolves
# both itself, but it does so after importing torch, so a missing mount otherwise
# costs a model load first.
LIMIT_ARGS=()
if [ -n "${LIMIT:-}" ]; then
  LIMIT_ARGS=(--limit "$LIMIT")
  echo "LIMIT               $LIMIT records, sampled across videos and the fault/clean split"
else
  echo "LIMIT               none (all records)"
fi
ROOT_ARGS=()
if [ -n "${RARP_ROOT:-}" ]; then ROOT_ARGS+=(--rarp-root "$RARP_ROOT"); fi
if [ -n "${ERROR_ROOT:-}" ]; then ROOT_ARGS+=(--error-root "$ERROR_ROOT"); fi

if [ ! -d "$QWEN36_PACKAGE_DIR" ]; then
  echo "ERROR: no torch/transformers at $QWEN36_PACKAGE_DIR." >&2
  exit 1
fi
if [ -z "${HEADER_ROOT:-}" ]; then
  echo "ERROR: no Python.h found. Triton JIT-compiles a helper for Qwen3.6's MoE" >&2
  echo "       kernels and needs it. Extract a copy without root:" >&2
  echo "         mkdir -p \$HOME/pydev && cd \$HOME/pydev \\" >&2
  echo "           && apt download libpython3.10-dev && dpkg -x libpython3.10-dev*.deb ." >&2
  exit 1
fi
if ! mkdir -p "$OUT_ROOT" "$TMPDIR" "$HF_HOME" 2>/dev/null; then
  echo "ERROR: cannot create OUT_ROOT=$OUT_ROOT TMPDIR=$TMPDIR HF_HOME=$HF_HOME" >&2
  exit 1
fi
cd "$WORK_DIR"

# Print the questions and exit, without loading anything. Cheap enough to be worth
# doing unconditionally: it proves both mounts are readable and both label sources
# parse, and it puts the exact question text in the log beside the answers, which is
# what review reads. Job 30471 got this far before dying on the model load.
echo
echo "=== questions ==="
python3 -u scripts/rarp_questions.py \
  ${ROOT_ARGS[@]+"${ROOT_ARGS[@]}"} \
  ${LIMIT_ARGS[@]+"${LIMIT_ARGS[@]}"} \
  --questions-only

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

# Neither cluster isolates GPUs between jobs: another user's process can occupy one
# Slurm handed us, which makes accelerate offload layers to CPU and then OOM mid-run.
# Pin to GPUs that are actually free, waiting rather than dying if too few are.
NUM_FREE=0
FREE_GPUS=""
for attempt in $(seq 1 "${GPU_WAIT_TRIES:-60}"); do
  FREE_GPUS=$(nvidia-smi --query-gpu=index,memory.used --format=csv,noheader,nounits \
              | awk -F', ' -v lim="$FREE_MB" '$2 < lim {print $1}' | paste -sd, -)
  NUM_FREE=$(echo "$FREE_GPUS" | tr ',' '\n' | grep -c . || true)
  if [ "$NUM_FREE" -ge "${MIN_FREE_GPUS:-3}" ]; then break; fi
  echo "poll $attempt/${GPU_WAIT_TRIES:-60}: only $NUM_FREE free GPUs (<${MIN_FREE_GPUS:-3}); sleeping 300s"
  sleep 300
done
if [ "$NUM_FREE" -lt "${MIN_FREE_GPUS:-3}" ]; then
  echo "ERROR: still only $NUM_FREE free GPUs after waiting; giving up" >&2
  exit 1
fi
# Capped at what Slurm actually allocated. With a hardcoded 8, a job requesting
# --gres=gpu:4 that found 8 free pinned all 8 -- Slurm still believes 4 are
# available and hands them to someone else, who then hits the very failure the
# poll loop above exists to avoid.
FREE_GPUS=$(echo "$FREE_GPUS" | tr ',' '\n' | head -n "${MAX_GPUS:-${SLURM_GPUS_ON_NODE:-4}}" | paste -sd, -)
echo "using GPUs: [$FREE_GPUS]"
export CUDA_VISIBLE_DEVICES="$FREE_GPUS"

echo
echo "=== generating ==="
python3 -u scripts/rarp_questions.py \
  ${ROOT_ARGS[@]+"${ROOT_ARGS[@]}"} \
  ${LIMIT_ARGS[@]+"${LIMIT_ARGS[@]}"} \
  --generate \
  --system-prompt "$RARP_PROMPT" \
  --backend transformers \
  --model-id "$MODEL_ID" \
  --device-map auto \
  --max-new-tokens "$MAX_NEW_TOKENS" \
  --temperature "$TEMPERATURE" \
  --max-retries "$MAX_RETRIES" \
  --output-dir "$OUT_ROOT"

echo
echo "done. the first thing to check is whether any answer names a KIND of error:"
echo "  the labels are binary, so \"the needle was mishandled\" is invented."
echo "  grep -oiE 'needle handling|tissue handling|suture handling|instrument|mishandl|out of view' \\"
echo "    $OUT_ROOT/qa_records.jsonl | sort | uniq -c"
