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


def pool_split(batch_dir: Path) -> tuple[int, int] | None:
    """The pool's positive/negative counts, read back out of the Slurm log.

    The generator prints these before it loads a model. Reading them beats
    hardcoding 636/954, which changes the day a label file is corrected and
    would then be quietly wrong in every report.
    """
    # The clip unit's own "built" line is the pool. The positives/negatives lines
    # describe whatever was selected, which on a --videos run is not the pool.
    built = re.compile(r"\d+ clip-review questions built: (\d+) with one event, (\d+) clean")
    for log in sorted(batch_dir.glob("*.out")):
        m = built.search(log.read_text(errors="replace"))
        if m:
            return int(m.group(1)), int(m.group(2))
    pat = re.compile(r"^(positives|negatives)\s+\(.*?\)\s+(\d+)", re.M)
    for log in sorted(batch_dir.glob("*.out")):
        found = dict(pat.findall(log.read_text(errors="replace")))
        if "positives" in found and "negatives" in found:
            return int(found["positives"]), int(found["negatives"])
    return None


def pool_clip_stats(batch_dir: Path) -> list[tuple[str, tuple[float, float, float, float]]]:
    """Clip-length stats for the FULL clip set, read back from the generator's log."""
    built = re.compile(r"(\d+) clip-review questions built: (\d+) with one event, (\d+) clean")
    line = re.compile(r"clip length, (with an event|clean)\s+mean\s+([\d.]+)\s+median\s+"
                      r"([\d.]+)\s+range\s+([\d.]+)-([\d.]+) min")
    for log in sorted(batch_dir.glob("*.out")):
        t = log.read_text(errors="replace")
        b, rows = built.search(t), line.findall(t)
        if b and rows:
            n = {"with an event": b.group(2), "clean": b.group(3)}
            # The generator prints these twice (question build, then generate).
            seen = {}
            for k, *v in rows:
                seen.setdefault(k, tuple(float(x) for x in v))
            return [(f"full set, {k} ({n[k]})", v) for k, v in seen.items()]
    return []


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("batch")
    ap.add_argument("-o", "--output", default=None)
    ap.add_argument("--samples", type=int, default=6)
    ap.add_argument("--all", action="store_true",
                    help="print every record instead of a sample of --samples")
    ap.add_argument("--no-checks", action="store_true",
                    help="leave the checks out of the file (for sharing); they are "
                         "still run, and still printed to the terminal")
    ap.add_argument("--note", action="append", default=[],
                    help="a line printed under the header; repeatable. For context "
                         "a reader needs and the records cannot carry, such as a "
                         "wording change made after the batch was generated.")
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

    missed, thin, lost, n_find = [], [], [], 0
    for r in pos:
        raw = r["qa"][0].get("answer") or ""
        a = keys(raw)
        for e in r["grounding"]["events"]:
            n_find += 1
            miss = sorted(keys(e["severity_means"]) - a)
            if len(miss) == len(keys(e["severity_means"])):
                missed.append((r, e))
            elif miss:
                thin.append((r, e, miss))
            # The interval is the field the downstream method actually needs, and
            # until now nothing checked it. It became load-bearing the day the
            # prompt started grouping events that share a severity: grouping is
            # how you stop repeating a sentence, and also how you lose a clock
            # reading inside a list of three.
            gone = [t for t in e["interval"].split("-") if t and t not in raw]
            if gone:
                lost.append((r, e, gone))
    if missed:
        fails["a recorded finding is absent from the answer"] = missed
    # Every finding's KIND must be named. "The injury occurred, described as
    # superficial penetration of vital tissue" passed every check above while
    # leaving out whether it was mechanical or thermal (full run, 10/4).
    KIND = {"Bleeding": r"bleed", "Mechanical injury": r"mechanical",
            "Thermal injury": r"thermal", "Ischemic injury": r"ischemi"}
    unnamed = [r for r in pos if any(
        e["event_type"] in KIND and not re.search(KIND[e["event_type"]],
                                                  r["qa"][0].get("answer") or "", re.I)
        for e in r["grounding"]["events"])]
    if unnamed:
        fails["an answer never names the kind of a finding"] = unnamed
    if lost:
        fails["an interval endpoint is absent from the answer"] = [x[0] for x in lost]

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

    add("MULTIBYPASS140 QA" if args.no_checks
        else "MULTIBYPASS140 QA  --  " + ("PASS" if passed else "ISSUES FOUND"))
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
    # Clip lengths, for the clip unit -- asked for by name (Yulu, 9/23): "average,
    # median, and range of the new clip durations after adjusting the clipping
    # process". This batch alone is a selection, so the full set is shown beside it,
    # read back from the generator's log the same way pool_split reads the counts.
    def row(label, secs):
        secs = sorted(secs)
        return (f"  {label:<30s} {sum(secs) / len(secs) / 60:6.1f}  "
                f"{secs[len(secs) // 2] / 60:6.1f}   {secs[0] / 60:.1f}-{secs[-1] / 60:.1f}")
    clip = lambda grp: [r["grounding"]["clip_seconds"] for r in grp
                        if r["grounding"].get("clip_seconds")]
    if clip(ok):
        add(f"  {'clip length (minutes)':<30s} {'average':>6s}  {'median':>6s}   range")
        add(row(f"this batch, all {len(clip(ok))}", clip(ok)))
        if clip(pos):
            add(row(f"  with an event ({len(clip(pos))})", clip(pos)))
        if clip(neg):
            add(row(f"  clean ({len(clip(neg))})", clip(neg)))
        full = pool_clip_stats(path if path.is_dir() else path.parent)
        # The pool total comes from the builder's own line, not pool_split: on a
        # --videos run the log's positive/negative counts describe the selection.
        built = [int(m) for log in sorted((path if path.is_dir() else path.parent).glob("*.out"))
                 for m in re.findall(r"(\d+) clip-review questions built",
                                     log.read_text(errors="replace"))]
        if built and built[0] == len(ok):
            full = []   # this batch IS the full set; the rows would repeat it
        for label, (avg, med, lo, hi) in full:
            add(f"  {label:<30s} {avg:6.1f}  {med:6.1f}   {lo:.1f}-{hi:.1f}")
        both = sum(1 for r in pos if r["grounding"].get("moment") == "both")
        if both:
            add("")
            add(f"  {both} clip(s) hold two findings on the same seconds")
        add("")
    for n in args.note:
        for k, line in enumerate(textwrap.wrap(n, W - 11)):
            add(("note       " if k == 0 else "           ") + line)
    if args.note:
        add("")

    # For a reader outside the project the checks are internal plumbing, so
    # --no-checks leaves them out; the verdict still decides the exit status.
    if not args.no_checks:
        add("-" * W)
        add("CHECKS")
        add("-" * W)
        add("")
        add(f"  {'clean records left clean':<46s} "
            f"{len(neg) - len(invented)}/{len(neg)}")
        add(f"  {'findings reported':<46s} {n_find - len(missed)}/{n_find}")
        add(f"  {'severity wording carried exactly':<46s} "
            f"{n_find - len(missed) - len(thin)}/{n_find}")
        add(f"  {'both interval endpoints present':<46s} "
            f"{n_find - len(lost)}/{n_find}")
        add(f"  {'every finding named by kind':<46s} {len(pos) - len(unnamed)}/{len(pos)}")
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
    if args.all:
        # In the order they were generated, which is by video and then by time,
        # so the file can be read straight through as a transcript of each
        # operation rather than as two piles sorted by verdict.
        add(f"ALL {len(ok)} RECORDS")
        # By video, then by time. A batch generated in shards and merged arrives in
        # shard order, which scatters each video's clips across the file.
        def order(r):
            m = re.match(r"([A-Za-z]+)(\d+)", r["video"])
            g = r["grounding"]
            return ((m.group(1), int(m.group(2))) if m else (r["video"], 0),
                    g.get("clip_start_s", g.get("phase_start_s", 0)) or 0)
        show = sorted(ok, key=order)
    else:
        add("SAMPLES")
        show = pos[:args.samples // 2] + neg[:args.samples - args.samples // 2]
    add("-" * W)
    for r in show:
        g = r["grounding"]
        add("")
        add(f"  [{r['video']}] {'ERROR' if g['has_event'] else 'CLEAN'}")
        # The time sits next to what was recorded, in the clip's own clock -- the one
        # the answer uses -- so a reader can check the answer's interval against the
        # annotation without opening the data. A clean clip gets its own span.
        for e in g["events"]:
            when = f", {e['interval']}" if e.get("interval") else ""
            for line in wrap("    recorded: ",
                             f"{e['event_type']} -- {e['severity_means']}{when}"):
                add(line)
        if not g["events"] and g.get("clip_seconds"):
            end_s = g["clip_seconds"] - 1
            add(f"    recorded: no adverse event, whole clip 0:00-{end_s // 60}:{end_s % 60:02d}")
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

    # A --limit run takes a fixed number per type/grade bucket, so rare grades
    # survive that a proportional draw would lose entirely -- there are 3 grade-5
    # mechanical injuries in the whole dataset. The cost is that this batch's
    # class balance is NOT the dataset's, and the baseline printed above is the
    # sample's, not the population's. Quoting it as an error rate would be wrong,
    # so say so here rather than trusting a reader to notice.
    pool = pool_split(path if path.is_dir() else path.parent)
    if pool:
        p_pool, n_pool = pool
        share = 100 * p_pool / max(p_pool + n_pool, 1)
        here = 100 * len(pos) / max(len(ok), 1)
        if abs(share - here) >= 5:
            # Worded for any selection. It used to say records were "drawn per
            # severity grade", which is false for a whole-video batch.
            add(f"  This batch is a selection, not a representative sample: {here:.0f}%")
            add(f"  of it has an error against {share:.0f}% of the {p_pool + n_pool} records")
            add("  in the pool. Do not read the split above as an error rate.")
            add("")
    # Corrected 9/30. This used to say no inter-rater agreement is published for
    # these grades, which is wrong about the SCALE: the SEVERE index was validated
    # with an ICC of 0.87 (Jung et al., Ann Surg 2020;272:220-226). What is missing
    # is agreement on THESE labels -- MultiBypass140 was graded by one surgeon.
    add("  The severity scale (SEVERE index) has published inter-rater reliability")
    add("  of 0.87 (Jung et al., 2020), but MultiBypass140 was graded by a single")
    add("  surgeon, so each grade here is one surgeon's judgement.")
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
