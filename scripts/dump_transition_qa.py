#!/usr/bin/env python3
"""Compact review report for a MultiBypass140 next-step batch (--unit transition).

The adverse-event report's checks do not apply here -- there is no severity to
carry and no clean clip to keep clean -- so this one checks what a next-step answer
can get wrong: naming the wrong step, dropping or changing the time, judging the
order, explaining why, or addressing the trainee.

    python3 scripts/dump_transition_qa.py outputs/multibypass_qa_<job> --all
"""
from __future__ import annotations

import argparse
import json
import re
import textwrap
from pathlib import Path

W = 78
# Each is a way an answer can say more than the step labels record.
LEXICAL = [
    ("judges the order", r"\bshould\b|\bought\b|\bcorrect(ly)?\b|\bstandard\b|\btypical(ly)?\b"
                         r"|\busual(ly)?\b|\bappropriate(ly)?\b|\bas expected\b|\broutine\b"),
    ("explains why", r"\bbecause\b|\bin order to\b|\bso that\b|\bto allow\b|\bonce .* (was|is) complete"),
    ("judges how a step was done", r"\bwell\b|\bsmooth(ly)?\b|\bcareful(ly)?\b|\befficient(ly)?\b|\bskil"),
    ("addresses the trainee", r"\byou\b|\byour\b"),
]


def wrap(pre: str, s: str) -> list[str]:
    body = textwrap.wrap(" ".join(str(s).split()), W - len(pre)) or [""]
    return [pre + body[0]] + [" " * len(pre) + b for b in body[1:]]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("batch")
    ap.add_argument("-o", "--output", default=None)
    ap.add_argument("--all", action="store_true", help="print every record")
    ap.add_argument("--samples", type=int, default=6)
    ap.add_argument("--no-checks", action="store_true")
    ap.add_argument("--note", action="append", default=[])
    args = ap.parse_args()

    path = Path(args.batch)
    f = path / "qa_records.jsonl" if path.is_dir() else path
    recs = [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
    ok = [r for r in recs if r.get("qa")]
    norm = lambda s: re.sub(r"[\s-]+", " ", s.lower())

    fails: dict[str, list] = {}
    for r in ok:
        g, a = r["grounding"], r["qa"][0].get("answer") or ""
        if norm(g["step_after"]) not in norm(a):
            fails.setdefault("does not name the next step", []).append(r)
        forecast = "change_at" not in g
        if not forecast and g["change_at"] not in a:
            fails.setdefault("does not give the recorded time", []).append(r)
        # The what-comes-next clip stops before the next step, so any time in the
        # answer is invented.
        if forecast and re.search(r"\b\d{1,3}:\d{2}\b", a):
            fails.setdefault("gives a time the clip cannot show", []).append(r)
        # Yulu, 10/12: the question asks only what comes next.
        if (forecast and norm(g["step_before"]) in norm(a)
                and norm(g["step_before"]) not in norm(g["step_after"])):
            fails.setdefault("mentions the step the clip ends on", []).append(r)
        # Pilot 35615: every fact right, half the answers fragments -- "mesenteric
        # opening begins at 9:01." The fact checks passed them all.
        if not re.match(r"[A-Z]", a.strip()):
            fails.setdefault("does not start as a sentence", []).append(r)
        if not forecast and norm(g["step_before"]) not in norm(a):
            fails.setdefault("does not mention the step the question named", []).append(r)
    lex = {}
    for name, pat in LEXICAL:
        rx = re.compile(pat, re.I)
        lex[name] = [r for r in ok if rx.search(r["qa"][0].get("answer") or "")]
        if lex[name]:
            fails[name] = lex[name]

    forecast_batch = bool(ok) and all("change_at" not in r["grounding"] for r in ok)
    L: list[str] = []
    add = L.append
    add(("MULTIBYPASS140 WHAT-COMES-NEXT QA" if forecast_batch else
         "MULTIBYPASS140 NEXT-STEP QA") + ("" if args.no_checks else
        "  --  " + ("PASS" if not fails else "ISSUES FOUND")))
    add("=" * W)
    add("")
    add(f"batch      {path.name}")
    add(f"records    {len(recs)} generated, {len(ok)} valid, {len(recs) - len(ok)} rejected")
    add(f"videos     {len({r['video'] for r in ok})}   centres "
        f"{dict(sorted(__import__('collections').Counter(r.get('centre') for r in ok).items()))}")
    secs = sorted(r["grounding"]["clip_seconds"] for r in ok)
    if secs:
        add(f"clips      average {sum(secs) / len(secs) / 60:.1f} min, median "
            f"{secs[len(secs) // 2] / 60:.1f}, range {secs[0] / 60:.1f}-{secs[-1] / 60:.1f}")
        unusual = sum(not r["grounding"]["next_is_usual"] for r in ok)
        after = ("the step the clip ends on" if all("change_at" not in r["grounding"] for r in ok)
                 else "the named step")
        add(f"next step  the usual one after {after} in {len(ok) - unusual} "
            f"of {len(ok)}; a different one in {unusual}")
    add("")
    for n in args.note:
        for k, line in enumerate(textwrap.wrap(n, W - 11)):
            add(("note       " if k == 0 else "           ") + line)
    if args.note:
        add("")

    if not args.no_checks:
        add("-" * W); add("CHECKS"); add("-" * W); add("")
        names = (["does not name the next step", "does not start as a sentence"]
                 + (["gives a time the clip cannot show",
                     "mentions the step the clip ends on"] if forecast_batch else
                    ["does not give the recorded time",
                     "does not mention the step the question named"]))
        for name in names:
            label = ("no answer " + name if name.startswith(("gives", "mentions"))
                     else "answer " + name.replace("does not ", ""))
            add(f"  {label:<46s} {len(ok) - len(fails.get(name, []))}/{len(ok)}")
        for name, hits in lex.items():
            add(f"  {'no answer ' + name:<46s} {len(ok) - len(hits)}/{len(ok)}")
        add("")
        for name, items in fails.items():
            add(f"  {name}: {len(items)}")
            for r in items[:6]:
                for line in wrap(f"    {r['qa_id']}: ", r["qa"][0].get("answer") or ""):
                    add(line)
        if fails:
            add("")

    add("-" * W)
    def order(r):
        m = re.match(r"([A-Za-z]+)(\d+)", r["video"])
        return ((m.group(1), int(m.group(2))) if m else (r["video"], 0),
                r["grounding"]["clip_start_s"])
    show = sorted(ok, key=order) if args.all else sorted(ok, key=order)[:args.samples]
    add(f"ALL {len(ok)} RECORDS" if args.all else "SAMPLES")
    add("-" * W)
    for r in show:
        g = r["grounding"]
        add("")
        add(f"  [{r['video']}]")
        if "change_at" in g:
            add(f"    recorded: {g['step_before']} -> {g['step_after']}, at {g['change_at']}")
        else:
            add(f"    recorded: clip ends during {g['step_before']}; next (not shown): "
                f"{g['step_after']}")
        for line in wrap("    Q: ", r["qa"][0].get("question", "")):
            add(line)
        for line in wrap("    A: ", r["qa"][0].get("answer", "")):
            add(line)
    add("")
    add("-" * W); add("LIMITS"); add("-" * W); add("")
    add("  The step labels record the order this operation followed, not the order it")
    add("  should have followed. The step name is partly guessable from the usual")
    if forecast_batch:
        add("  order of a bypass, which is the point: the clip stops before the next")
        add("  step, so it has to be predicted. The generating model never saw video.")
    else:
        add("  order of a bypass; the time it begins is not. The generating model never")
        add("  saw video.")

    text = "\n".join(L) + "\n"
    out = Path(args.output) if args.output else (
        (path if path.is_dir() else path.parent) / "transition_report.txt")
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out}  ({len(L)} lines)")
    print("PASS" if not fails else "ISSUES: " + "; ".join(fails))
    return 0 if not fails else 1


if __name__ == "__main__":
    raise SystemExit(main())
