#!/usr/bin/env python3
"""Compact review report for a MultiBypass140 batch.

Rewritten to be short. The previous version produced 300-line reports whose findings
were buried in explanation, and the first reader outside this project said so: "quite
a lot of LLM-generated text ... long without much useful information ... better to
summarize and structure the key findings". A report nobody finishes is a report that
hides defects.

So: the verdict is the first thing on the page, every check is one line, and prose
appears only where a number would mislead without it. Reasoning that belongs in a
design document lives in a design document.

    python3 scripts/dump_multibypass_qa.py outputs/multibypass_qa_31763
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import textwrap
from pathlib import Path

W = 78

# Each check is (name, regex over answer text, why it exists). Every one of these was
# violated by some earlier version of the prompt; a zero is the result of a fix.
LEXICAL = [
    ("prints a grade as a number", r"\bgrade [0-9]|\bseverity [0-9]|\blevel [0-9]"),
    ("claims the event was resolved",
     r"\b(was|were) (controlled|stopped|repaired|resolved|secured)\b|achieved h(a)?emostasis"),
    ("invents a consequence",
     r"transfusion|recovery|postoperative|\boutcome\b|blood loss of [0-9]"),
    ("makes the surgeon the victim",
     r"\b(the surgeon|they)\b[^.]{0,45}\b(sustain|suffer|experienc|lost|receiv)"),
    ("claims a body part or state of mind",
     r"\bwrist|\bgrip\b|tremor|hesitat|\brush|distract|misjudg"),
    ("gives advice", r"should have|ought to|could have avoided|recommend"),
    ("adds an intensity word", r"\bsevere\b|\bmassive\b|\bminimal\b|\bnegligible\b"),
]

STOP = set("a an the of to in on at was were is are and or with while during it its "
           "that this about seconds second fall falls inside stretch".split())


def keys(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z-]+", s.lower())
            if w not in STOP and len(w) > 3}


def wrap(pre: str, s: str) -> list[str]:
    body = textwrap.wrap(" ".join(str(s).split()), W - len(pre)) or [""]
    return [pre + body[0]] + [" " * len(pre) + b for b in body[1:]]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("batch")
    ap.add_argument("-o", "--output", default=None)
    ap.add_argument("--samples", type=int, default=6)
    args = ap.parse_args()

    path = Path(args.batch)
    f = path / "qa_records.jsonl" if path.is_dir() else path
    recs = [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines()
            if l.strip()]
    ok = [r for r in recs if r.get("qa")]
    pos = [r for r in ok if r["grounding"]["has_event"]]
    neg = [r for r in ok if not r["grounding"]["has_event"]]

    # --- run every check first, so the verdict can lead ---
    fails: dict[str, list] = {}

    NOTHING = re.compile(r"\bno\b|\bnothing\b|\bnone\b|\bnot\b|\bwas not\b|\bdid not\b",
                         re.I)
    invented = [r for r in neg if not NOTHING.search(r["qa"][0].get("answer") or "")]
    if invented:
        fails["a clean record was answered as though something went wrong"] = invented

    missed, thin, n_find = [], [], 0
    for r in pos:
        a = keys(r["qa"][0].get("answer") or "")
        for e in r["grounding"]["events"]:
            n_find += 1
            miss = sorted(keys(e["severity_means"]) - a)
            if len(miss) == len(keys(e["severity_means"])):
                missed.append((r, e))
            elif miss:
                thin.append((r, e, miss))
    if missed:
        fails["a recorded finding is absent from the answer"] = missed

    lex = {}
    for name, pat in LEXICAL:
        rx = re.compile(pat, re.I)
        hits = [r for r in ok if rx.search(r["qa"][0].get("answer") or "")]
        lex[name] = hits
        if hits:
            fails[name] = hits

    L: list[str] = []
    add = L.append
    passed = not fails

    add("MULTIBYPASS140 QA  --  " + ("PASS" if passed else "ISSUES FOUND"))
    add("=" * W)
    add("")
    add(f"batch      {path.name}")
    add(f"records    {len(recs)} generated, {len(ok)} valid, "
        f"{len(recs) - len(ok)} rejected")
    add(f"split      {len(pos)} with an error, {len(neg)} clean "
        f"({100 * len(neg) / max(len(ok), 1):.0f}% clean)")
    add(f"findings   {n_find} inside the {len(pos)} error records")
    add(f"videos     {len({r['video'] for r in ok})}"
        f"   centres {dict(collections.Counter(r.get('centre') for r in ok))}")
    add(f"questions  {len({r['qa'][0].get('question') for r in ok})} distinct "
        f"of {len(ok)}")
    add("")

    add("-" * W)
    add("CHECKS")
    add("-" * W)
    add("")
    add(f"  {'clean records left clean':<46s} "
        f"{len(neg) - len(invented)}/{len(neg)}")
    add(f"  {'findings reported':<46s} {n_find - len(missed)}/{n_find}")
    add(f"  {'severity wording carried exactly':<46s} "
        f"{n_find - len(missed) - len(thin)}/{n_find}")
    for name, hits in lex.items():
        add(f"  {'no answer ' + name:<46s} {len(ok) - len(hits)}/{len(ok)}")
    add("")
    if passed:
        add("  Nothing failed. Every check above was broken by some earlier version")
        add("  of the prompt, so a clean column is a fix holding, not an easy test.")
        add("")

    if fails:
        add("-" * W)
        add("WHAT FAILED")
        add("-" * W)
        for name, items in fails.items():
            add("")
            add(f"  {name}: {len(items)}")
            for it in items[:6]:
                r = it[0] if isinstance(it, tuple) else it
                add(f"    {r['qa_id']}")
                for line in wrap("      ", r["qa"][0].get("answer") or ""):
                    add(line)
            if len(items) > 6:
                add(f"    ... and {len(items) - 6} more")
        add("")

    if thin:
        add("-" * W)
        add(f"SEVERITY PARAPHRASED: {len(thin)} of {n_find}")
        add("-" * W)
        add("")
        add("  Not automatically wrong -- 'blood was lost' to 'blood loss' is fine.")
        add("  It matters when the dropped word is what pins the grade: 'less vital")
        add("  tissue' is grade 1 and 'vital tissue' is grade 3.")
        add("")
        for r, e, miss in thin[:8]:
            add(f"    {r['qa_id']}  dropped: {', '.join(miss)}")
            for line in wrap("      recorded: ", e["severity_means"]):
                add(line)
        if len(thin) > 8:
            add(f"    ... and {len(thin) - 8} more")
        add("")

    add("-" * W)
    add("SAMPLES")
    add("-" * W)
    show = pos[:args.samples // 2] + neg[:args.samples - args.samples // 2]
    for r in show:
        g = r["grounding"]
        add("")
        add(f"  [{r['video']}] {'ERROR' if g['has_event'] else 'CLEAN'}")
        for e in g["events"]:
            for line in wrap("    recorded: ",
                             f"{e['event_type']} -- {e['severity_means']}"):
                add(line)
        for line in wrap("    Q: ", r["qa"][0].get("question", "")):
            add(line)
        for line in wrap("    A: ", r["qa"][0].get("answer", "")):
            add(line)
    add("")

    add("-" * W)
    add("LIMITS")
    add("-" * W)
    add("")
    blind = max(len(pos), len(neg)) / max(len(ok), 1)
    add(f"  Guessing baseline {100 * blind:.0f}%: always answering "
        f"{'nothing went wrong' if len(neg) >= len(pos) else 'something went wrong'}.")
    add("  Report the two classes separately, never one accuracy figure.")
    add("")
    add("  No inter-rater agreement is published for these severity grades, and the")
    add("  paper describes a single annotator. A grade is one surgeon's judgement.")
    add("")
    add("  The generating model never saw video. These records show the pipeline")
    add("  turns annotation into truthful text, not that a model could see it.")

    out = Path(args.output) if args.output else (
        (path if path.is_dir() else path.parent) / "multibypass_report.txt")
    text = "\n".join(L) + "\n"
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out}  ({len(L)} lines)")
    print("PASS" if passed else f"ISSUES: {', '.join(fails)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
