#!/usr/bin/env python3
"""Compact review report for a MultiBypass140 find-it-in-the-recording batch
(--unit locate): a step, a phase or an adverse event, located in a whole video.

    python3 scripts/dump_locate_qa.py outputs/multibypass_qa_<job> --all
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
from dump_multibypass_qa import LEXICAL, keys  # the adverse-event bans apply here too

W = 78
KIND = {"Bleeding": r"bleed", "Mechanical injury": r"mechanical",
        "Thermal injury": r"thermal", "Ischemic injury": r"ischemi"}


def wrap(pre: str, s: str) -> list[str]:
    body = textwrap.wrap(" ".join(str(s).split()), W - len(pre)) or [""]
    return [pre + body[0]] + [" " * len(pre) + b for b in body[1:]]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("batch")
    ap.add_argument("-o", "--output", default=None)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--samples", type=int, default=10)
    ap.add_argument("--no-checks", action="store_true")
    ap.add_argument("--note", action="append", default=[])
    args = ap.parse_args()

    path = Path(args.batch)
    f = path / "qa_records.jsonl" if path.is_dir() else path
    recs = [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
    ok = [r for r in recs if r.get("qa")]
    norm = lambda s: re.sub(r"[\s-]+", " ", s.lower())

    fails: dict[str, list] = collections.defaultdict(list)
    for r in ok:
        g, a = r["grounding"], r["qa"][0].get("answer") or ""
        if g["span_start"] not in a or g["span_end"] not in a:
            fails["does not give both ends of the recorded span"].append(r)
        if g["locate_kind"] in ("step", "phase") and norm(g["target"]) not in norm(a):
            fails["does not name the step or phase"].append(r)
        for e in g["events"]:
            if not re.search(KIND[e["event_type"]], a, re.I):
                fails["does not name the kind of event"].append(r)
            want = keys(e["severity_means"])
            if want and not want & keys(a):
                fails["does not report how serious it was"].append(r)
            elif want - keys(a):
                fails["paraphrases the severity wording"].append(r)
        if not re.match(r"[A-Z]", a.strip()):
            fails["does not start as a sentence"].append(r)
        if re.search(r"\byou\b|\byour\b", a, re.I):
            fails["addresses the trainee"].append(r)
    for name, pat in LEXICAL:
        rx = re.compile(pat, re.I)
        for r in ok:
            if rx.search(r["qa"][0].get("answer") or ""):
                fails[name].append(r)
    hard = {k: v for k, v in fails.items() if k != "paraphrases the severity wording"}

    L: list[str] = []
    add = L.append
    add("MULTIBYPASS140 FIND-IT-IN-THE-RECORDING QA" + ("" if args.no_checks else
        "  --  " + ("PASS" if not hard else "ISSUES FOUND")))
    add("=" * W)
    add("")
    add(f"batch      {path.name}")
    add(f"records    {len(recs)} generated, {len(ok)} valid, {len(recs) - len(ok)} rejected")
    add(f"videos     {len({r['video'] for r in ok})}   centres "
        f"{dict(sorted(collections.Counter(r.get('centre') for r in ok).items()))}")
    add(f"kinds      {dict(collections.Counter(r['grounding']['locate_kind'] for r in ok))}")
    vid = sorted(r["grounding"]["clip_seconds"] for r in ok)
    sp = sorted(r["grounding"]["span_seconds"] for r in ok)
    if vid:
        add(f"recording  median {vid[len(vid) // 2] / 60:.0f} min, range "
            f"{vid[0] / 60:.0f}-{vid[-1] / 60:.0f}")
        add(f"answer     a span of median {sp[len(sp) // 2] / 60:.1f} min, range "
            f"{sp[0] / 60:.1f}-{sp[-1] / 60:.1f}")
    add("")
    for n in args.note:
        for k, line in enumerate(textwrap.wrap(n, W - 11)):
            add(("note       " if k == 0 else "           ") + line)
    if args.note:
        add("")

    if not args.no_checks:
        add("-" * W); add("CHECKS"); add("-" * W); add("")
        names = ["does not give both ends of the recorded span",
                 "does not name the step or phase", "does not name the kind of event",
                 "does not report how serious it was", "does not start as a sentence",
                 "addresses the trainee"] + [n for n, _ in LEXICAL]
        for name in names:
            label = ("answer " + name.replace("does not ", "")) if name.startswith("does not") \
                else "no answer " + name
            add(f"  {label:<48s} {len(ok) - len(fails.get(name, []))}/{len(ok)}")
        if fails.get("paraphrases the severity wording"):
            add(f"  {'(severity wording paraphrased, not wrong)':<48s} "
                f"{len(fails['paraphrases the severity wording'])}")
        add("")
        for name, items in hard.items():
            add(f"  {name}: {len(items)}")
            for r in items[:6]:
                for line in wrap(f"    {r['qa_id']}: ", r["qa"][0].get("answer") or ""):
                    add(line)
        if hard:
            add("")

    add("-" * W)
    def order(r):
        m = re.match(r"([A-Za-z]+)(\d+)", r["video"])
        return ((m.group(1), int(m.group(2))) if m else (r["video"], 0),
                r["grounding"]["phase_start_s"])
    show = sorted(ok, key=order) if args.all else sorted(ok, key=order)[:args.samples]
    add(f"ALL {len(ok)} RECORDS" if args.all else "SAMPLES")
    add("-" * W)
    for r in show:
        g = r["grounding"]
        add("")
        add(f"  [{r['video']}]  {g['locate_kind'].replace('_', ' ')}")
        rec = (f"{g['target']}, {g['span_start']}-{g['span_end']}" if not g["events"] else
               "; ".join(f"{e['event_type']} -- {e['severity_means']}, {e['interval']}, "
                         f"during {e['step']}" for e in g["events"]))
        for line in wrap("    recorded: ", rec):
            add(line)
        for line in wrap("    Q: ", r["qa"][0].get("question", "")):
            add(line)
        for line in wrap("    A: ", r["qa"][0].get("answer", "")):
            add(line)
    add("")
    add("-" * W); add("LIMITS"); add("-" * W); add("")
    add("  Each question has exactly one answer in its recording: steps and phases")
    add("  that occur once, the only event of its kind and grade, the first bleed, the")
    add("  single most serious bleed. Every grade is one surgeon's judgement. The")
    add("  generating model never saw video.")

    text = "\n".join(L) + "\n"
    out = Path(args.output) if args.output else (
        (path if path.is_dir() else path.parent) / "locate_report.txt")
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out}  ({len(L)} lines)")
    print("PASS" if not hard else "ISSUES: " + "; ".join(hard))
    return 0 if not hard else 1


if __name__ == "__main__":
    raise SystemExit(main())
