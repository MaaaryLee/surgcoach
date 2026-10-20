#!/usr/bin/env python3
"""Compact review report for a CholecT50 find-it-in-the-recording batch.

With --root it also re-reads the raw CholecT50 labels and confirms, per record, that
the action really happens in one stretch of its video and that the stretch is the
one the record gives -- independently of the generator's own bookkeeping.

    python3 scripts/dump_cholect50_qa.py outputs/cholect50_qa_<job> --all \\
        --root /data/shared/datasets/surgical_skill/cholet50/CholecT50/labels
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sys
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cholect50_questions import CRITICAL, GAP_CRITICAL_S, GAP_OTHER_S, TARGET
from dump_multibypass_qa import LEXICAL

W = 78
VERB = {"clip": r"\bclip", "cut": r"\bcut", "dissect": r"dissect",
        "coagulate": r"coagulat", "retract": r"retract", "grasp": r"grasp",
        "pack": r"\bpack", "irrigate": r"irrigat", "aspirate": r"aspirat"}
INSTRUMENTS = ["grasper", "bipolar", "hook", "scissors", "clipper", "irrigator"]
STRUCTURES = {v.split(" ", 1)[-1] for v in TARGET.values()}
EXTRA_ANATOMY = r"calot|critical view|common bile duct|hepatic|duodenum|infundibulum|hartmann"
# What the coaching wording ("show them how") might tempt a model into saying.
TECHNIQUE = (r"\bcareful|\bsafe(ly)?\b|\bcorrect|\bproper|\bprecise|\bskil|\bwell\b|"
             r"\bsuccessful|\bstandard\b|\btypical|\b(two|three|four|several|multiple) "
             r"clips\b|\bclips? (two|three|four)\b|\bshould\b")


def wrap(pre: str, s: str) -> list[str]:
    body = textwrap.wrap(" ".join(str(s).split()), W - len(pre)) or [""]
    return [pre + body[0]] + [" " * len(pre) + b for b in body[1:]]


def raw_check(recs: list[dict], root: str) -> collections.Counter:
    """Recount each record's stretch from the label files, not from the record."""
    bad: collections.Counter = collections.Counter()
    by_vid = collections.defaultdict(list)
    for r in recs:
        by_vid[r["video"]].append(r)
    for vid, rs in by_vid.items():
        d = json.load(open(f"{root}/{vid}.json"))
        trip = {int(k): tuple(v.split(",")) for k, v in d["categories"]["triplet"].items()}
        for r in rs:
            g = r["grounding"]
            tkey = next(k for k, v in TARGET.items() if v == g["target"])
            crit = (g["instrument"], g["verb"], tkey) in CRITICAL
            secs = sorted({int(fr) for fr, vecs in d["annotations"].items() for v in vecs
                           if v[0] is not None and v[0] >= 0
                           and (trip[v[0]][1:] == (g["verb"], tkey) if crit
                                else trip[v[0]] == (g["instrument"], g["verb"], tkey))})
            gap = GAP_CRITICAL_S if crit else GAP_OTHER_S
            breaks = sum(1 for p, q in zip(secs, secs[1:]) if q - p > gap + 1)
            if not secs or breaks:
                bad["action is not one stretch in the raw labels"] += 1
            elif (secs[0], secs[-1]) != (g["start_s"], g["end_s"]):
                bad["stretch differs from the raw labels"] += 1
            if (g["kind"] == "critical") != crit:
                bad["critical flag differs from the raw triplet"] += 1
    return bad


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("batch")
    ap.add_argument("-o", "--output", default=None)
    ap.add_argument("--root", default=None, help="raw CholecT50 labels, to re-verify spans")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--samples", type=int, default=10)
    ap.add_argument("--no-checks", action="store_true")
    ap.add_argument("--note", action="append", default=[])
    args = ap.parse_args()

    path = Path(args.batch)
    files = [path / "qa_records.jsonl"] if (path / "qa_records.jsonl").exists() else \
        sorted(path.glob("*/qa_records.jsonl")) if path.is_dir() else [path]
    recs = [json.loads(l) for f in files for l in f.read_text(encoding="utf-8").splitlines()
            if l.strip()]
    ok = [r for r in recs if r.get("qa")]

    fails: dict[str, list] = collections.defaultdict(list)
    for r in ok:
        g, a = r["grounding"], r["qa"][0].get("answer") or ""
        if g["span_start"] not in a or g["span_end"] not in a:
            fails["does not give both ends of the recorded span"].append(r)
        if not re.search(VERB[g["verb"]], a, re.I):
            fails["does not name the action"].append(r)
        own = g["target"].split(" ", 1)[-1]
        if own.lower() not in a.lower():
            fails["does not name what it is done to"].append(r)
        if g["kind"] == "other" and g["instrument"] not in a.lower():
            fails["does not name the instrument"].append(r)
        named = {i for i in INSTRUMENTS if re.search(rf"\b{i}\b", a, re.I)}
        if named - ({g["instrument"]} if g["kind"] == "other" else set()):
            fails["names an instrument the annotation does not"].append(r)
        others = {s for s in STRUCTURES - {own} if re.search(rf"\b{s}\b", a, re.I)}
        if others or re.search(EXTRA_ANATOMY, a, re.I):
            fails["names a structure the annotation does not"].append(r)
        if re.search(TECHNIQUE, a, re.I):
            fails["describes or judges technique"].append(r)
        if not re.match(r"[A-Z]", a.strip()):
            fails["does not start as a sentence"].append(r)
        if re.search(r"\byou\b|\byour\b", a, re.I):
            fails["addresses the trainee"].append(r)
    for name, pat in LEXICAL:
        rx = re.compile(pat, re.I)
        for r in ok:
            if rx.search(r["qa"][0].get("answer") or ""):
                fails[name].append(r)
    raw = raw_check(ok, args.root) if args.root else None
    hard = dict(fails)

    L: list[str] = []
    add = L.append
    add("CHOLECT50 FIND-IT-IN-THE-RECORDING QA" + ("" if args.no_checks else
        "  --  " + ("PASS" if not hard and not raw else "ISSUES FOUND")))
    add("=" * W)
    add("")
    add(f"batch      {path.name}")
    add(f"records    {len(recs)} generated, {len(ok)} valid, {len(recs) - len(ok)} rejected")
    add(f"videos     {len({r['video'] for r in ok})}")
    kinds = collections.Counter(r["grounding"]["kind"] for r in ok)
    add(f"kinds      {kinds['critical']} critical clip/cut, {kinds['other']} other actions")
    vid = sorted(r["grounding"]["video_s"] for r in ok)
    sp = sorted(r["grounding"]["end_s"] - r["grounding"]["start_s"] + 1 for r in ok)
    if vid:
        add(f"recording  average {sum(vid) / len(vid) / 60:.0f} min, median "
            f"{vid[len(vid) // 2] / 60:.0f}, range {vid[0] / 60:.0f}-{vid[-1] / 60:.0f}")
        add(f"answer     a span of average {sum(sp) / len(sp):.0f}s, median "
            f"{sp[len(sp) // 2]}s, range {sp[0]}-{sp[-1]}s")
    add("")
    for n in args.note:
        for k, line in enumerate(textwrap.wrap(n, W - 11)):
            add(("note       " if k == 0 else "           ") + line)
    if args.note:
        add("")

    if not args.no_checks:
        add("-" * W); add("CHECKS"); add("-" * W); add("")
        names = ["does not give both ends of the recorded span", "does not name the action",
                 "does not name what it is done to", "does not name the instrument",
                 "names an instrument the annotation does not",
                 "names a structure the annotation does not",
                 "describes or judges technique", "does not start as a sentence",
                 "addresses the trainee"] + [n for n, _ in LEXICAL]
        for name in names:
            label = ("answer " + name.replace("does not ", "")) if name.startswith("does not") \
                else "no answer " + name.replace("names ", "naming ").replace(
                    "describes or judges", "describing or judging").replace(
                    "addresses", "addressing")
            add(f"  {label:<56s} {len(ok) - len(fails.get(name, []))}/{len(ok)}")
        if raw is not None:
            add(f"  {'span re-verified against the raw labels':<56s} "
                f"{len(ok) - sum(raw.values())}/{len(ok)}")
            for k, v in raw.items():
                add(f"    {k}: {v}")
        add("")
        for name, items in hard.items():
            add(f"  {name}: {len(items)}")
            for r in items[:6]:
                for line in wrap(f"    {r['qa_id']}: ", r["qa"][0].get("answer") or ""):
                    add(line)
        if hard:
            add("")

    add("-" * W)
    order = lambda r: (int(re.sub(r"\D", "", r["video"]) or 0), r["grounding"]["start_s"])
    show = sorted(ok, key=order) if args.all else sorted(ok, key=order)[:args.samples]
    add(f"ALL {len(ok)} RECORDS" if args.all else "SAMPLES")
    add("-" * W)
    for r in show:
        g = r["grounding"]
        add("")
        add(f"  [{r['video']}]  {'critical moment' if g['kind'] == 'critical' else 'other action'}")
        for line in wrap("    recorded: ", f"{g['triplet']}, {g['span_start']}-{g['span_end']}"):
            add(line)
        for line in wrap("    Q: ", r["qa"][0].get("question", "")):
            add(line)
        for line in wrap("    A: ", r["qa"][0].get("answer", "")):
            add(line)
    add("")
    add("-" * W); add("LIMITS"); add("-" * W); add("")
    add("  Each question is about an action that happens in one stretch of its video,")
    add("  so it has one answer. The labels record what each instrument does and when,")
    add("  not how well, so no answer says anything about technique. The generating")
    add("  model never saw video.")

    text = "\n".join(L) + "\n"
    out = Path(args.output) if args.output else (
        (path if path.is_dir() else path.parent) / "cholect50_report.txt")
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out}  ({len(L)} lines)")
    bad = list(hard) + (list(raw) if raw else [])
    print("PASS" if not bad else "ISSUES: " + "; ".join(bad))
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
