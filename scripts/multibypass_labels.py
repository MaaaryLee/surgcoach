#!/usr/bin/env python3
"""Load MultiBypass140 adverse-event labels into discrete, addressable events.

MultiBypass140 is 140 laparoscopic gastric bypass videos from two hospitals
(Bern, Strasbourg), annotated by two board-certified surgeons with 12 phases,
46 steps, and 5 intraoperative adverse event (IAE) types graded 1-5.

Two properties make it the strongest dataset in this project for the locate
design, and both were measured rather than assumed:

  * Negatives are derivable (rule 1.2). Every frame carries a 0/1 for every
    event type, so "nothing went wrong during this step" is a recorded fact
    rather than an absence of annotation. 60% of (video, step) pairs with 2+
    occurrences have no event at all.
  * Events are discrete and addressable (rule 1.1). `Event_ID` groups frames
    into named episodes -- 797 of them across 138 videos, median 53 seconds.
    A question can name one without inventing a unit.

    python3 scripts/multibypass_labels.py --summary
    python3 scripts/multibypass_labels.py --check-alignment

============================ THE INDEX TRAP ============================

The phase/step JSON files and the IAE pickles use DIFFERENT TIME UNITS, and
nothing in either file says so.

    labels/<centre>/labels_by70/<vid>.mp4.json   phases/steps in MILLISECONDS
    IAE/labels/<centre>/labels/<split>/*.pickle  frames at 1 fps, i.e. SECONDS

Measured on BBP01: the JSON phase span runs 13301..5059331 while the pickle
holds 5025 rows indexed 0..5037. The ratio is 1004.

Indexing one by the other's numbers gives **6.1% agreement**. Applying the
scale gives **95.1%** (the residual is boundary effects from sampling). So a
loader that joined them naively would attach the right finding to the wrong
phase in 94% of cases, and NOTHING IN THE OUTPUT WOULD LOOK WRONG -- every
record would name a real phase and a real event.

This loader therefore takes every fact from the pickle, which carries
`Phase_gt` and `Step_gt` per frame and is internally consistent. The JSON is
read ONLY for the id -> name map, where no time index is involved. The two
sources are never joined on time. `--check-alignment` re-runs the measurement
above so the assumption is testable rather than remembered.
"""
from __future__ import annotations

import argparse
import collections
import glob
import json
import os
import pickle
import sys
from pathlib import Path
from typing import Any

ROOT = "/mnt/sun/shared/datasets/surgical_skill/MultiBypass140"

# Only these two appear in enough videos to ask a question about. Measured over all
# 140 videos: Bleeding in 138, Mechanical injury in 67, then Thermal 10, Ischemic 6,
# Insufficient closure 3. A five-way question would be three-way in name only, and a
# report that implies five classes misdescribes the data.
COMMON_TYPES = ("Bleeding", "Mechanical injury")
ALL_TYPES = ("Bleeding", "Mechanical injury", "Thermal injury", "Ischemic injury",
             "Insufficient closure of anastomosis")

# Severity columns are "<type> - <level>". Ischemic injury is the odd one out: its
# levels start at 0, not 1. Parsed from the column name rather than assumed.
RECTIFIED = "rectified"


def load_iae(root: str = ROOT) -> dict[str, tuple[str, list[dict]]]:
    """video id -> (centre, per-frame rows). Folds repeat videos; first copy wins."""
    out: dict[str, tuple[str, list[dict]]] = {}
    pat = os.path.join(root, "IAE/labels/*/labels/*/*_with_iae.pickle")
    for f in sorted(glob.glob(pat)):
        try:
            with open(f, "rb") as fh:
                d = pickle.load(fh)
        except Exception as e:  # noqa: BLE001 - a corrupt fold should not hide the rest
            print(f"  warning: could not read {f}: {e}", file=sys.stderr)
            continue
        centre = "bern" if "/bern/" in f else "strasbourg"
        for vid, rows in d.items():
            out.setdefault(vid, (centre, rows))
    return out


def load_names(root: str = ROOT) -> tuple[dict[int, str], dict[int, str]]:
    """Phase and step id -> name. No time index is involved, so this join is safe."""
    phases: dict[int, str] = {}
    steps: dict[int, str] = {}
    for f in glob.glob(os.path.join(root, "labels/*/labels_by70/*.json")):
        try:
            with open(f) as fh:
                d = json.load(fh)
        except Exception:  # noqa: BLE001
            continue
        for x in d.get("phases", []):
            phases.setdefault(x["label_id"], x["label_name"])
        for x in d.get("steps", []):
            steps.setdefault(x["label_id"], x["label_name"])
    return phases, steps


def prettify(label: str) -> str:
    """'s19_gastrojejunal_defect_closing' -> 'closing the gastrojejunal defect'.

    Kept mechanical and reversible rather than hand-written per label: rule 2.5 says
    a template must be grammatical for EVERY label, and a hand-written map silently
    stops covering new ones. Callers that need a noun phrase get one; the caller
    decides the frame it goes in.
    """
    s = label
    if "_" in s and s.split("_", 1)[0].rstrip("0123456789") in ("s", "p"):
        s = s.split("_", 1)[1]
    s = s.replace("_", " ").strip()
    return s


def build_events(rows: list[dict]) -> dict[str, dict[str, Any]]:
    """Frames -> discrete events, keyed by Event_ID."""
    events: dict[str, dict[str, Any]] = {}
    # Which events sit on each second. The type and severity flags live on the FRAME,
    # not on the event, so when two events share frames there is no way to tell which
    # flag belongs to which. Measured: 47 pairs of events share an exact span, 94
    # events in all. Rendering those gave two identical "bleeding event" lines for
    # what is almost certainly one bleeding and one ischemic injury. The ambiguity is
    # in the annotation and cannot be resolved from it, so it is recorded per event
    # and the caller refuses rather than guessing.
    per_second: dict[Any, set] = {}
    for r in rows:
        for eid in (r.get("Event_ID") or []):
            per_second.setdefault(r.get("Original_frame_id"), set()).add(eid)
    for r in rows:
        for eid in (r.get("Event_ID") or []):
            e = events.setdefault(eid, {
                "event_id": eid, "frames": [], "types": set(),
                "severity_seen": collections.defaultdict(set),
                "steps": collections.Counter(),
                "phases": collections.Counter(), "rectified": False,
            })
            e["frames"].append(r.get("Original_frame_id"))
            e["steps"][r.get("Step_gt")] += 1
            e["phases"][r.get("Phase_gt")] += 1
            for t in ALL_TYPES:
                if r.get(t, 0):
                    e["types"].add(t)
            for k, v in r.items():
                if not v or " - " not in k:
                    continue
                base, lvl = k.rsplit(" - ", 1)
                if lvl == RECTIFIED:
                    e["rectified"] = True
                elif base in ALL_TYPES and r.get(base, 0):
                    e["severity_seen"][base].add(lvl)
    for eid, e in events.items():
        e["shares_frames"] = any(
            len(per_second.get(s, ())) > 1
            for s in range(e["frames"][0] if e["frames"] else 0,
                           (e["frames"][-1] if e["frames"] else 0) + 1))
    for e in events.values():
        # Severity can change across an event's frames. The first version of this
        # wrote `severity[base] = lvl` in the frame loop, so whichever frame came
        # LAST silently won -- an arbitrary choice in a field that looks authoritative.
        # The rule is the maximum: an event that reached grade 4 at its worst is a
        # grade 4 event. A mean would invent a grade nobody recorded, and last-seen
        # depends on iteration order. Where it varied, say so, so a question that
        # needs a single unambiguous grade can refuse the record rather than average.
        e["severity"] = {}
        e["severity_varied"] = {}
        for base, levels in e["severity_seen"].items():
            nums = sorted(int(x) for x in levels if x.isdigit())
            if not nums:
                continue
            e["severity"][base] = str(nums[-1])
            e["severity_varied"][base] = len(nums) > 1
        e["severity_seen"] = {k: sorted(v) for k, v in e["severity_seen"].items()}
        f = sorted(x for x in e["frames"] if x is not None)
        e["start_s"], e["end_s"] = (f[0], f[-1]) if f else (None, None)
        e["duration_s"] = len(f)
        e["types"] = sorted(e["types"])
        # The step an event is attributed to is the one holding most of its frames.
        # 33% of events span more than one step, so this is a choice, not a lookup,
        # and it is recorded per event so a caller can refuse the ambiguous ones.
        e["step"] = e["steps"].most_common(1)[0][0] if e["steps"] else None
        e["phase"] = e["phases"].most_common(1)[0][0] if e["phases"] else None
        e["spans_multiple_steps"] = len(e["steps"]) > 1
        del e["frames"]
    return events


def step_occurrences(rows: list[dict]) -> dict[int, list[dict]]:
    """Contiguous runs of each step label, with whether each carries an event.

    This is what makes negatives derivable: a run with no flagged frame is a recorded
    clean occurrence, not an unannotated one.
    """
    runs: list[tuple[int, list[dict]]] = []
    cur, buf = None, []
    for r in rows:
        lab = r.get("Step_gt")
        if lab != cur:
            if cur is not None:
                runs.append((cur, buf))
            cur, buf = lab, []
        buf.append(r)
    if cur is not None:
        runs.append((cur, buf))

    by: dict[int, list[dict]] = collections.defaultdict(list)
    for lab, buf in runs:
        frames = [r.get("Original_frame_id") for r in buf]
        types = sorted({t for r in buf for t in ALL_TYPES if r.get(t, 0)})
        eids = sorted({e for r in buf for e in (r.get("Event_ID") or [])})
        by[lab].append({
            "start_s": min(frames), "end_s": max(frames), "duration_s": len(buf),
            "event_types": types, "event_ids": eids, "has_event": bool(eids),
        })
    return dict(by)


def check_alignment(root: str = ROOT, sample: int = 200) -> int:
    """Re-measure the millisecond/second mismatch documented in the module header."""
    vids = load_iae(root)
    js = {os.path.basename(f).replace(".mp4.json", ""): f
          for f in glob.glob(os.path.join(root, "labels/*/labels_by70/*.json"))}
    raw_ok = raw_tot = sc_ok = sc_tot = 0
    for vid, (_c, rows) in list(vids.items())[:20]:
        if vid not in js:
            continue
        with open(js[vid]) as fh:
            d = json.load(fh)
        seg = [(x["start"], x["end"], x["label_id"]) for x in d["phases"]]
        if not seg:
            continue
        jmax = max(e for _s, e, _l in seg)
        pmax = max((r["Original_frame_id"] for r in rows), default=1) or 1
        k = jmax / pmax
        for r in rows[::sample]:
            for scaled in (False, True):
                idx = r["Original_frame_id"] * (k if scaled else 1)
                hit = [l for s, e, l in seg if s <= idx <= e]
                if not hit:
                    continue
                if scaled:
                    sc_tot += 1
                    sc_ok += hit[0] == r["Phase_gt"]
                else:
                    raw_tot += 1
                    raw_ok += hit[0] == r["Phase_gt"]
    print("Alignment between the phase JSON and the IAE pickles:")
    print(f"  raw frame index     {raw_ok:5d}/{raw_tot:<5d} agree "
          f"({100 * raw_ok / max(raw_tot, 1):5.1f}%)")
    print(f"  scaled by jmax/pmax {sc_ok:5d}/{sc_tot:<5d} agree "
          f"({100 * sc_ok / max(sc_tot, 1):5.1f}%)")
    print()
    if sc_ok / max(sc_tot, 1) < 0.9:
        print("FAIL: the scaled index no longer agrees. The assumption in this "
              "module's\nheader has stopped holding -- do not generate from these "
              "labels until it is\nunderstood.", file=sys.stderr)
        return 1
    print("The JSON is in milliseconds and the pickle in seconds, as documented.")
    print("This loader never joins them on time, so the mismatch cannot reach a "
          "record.")
    return 0


def summary(root: str = ROOT) -> int:
    vids = load_iae(root)
    phase_names, step_names = load_names(root)
    print(f"videos          {len(vids)}  "
          f"(bern {sum(1 for v in vids.values() if v[0] == 'bern')}, "
          f"strasbourg {sum(1 for v in vids.values() if v[0] == 'strasbourg')})")
    print(f"phase names     {len(phase_names)}")
    print(f"step names      {len(step_names)}")

    all_events: dict[str, dict] = {}
    pairs = faulty = clean = 0
    for vid, (_c, rows) in vids.items():
        all_events.update(build_events(rows))
        for _lab, occs in step_occurrences(rows).items():
            if len(occs) < 2:
                continue
            pairs += 1
            if any(o["has_event"] for o in occs):
                faulty += 1
            else:
                clean += 1
    print(f"\ndiscrete events {len(all_events)} across "
          f"{len({e['event_id'].split('_')[0] for e in all_events.values()})} surgeries")
    ty = collections.Counter(t for e in all_events.values() for t in e["types"])
    for t in ALL_TYPES:
        mark = "" if t in COMMON_TYPES else "   <- too rare to ask about"
        print(f"  {t:<38s} {ty[t]:5d}{mark}")

    print(f"\n(video, step) pairs with 2+ occurrences  {pairs}")
    print(f"  at least one occurrence with an event  {faulty:4d} "
          f"({100 * faulty / max(pairs, 1):.0f}%)")
    print(f"  no occurrence with an event            {clean:4d} "
          f"({100 * clean / max(pairs, 1):.0f}%)   <- the negatives")

    sev = collections.Counter((b, l) for e in all_events.values()
                              for b, l in e["severity"].items())
    print("\nseverity (resolved to the maximum grade the event reached):")
    for (b, l), n in sorted(sev.items()):
        if b in COMMON_TYPES:
            print(f"  {b:<22s} level {l}   {n:5d}")
    varied = sum(1 for e in all_events.values() if any(e["severity_varied"].values()))
    print(f"  events whose grade CHANGED mid-event   {varied}   "
          f"<- resolved by max, not by last frame")
    multi = sum(1 for e in all_events.values() if e["spans_multiple_steps"])
    print(f"\nevents spanning more than one step  {multi} "
          f"({100 * multi / max(len(all_events), 1):.0f}%) -- these need a rule, "
          f"not a lookup")
    rect = sum(1 for e in all_events.values() if e["rectified"])
    print(f"events marked rectified             {rect}   "
          f"<- the column exists and is never set; no question can use it")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--summary", action="store_true")
    ap.add_argument("--check-alignment", action="store_true",
                    help="re-measure the millisecond/second mismatch. Run this "
                         "before trusting any batch built from these labels.")
    args = ap.parse_args()
    if args.check_alignment:
        return check_alignment(args.root)
    return summary(args.root)


if __name__ == "__main__":
    raise SystemExit(main())
