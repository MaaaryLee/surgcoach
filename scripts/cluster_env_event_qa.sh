# Sourced by preflight_event_qa.sbatch and run_event_qa_jigsaws.sbatch.
#
# The two clusters this project uses share a dataset mount and a prebuilt
# site-packages directory but differ in three ways that have each cost a failed
# job: where the extracted Python headers live, whether the HF cache is
# per-user, and whether WORK_DIR is the submit directory or a fixed absolute
# path. Detecting those beats maintaining a near-duplicate script per cluster,
# where a fix lands in one copy and not the other.
#
# Every value stays overridable, so an unforeseen third cluster needs env vars
# rather than an edit:
#
#   WORK_DIR=/home/$USER/annotation_qa sbatch scripts/preflight_event_qa.sbatch
#
# Sets: WORK_DIR SHARED JIGSAWS_ROOT QWEN36_PACKAGE_DIR SYSTEM_PROMPT
#       PYTHONPATH HF_HOME TMPDIR CPATH, and CLUSTER_NOTES (lines to print).

CLUSTER_NOTES=""
note() { CLUSTER_NOTES="${CLUSTER_NOTES}${1}"$'\n'; }

# SLURM_SUBMIT_DIR when submitted, $PWD when run by hand. On the cluster whose
# repo sits at a fixed absolute path, pass WORK_DIR explicitly.
WORK_DIR="${WORK_DIR:-${SLURM_SUBMIT_DIR:-$PWD}}"
WORK_DIR="$(cd "$WORK_DIR" 2>/dev/null && pwd || echo "$WORK_DIR")"
note "WORK_DIR            $WORK_DIR"

SHARED="${SHARED:-/mnt/sun/shared/datasets/surgical_skill}"
JIGSAWS_ROOT="${JIGSAWS_ROOT:-$SHARED/JIGSAWS}"
QWEN36_PACKAGE_DIR="${QWEN36_PACKAGE_DIR:-$SHARED/.python/qwen36/site-packages}"
note "JIGSAWS_ROOT        $JIGSAWS_ROOT"
note "QWEN36_PACKAGE_DIR  $QWEN36_PACKAGE_DIR"

# The prompt sits under Prompts_And_Pipeline/ in the repo, but one cluster's work
# dir holds the prompts flat at the top level, copied in rather than cloned.
if [ -z "${SYSTEM_PROMPT:-}" ]; then
  for cand in "$WORK_DIR/Prompts_And_Pipeline/system-prompt-events.md" \
              "$WORK_DIR/system-prompt-events.md"; do
    if [ -f "$cand" ]; then SYSTEM_PROMPT="$cand"; break; fi
  done
fi
note "SYSTEM_PROMPT       ${SYSTEM_PROMPT:-<not found>}"

export PYTHONPATH="$QWEN36_PACKAGE_DIR${PYTHONPATH:+:$PYTHONPATH}"

# Triton (inside Qwen3.6's MoE code) JIT-compiles a C helper and needs Python.h,
# which neither cluster provides system-wide. Both extracted it without root, to
# different places. Probe for the directory that actually contains python3.10/
# rather than assuming either.
#
#   cd <somewhere writable> && mkdir -p pydev && cd pydev \
#     && apt download libpython3.10-dev && dpkg -x libpython3.10-dev*.deb .
HEADER_ROOT=""
for cand in "${PYDEV_ROOT:-}" \
            "$SHARED/.tmp/python_headers/libroot/usr/include" \
            "$(dirname "$WORK_DIR")/pydev/usr/include" \
            "$HOME/pydev/usr/include"; do
  if [ -n "$cand" ] && [ -d "$cand/python3.10" ]; then HEADER_ROOT="$cand"; break; fi
done
if [ -n "$HEADER_ROOT" ]; then
  export CPATH="$HEADER_ROOT/python3.10:$HEADER_ROOT/x86_64-linux-gnu/python3.10:$HEADER_ROOT${CPATH:+:$CPATH}"
fi
note "PYTHON HEADERS      ${HEADER_ROOT:-<not found>}"

# A name for this user, for per-user cache and scratch paths. $USER is unset in a
# batch step and `whoami` fails outright on these compute nodes -- they cannot
# resolve the UID against any name service, so it returns empty. An empty name
# silently built ".../huggingface/" with nothing on the end, so fall back to the
# numeric UID, which always resolves.
WHO="${USER:-$(id -un 2>/dev/null || true)}"
WHO="${WHO:-uid$(id -u)}"
note "USER                $WHO"

# Per-user, because the HF cache is on a shared mount and two users writing the
# same snapshot directory is how a half-downloaded model gets read as complete.
# Falls back beside the work dir if the shared cache is not writable.
#
# Watch this line. The 35B snapshot is ~69 GB, so an HF_HOME that does not
# already hold it means downloading it before generation starts.
# Also re-probed when already set, not just when empty. Every variable here is
# written ${VAR:-default} and therefore inherits whatever the submitting shell had,
# and --export=ALL carries that into the job -- so a value that was fine in a login
# shell last week arrives in a job on a mount that has since gone read-only.
if [ -z "${HF_HOME:-}" ] || ! mkdir -p "$HF_HOME" 2>/dev/null; then
  cand="$SHARED/.cache/huggingface/$WHO"
  if mkdir -p "$cand" 2>/dev/null; then HF_HOME="$cand"
  else HF_HOME="$(dirname "$WORK_DIR")/.cache/huggingface"; fi
fi
export HF_HOME

# SLURM presets TMPDIR to node-local /tmp, which is correct for scratch and faster
# than the shared mount, so a value already set is kept -- but only if it is
# writable. Job 30471 died because it was not: a stale shared path leaked in from a
# login shell that had sourced this file, the shared mount had since become
# read-only, and the four cache directories below inherited it. The mkdir at the
# bottom of this file swallows its own failure with `|| true`, so the first sign was
# transformers raising Errno 13 -- after the question builder had already run and
# printed a page of healthy-looking setup.
if [ -z "${TMPDIR:-}" ] || ! mkdir -p "$TMPDIR" 2>/dev/null; then
  for cand in "$SHARED/.tmp/event_qa_$WHO" "/tmp/event_qa_$WHO"; do
    if mkdir -p "$cand" 2>/dev/null; then TMPDIR="$cand"; break; fi
  done
fi
export TMPDIR
note "HF_HOME             $HF_HOME"
note "TMPDIR              $TMPDIR"
if [ -d "$HF_HOME/hub" ] || [ -d "$HF_HOME/models--Qwen--Qwen3.6-35B-A3B" ]; then
  note "HF_HOME state       has a hub/ cache"
else
  note "HF_HOME state       EMPTY -- expect a ~69 GB download before generation"
fi

export PYTORCH_CUDA_ALLOC_CONF="${PYTORCH_CUDA_ALLOC_CONF:-expandable_segments:True}"
export PYTHONFAULTHANDLER=1

# Every cache that otherwise defaults into $HOME, redirected to node-local scratch.
# $HOME is not writable from the compute nodes here, and the failure is thoroughly
# disguised: Triton wants ~/.triton, load_text_model tries three AutoModel classes in
# turn, each raises "[Errno 13] Permission denied: '/home/paneric'", and the error
# surfaces as "Could not load model with any AutoModel class" -- which reads like an
# architecture problem, not a filesystem one. Job 28599 died that way after having
# parsed 4,159 labels and verified alignment.
#
# Node-local rather than the shared mount on purpose: these are compile caches, they
# are hot during the run and worthless afterwards, and a shared filesystem makes
# Triton's many small writes slow.
# Inherit an already-set value only when it is usable. These are the four that
# carried the dead path into job 30471: TMPDIR itself was corrected by slurmstepd,
# which reset it to /tmp, but the caches derived from it were not, because each had
# its own leaked value and ${VAR:-...} never looks at it again.
usable_dir() {  # already-set value, default
  if [ -n "$1" ] && mkdir -p "$1" 2>/dev/null; then printf '%s' "$1"; return; fi
  mkdir -p "$2" 2>/dev/null || true
  printf '%s' "$2"
}
export XDG_CACHE_HOME="$(usable_dir "${XDG_CACHE_HOME:-}" "$TMPDIR/xdg_cache")"
export TRITON_CACHE_DIR="$(usable_dir "${TRITON_CACHE_DIR:-}" "$TMPDIR/triton")"
export TORCHINDUCTOR_CACHE_DIR="$(usable_dir "${TORCHINDUCTOR_CACHE_DIR:-}" "$TMPDIR/inductor")"
export TORCH_HOME="$(usable_dir "${TORCH_HOME:-}" "$TMPDIR/torch")"
export TRANSFORMERS_CACHE="${TRANSFORMERS_CACHE:-$HF_HOME/hub}"
note "CACHES              $TMPDIR (triton, inductor, torch, xdg)"

# Last resort for libraries that read $HOME directly rather than an XDG variable.
# Only when it is genuinely unwritable, so an interactive run keeps its real home.
if ! touch "$HOME/.write_test" 2>/dev/null; then
  export HOME="$TMPDIR/home"
  mkdir -p "$HOME" 2>/dev/null || true
  note "HOME                $HOME  (real \$HOME is not writable from this node)"
else
  rm -f "$HOME/.write_test"
fi
