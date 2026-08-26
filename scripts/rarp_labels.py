#!/usr/bin/env python3
"""Per-instance error verdicts for SAR-RARP50, from SEDMamba's frame labels.

The counterpart of error_labels.py, which does the same job for JIGSAWS against the
UVA-DSA annotations. Same output shape, so build_localization_questions() can consume
either: (video, action, occurrence index, went wrong or not).

Two sources, joined by frame index:

  SAR-RARP50 action_continuous.txt   start_frame,end_frame,action_id -- the same
                                     shape as a JIGSAWS gesture transcription, and
                                     actions recur within a video, which is what
                                     "which occurrence went wrong" ranges over.
  SEDMamba error_GT                  one binary label per sampled frame, 0 normal
                                     and 1 error, at 5 Hz on 60 fps video so every
                                     12th frame. Exhaustively scored, which is the
                                     property that makes a negative record possible
                                     at all -- "nothing went wrong here" is a fact
                                     in the data rather than missing data.

    python3 scripts/rarp_labels.py --summary
    python3 scripts/rarp_labels.py --check-alignment
"""
from __future__ import annotations

import argparse
import pickle
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

# From SAR-RARP50/README.md, section "Action Recognition dictionary". Names rather
# than integers because the question templates interpolate them directly, and "the
# trainee was 3" is not a question.
#
# MIND THE OFF-BY-ONE. The README table is 1-indexed (1 = Other, 2 = Picking-up the
# needle) and action_continuous.txt is 0-indexed -- the ids in the files run 0 to 7.
# The table below is the README shifted down by one, which is correct, and it is the
# obvious thing to get wrong when someone re-derives this. Verified two ways: against
# the README, and against the id distribution, where 2, 3 and 4 occur 580, 542 and 526
# times. Those are positioning, pushing and pulling -- the three steps every stitch
# performs exactly once each -- so near-equal counts are what the mapping predicts and
# would be a strange coincidence under any permutation of it.
#
# Nothing in either dataset carries these strings. The mapping lives only here, and a
# wrong entry would name the wrong action in every question while leaving the frame
# alignment, the error verdicts and every automated check untouched. It is the one
# claim in the chain with no cross-check in the data.
#
# Class 7 is "Returning/dropping the needle" in the README, shortened here because a
# question reading "the surgeon was returning/dropping the needle" is unanswerable.
# The two are not the same event and the labels do not distinguish them, so an
# occurrence that was a drop is described as a return.
#
# Note how close these are to the JIGSAWS gestures -- "pushing the needle through the
# tissue" is G3 word for word. The templates need no rewording, only a different
# label table.
ACTIONS = {
    0: "other",
    1: "picking up the needle",
    2: "positioning the needle tip",
    3: "pushing the needle through the tissue",
    4: "pulling the needle out of the tissue",
    5: "tying a knot",
    6: "cutting the suture",
    7: "returning the needle",
}

# Action 0 is a catch-all for everything that is not one of the seven named actions.
# Asking "how did the OTHER go" is not a question, and a span that means "none of the
# above" cannot carry a meaningful verdict, so it is excluded the way Out of View is
# excluded from the JIGSAWS labels -- by decision, not omission.
EXCLUDED_ACTIONS = (0,)

# How much of the shorter of the two frame ranges -- the action transcription's and the
# error file's -- must be shared before the pair is trusted. A correctly matched pair
# overlaps almost completely; video_41's samples run 0 to 14268 against actions over
# the same stretch. Anything far below 1.0 means the two files describe different
# stretches of video, and including such a pair produces errors attached to the wrong
# moment while every per-instance coverage check still passes.
SPAN_OVERLAP_MIN = 0.9

RARP_ROOT_CANDIDATES = (
    "/mnt/sun/shared/datasets/surgical_skill/SAR-RARP50",
    "outputs/datasets/SAR-RARP50",
)
ERROR_ROOT_CANDIDATES = (
    "/mnt/sun/shared/datasets/surgical_skill/SEDMamba_Error/data",
    "outputs/datasets/sedmamba_error/data",
)


def resolve(candidates: tuple[str, ...], explicit: str | None = None) -> Path | None:
    if explicit:
        return Path(explicit)
    for c in candidates:
        if Path(c).is_dir():
            return Path(c)
    return None


def _pad(stem: str) -> str | None:
    """video_1 -> video_01, for the padding mismatch between the two sources."""
    if "_" not in stem:
        return None
    head, _, tail = stem.rpartition("_")
    return f"{head}_{int(tail):02d}" if tail.isdigit() else None


def read_action_segments(video_dir: Path) -> list[tuple[int, int, int]]:
    """[(start_frame, end_frame, action_id)] in file order, which is time order."""
    f = video_dir / "action_continuous.txt"
    if not f.exists():
        return []
    out = []
    for line in f.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        s, e, a = line.split(",")
        out.append((int(s), int(e), int(a)))
    return out


def read_error_samples(pkl: Path) -> dict[int, int]:
    """{frame_index: 0 or 1}, from image_name and error_GT."""
    with pkl.open("rb") as fh:
        d = pickle.load(fh)
    frames = [int(str(n).split(".")[0]) for n in d["image_name"]]
    return {f: int(v) for f, v in zip(frames, d["error_GT"])}


def error_intervals(samples: dict[int, int]) -> list[tuple[int, int, int]]:
    """Contiguous runs of error samples, as (first_frame, last_frame, n_samples).

    Reconstructed rather than treating each flagged frame independently, and the
    reason is the annotation's own structure: the authors marked "the start and end
    of every error instance", so the ground truth is intervals. We see it sampled at
    5 Hz, so a real error of any duration produces a run of consecutive flags.

    This matters for assignment. Counting an instance faulty because ANY frame inside
    it is flagged double-counts every error that straddles a boundary -- on video_41
    that produced three instances called faulty on the strength of one sample in
    several hundred, which is an error beginning at the end of one action and
    continuing into the next, charged to both. Reconstructing the interval and giving
    it a single owner is what the JIGSAWS labels do by construction: one recorded
    error, one occurrence that owns it.
    """
    order = sorted(samples)
    out: list[tuple[int, int, int]] = []
    run_start = run_end = None
    n = 0
    for f in order:
        if samples[f]:
            if run_start is None:
                run_start, n = f, 0
            run_end, n = f, n + 1
        elif run_start is not None:
            out.append((run_start, run_end, n))
            run_start = run_end = None
    if run_start is not None:
        out.append((run_start, run_end, n))
    return out


def instances_for_video(video_dir: Path, pkl: Path) -> list[dict[str, Any]]:
    """One row per action instance, with the errors assigned to it.

    An instance is skipped only when no error sample falls inside it -- without
    coverage there is no defensible verdict, the same rule that drops a JIGSAWS
    gesture unless every occurrence carries a label.
    """
    segs = read_action_segments(video_dir)
    samples = read_error_samples(pkl)
    if not segs or not samples:
        return []
    intervals = error_intervals(samples)

    # Each interval goes to the instance holding the most of it. Ties go to the
    # earlier instance, which only matters for an interval split exactly evenly.
    owner: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
    for iv in intervals:
        s, e, _ = iv
        best_i, best_overlap = None, 0
        for i, (ss, se, _a) in enumerate(segs):
            ov = min(e, se) - max(s, ss) + 1
            if ov > best_overlap:
                best_i, best_overlap = i, ov
        if best_i is not None:
            owner[best_i].append(iv)

    occ: Counter = Counter()
    rows = []
    for i, (s, e, a) in enumerate(segs):
        occ[a] += 1
        inside = [f for f in samples if s <= f <= e]
        rows.append({
            # Recorded so the two ways of judging an instance faulty can be compared
            # honestly rather than asserted. any_flagged is the permissive reading --
            # any error sample inside the span -- and is_error is interval ownership.
            "any_flagged": any(samples[f] for f in inside),
            "video": video_dir.name,
            "action": a,
            "action_name": ACTIONS.get(a, str(a)),
            "occurrence": occ[a],
            "start_frame": s,
            "end_frame": e,
            "samples": len(inside),
            "covered": bool(inside),
            "errors": owner.get(i, []),
            "is_error": bool(owner.get(i)),
            "error_frames": sum(n for *_, n in owner.get(i, [])),
        })
    return rows


def load_all(rarp_root: Path, error_root: Path) -> list[dict[str, Any]]:
    """Every instance across every video that has both sources.

    Four operations are split into two parts. SAR-RARP50/README.md: "Videos 11, 15, 17
    and 29, are split into two parts and annotated as video_xx_1 and video_xx_2."

    These were skipped at first, on the grounds that it was not knowable whether part
    two's frame indices continued from part one or restarted -- and guessing wrong
    attaches errors to the wrong moment, the one failure that yields a batch looking
    healthy and wrong throughout. It IS knowable: each part is its own directory with
    its own action_continuous.txt, and part two starts at frame 00000 while part one
    ends at 14210. Independent numbering, so video_11_1.pkl pairs with the video_11_1
    directory and needs no offset. The skip cost six videos for nothing.

    So part files are matched like any other, by directory name, and the guard against
    the failure above is now a measurement rather than a refusal: SPAN_OVERLAP_MIN
    below rejects any pairing whose frame ranges do not substantially coincide.

    video_29 remains unmatched and is a different shape: the error file is unsplit
    (video_29.pkl) while the dataset splits the video, so one file covers two
    directories and which part -- or whether it is the concatenation -- is not
    established. One video, left out until someone checks.
    """
    pkls = sorted(error_root.rglob("*.pkl"))
    rows, suspect, missing = [], [], []
    for p in pkls:
        stem = p.stem
        # The two sources disagree on zero-padding: error files are video_1.pkl
        # through video_9.pkl while the video directories are video_01 to video_09.
        # Matching on the literal stem silently dropped ten videos and reported them
        # as missing data, which is the worst kind of bug -- it looked like the
        # dataset's fault.
        vd = None
        for cand in (stem, _pad(stem)):
            if cand and (rarp_root / cand / "action_continuous.txt").exists():
                vd = rarp_root / cand
                break
        if vd is None:
            missing.append(stem)
            continue
        # Do the two sources describe the same stretch of video? `covered` catches a
        # gross mismatch per instance, but an offset of a few hundred frames leaves
        # every instance covered and every verdict wrong, which is exactly the failure
        # the old blanket skip was avoiding. Compare the ranges before trusting a pair.
        segs = read_action_segments(vd)
        samples = read_error_samples(p)
        if segs and samples:
            a0, a1 = min(s for s, _e, _a in segs), max(e for _s, e, _a in segs)
            f0, f1 = min(samples), max(samples)
            overlap = min(a1, f1) - max(a0, f0)
            span = min(a1 - a0, f1 - f0)
            if span <= 0 or overlap / span < SPAN_OVERLAP_MIN:
                suspect.append(f"{p.name} (actions {a0}-{a1}, samples {f0}-{f1})")
                continue
        rows += instances_for_video(vd, p)
    if suspect:
        print(f"  !! {len(suspect)} error files skipped -- frame ranges do not match "
              f"the video's actions:\n     "
              + "\n     ".join(sorted(suspect)[:6])
              + (" ..." if len(suspect) > 6 else ""), file=sys.stderr)
    if missing:
        print(f"  !! {len(missing)} error files with no matching video directory: "
              f"{', '.join(sorted(missing)[:6])}", file=sys.stderr)
    return rows


def usable(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Instances a question may be built from."""
    return [r for r in rows
            if r["covered"] and r["action"] not in EXCLUDED_ACTIONS]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rarp-root", default=None)
    ap.add_argument("--error-root", default=None)
    ap.add_argument("--summary", action="store_true")
    ap.add_argument("--check-alignment", action="store_true")
    ap.add_argument("--compare-thresholds", action="store_true",
                    help="what the fault rate would be under 'any flagged frame' "
                         "against interval assignment, which is the design choice "
                         "JIGSAWS never had to make")
    args = ap.parse_args()

    rarp = resolve(RARP_ROOT_CANDIDATES, args.rarp_root)
    err = resolve(ERROR_ROOT_CANDIDATES, args.error_root)
    if not rarp or not err:
        raise SystemExit(f"missing data. rarp={rarp} error={err}")
    print(f"SAR-RARP50: {rarp}")
    print(f"error labels: {err}")

    rows = load_all(rarp, err)
    use = usable(rows)
    print(f"\n{len({r['video'] for r in rows})} videos, {len(rows)} action instances, "
          f"{len(use)} usable after excluding "
          f"{', '.join(ACTIONS[a] for a in EXCLUDED_ACTIONS)} and uncovered spans")

    if args.check_alignment:
        bad = [r for r in rows if not r["covered"]]
        print(f"\ninstances with no error-sample coverage: {len(bad)}")
        for r in bad[:8]:
            print(f"  {r['video']} {r['action_name']} occ {r['occurrence']} "
                  f"frames {r['start_frame']}-{r['end_frame']}")
        stray = sum(1 for r in rows if r["end_frame"] < r["start_frame"])
        print(f"instances with end before start: {stray}")

    if args.summary:
        f = sum(1 for r in use if r["is_error"])
        print(f"\nfault {f} / clean {len(use) - f}   "
              f"({(len(use)-f)/max(len(use),1):.0%} negatives)")
        print("\nper action:")
        by = defaultdict(lambda: [0, 0])
        for r in use:
            by[r["action_name"]][0 if r["is_error"] else 1] += 1
        for name, (nf, nc) in sorted(by.items(), key=lambda kv: -(kv[1][0]+kv[1][1])):
            print(f"  {name:38s} {nf+nc:4d} instances   {nf:4d} fault  {nc:4d} clean")
        rep = Counter()
        for r in use:
            rep[(r["video"], r["action_name"])] += 1
        multi = sum(1 for v in rep.values() if v >= 2)
        print(f"\n(video, action) pairs with 2+ occurrences: {multi} of {len(rep)}")
        print("  those are the ones a locate question can be asked about")

    if args.compare_thresholds:
        n = max(len(use), 1)
        loose = sum(1 for r in use if r["any_flagged"])
        strict = sum(1 for r in use if r["is_error"])
        both = sum(1 for r in use if r["any_flagged"] and r["is_error"])
        print("\nhow many instances count as faulty, by the rule used:")
        print(f"  any flagged frame inside the span : {loose:5d}/{n}  "
              f"({loose/n:.0%})")
        print(f"  interval ownership (this module)  : {strict:5d}/{n}  "
              f"({strict/n:.0%})")
        print(f"  called faulty by the loose rule but owning no interval: "
              f"{loose - both}")
        print("  those are errors straddling a boundary, charged to an instance that")
        print("  holds only the tail of them. The loose rule counts each such error")
        print("  twice, against both neighbours.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
