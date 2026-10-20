#!/usr/bin/env python3
"""Re-check a find-it-in-the-recording batch (--unit locate) against the RAW labels.

Independent of the generator: it reads the IAE, phase and step labels again and
confirms, for every record, that the answer's span is the one the labels give, that
the target really is unique in its video (a step or phase occurring once; the only
event of its kind and grade; the single most serious bleed; the first bleed), and
that the answer states both ends of that span.

    python3 scripts/verify_locate_qa.py <qa_records.jsonl> [--root <MultiBypass140>]
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import multibypass_labels as L
import multibypass_questions as Q


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("records")
    ap.add_argument("--root", default=L.ROOT)
    args = ap.parse_args()
    recs = [json.loads(l) for l in open(args.records, encoding="utf-8") if l.strip()]
    iae = L.load_iae(args.root)
    phases, steps = L.load_names(args.root)
    sn = lambda s: Q.step_phrase(steps.get(s, str(s)))
    pn = lambda s: Q.step_phrase(phases.get(s, str(s)))
    bad: collections.Counter = collections.Counter()
    ex: dict = {}

    def flag(k, m):
        bad[k] += 1
        ex.setdefault(k, m)

    for r in recs:
        g, vid = r["grounding"], r["video"]
        kind, a, b = g["locate_kind"], g["phase_start_s"], g["phase_end_s"]
        ans = (r.get("qa") or [{}])[0].get("answer", "")
        rows = sorted((x for x in iae[vid][1] if x.get("Original_frame_id") is not None),
                      key=lambda x: x["Original_frame_id"])
        if kind in ("step", "phase"):
            key, nm = ("Step_gt", sn) if kind == "step" else ("Phase_gt", pn)
            secs = [x["Original_frame_id"] for x in rows if nm(x.get(key)) == g["target"]]
            runs = (1 + sum(1 for p, q in zip(secs, secs[1:]) if q != p + 1)) if secs else 0
            if runs != 1:
                flag(f"{kind} does not occur exactly once", (vid, g["target"], runs))
            elif (secs[0], secs[-1]) != (a, b):
                flag(f"{kind} span differs from the labels", (vid, g["target"]))
        else:
            allev = sorted((e for e in L.build_events(rows).values()
                            if e["start_s"] is not None), key=lambda e: e["start_s"])
            ty, gr = g["events"][0]["event_type"], g["events"][0]["severity"]
            if kind == "event":
                same = [e for e in allev if ty in e["types"] and e["severity"].get(ty) == gr]
                if len(same) != 1 or (same[0]["start_s"], same[0]["end_s"]) != (a, b):
                    flag("event is not the only one of its kind and grade", vid)
            elif kind == "first_bleed":
                bl = [e for e in allev if "Bleeding" in e["types"]]
                if (bl[0]["start_s"], bl[0]["end_s"]) != (a, b):
                    flag("not the first bleed", vid)
            elif kind == "worst_bleed":
                bl = [e for e in allev if "Bleeding" in e.get("severity", {})]
                top = max(int(e["severity"]["Bleeding"]) for e in bl)
                w = [e for e in bl if int(e["severity"]["Bleeding"]) == top]
                if len(w) != 1 or (w[0]["start_s"], w[0]["end_s"]) != (a, b) or str(top) != gr:
                    flag("not the single most serious bleed", vid)
        if Q.hms(a) not in ans or Q.hms(b) not in ans:
            flag("answer does not state the span", (vid, ans[:80]))
    print(f"records checked: {len(recs)} from {len({r['video'] for r in recs})} videos")
    print("PROBLEMS:", dict(bad) if bad else "none")
    for k, m in ex.items():
        print("  e.g.", k, m)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
