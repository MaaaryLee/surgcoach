#!/usr/bin/env python3
"""Measure how interchangeable a batch's inferred_cause fields are, without a judge.

This exists because llm-rubric-v3's `rationale_score` spent itself on one
observation. Over the 295-record JIGSAWS batch it returned 2 on 43 records and 1 on
25, never 0, and 24 of the 25 deductions gave the same reason: "plausible but
generic". A 0-2 scale was carrying one bit, that bit was about our generator's
phrasing rather than the data's correctness, and it cost a GPU-hour and varied with
the judge model.

Genericity does not need a model. "Would this sentence read identically attached to
a different record?" is answerable from the text:

  unanchored   the cause contains no content word from its own recorded error type
               or its own action label, so nothing in it is specific to the record
               it explains. This is the structural version of what the judge was
               reporting in prose.
  reuse        share of the cause's 4-grams that also appear in another cause in
               the batch. Catches the hedge bank directly -- causes are assigned an
               opening by hash of the record seed, so of 68 causes ten open "This
               is what happens when" and eight "The usual cause of this".
  openings     how many causes share the same first five words.

None of this says a cause is wrong. An unanchored cause can be true, and an
anchored one can be nonsense. It says how much of the field is boilerplate, which
is a fact about the generator and belongs in a report about the generator.

    python3 scripts/cause_genericity.py outputs/event_qa_30298
    python3 scripts/cause_genericity.py outputs/event_qa_30298 -o cause_report.txt
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from localize_events import GESTURES
except Exception:  # noqa: BLE001 - a dataset without gesture codes still measures
    GESTURES = {}

WIDTH = 84
NGRAM = 4

# Words that carry no record-specific information, so their presence in a cause
# cannot anchor it to the record. Deliberately short: this is a stopword list for
# the anchoring test, not a judgement about writing.
STOP = set("""a an the this that these those it its is was were be been being are am
of in on at to for from with without by as into onto over under during before after
and or but not no nor so then than there here which who whom whose what when where
why how all any both each few more most other some such only own same too very can
will just should now if because while about against between through above below up
down out off again further once he she they them their his her theirs our ours you
your yours i me my mine we us likely usually typically often commonly generally
probably possibly perhaps maybe consistent pattern points follows result results
resulting cause caused causes causing due happens happen occur occurs occurred
occurring leads lead led make makes made had has have having did does do done
""".split())

# Referents no annotation in this project records. Rule 3.5 in qa-design-rules.md
# forbids these in the inference field too, and a hedge does not license one. This
# is a LEXICAL PRE-SCREEN, not the check: rule 5.2 says every pattern built by
# enumeration has had to be rewritten, so these are printed as candidates to read
# rather than counted as violations. The rule check itself is cause_check in
# llm-rubric-v4.md, where a model can read the sentence.
UNOBSERVABLE = re.compile(
    r"\b(?:grip(?:ping|ped)?|grasp(?:ing|ed)?\s+force|wrist|forearm|elbow|posture|"
    r"tremor|shak(?:e|y|ing)|hesitat\w*|rush\w*|distract\w*|attention|attentive|"
    r"inattenti\w*|focus(?:ed|ing)?|confidence|confident|unsure|uncertain(?:ty)?|"
    r"forgot|forgetting|intent(?:ion|ional)\w*|assum\w*|believ\w*|"
    r"fatigue[d]?|tired|nervous|anxious|careless|impatien\w*|misjudg\w*"
    # "intended" only when it is NOT modifying a geometric noun. "the intended
    # trajectory" names a direction and is legitimate; "the surgeon intended to"
    # asserts a mental state and is not. Measured before narrowing: all five uses
    # in the 295-record batch were "intended trajectory" or "intended path", so a
    # blanket \bintend\w*\b scored five false positives and no true ones -- the
    # case rule 5.3 says to delete rather than tune. Narrowed by shape instead of
    # deleted, so a real intent claim in a later batch still fires.
    r"|intend(?:s|ed|ing)?\b(?!\s+(?:trajector|path|route|target|direction|plane|"
    r"line|angle|course|position|orientation|entry|exit|site|depth))"
    r")\b",
    re.IGNORECASE)

WORD = re.compile(r"[a-z]+")


def content(text: str) -> set[str]:
    return {w for w in WORD.findall(text.lower()) if w not in STOP and len(w) > 2}


def ngrams(text: str, n: int = NGRAM) -> set[tuple[str, ...]]:
    toks = WORD.findall(text.lower())
    return {tuple(toks[i:i + n]) for i in range(max(len(toks) - n + 1, 0))}


def anchors_for(rec: dict) -> set[str]:
    """Content words that are specific to this record, from its own annotation."""
    g = rec.get("grounding") or {}
    bits = list(g.get("error_types") or [])
    for f in g.get("faults") or []:
        bits += list(f.get("error_types") or [])
    label = g.get("gesture") or ""
    bits.append(GESTURES.get(label, ""))
    bits.append(g.get("action_name") or "")
    return content(" ".join(b for b in bits if b))


def wrap(label: str, text: str) -> list[str]:
    import textwrap
    body = textwrap.wrap(" ".join(str(text).split()), WIDTH - len(label)) or [""]
    return [label + body[0]] + [" " * len(label) + b for b in body[1:]]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("batch", help="run directory holding qa_records.jsonl, or the file")
    ap.add_argument("-o", "--output", default=None,
                    help="default: cause_genericity.txt beside the records")
    ap.add_argument("--worst", type=int, default=12,
                    help="how many most-generic causes to print (default 12)")
    args = ap.parse_args()

    path = Path(args.batch)
    f = path / "qa_records.jsonl" if path.is_dir() else path
    recs = [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines()
            if l.strip()]
    recs = [r for r in recs if r.get("validation_status") == "valid" and r.get("qa")]

    items = []
    for r in recs:
        for qa in r.get("qa") or []:
            c = (qa.get("inferred_cause") or "").strip()
            if c:
                items.append((r, c))
    if not items:
        raise SystemExit(f"no inferred_cause fields in {f}")

    causes = [c for _, c in items]
    # A 4-gram is "shared" if it appears in more than one cause. Counted over the
    # set per cause so a phrase repeated inside one sentence does not inflate it.
    gram_docs: Counter = Counter()
    for c in causes:
        gram_docs.update(ngrams(c))
    openings = Counter(" ".join(WORD.findall(c.lower())[:5]) for c in causes)

    rows = []
    for rec, c in items:
        gs = ngrams(c)
        shared = sum(1 for g in gs if gram_docs[g] > 1)
        reuse = shared / len(gs) if gs else 0.0
        anch = anchors_for(rec)
        hit = anch & content(c)
        rows.append({
            "trial": rec.get("trial_id", "?"),
            "label": (rec.get("grounding") or {}).get("gesture") or "",
            "cause": c,
            "reuse": reuse,
            "anchored": bool(hit),
            "anchor_words": sorted(hit),
            "opening": " ".join(WORD.findall(c.lower())[:5]),
            "unobservable": sorted({m.group(0).lower()
                                    for m in UNOBSERVABLE.finditer(c)}),
        })

    n = len(rows)
    unanchored = [r for r in rows if not r["anchored"]]
    flagged = [r for r in rows if r["unobservable"]]
    mean_reuse = sum(r["reuse"] for r in rows) / n

    L: list[str] = []
    add = L.append
    add("INFERRED CAUSE GENERICITY")
    add("=" * WIDTH)
    add("")
    add(f"Batch    {path}")
    add(f"Causes   {n} non-empty inferred_cause fields, {len(set(causes))} distinct")
    add("")
    add("No judge model was used. Every figure below is computed from the text, so it")
    add("is identical on a rerun. This measures the GENERATOR's phrasing, not whether")
    add("any cause is correct -- nothing in the annotations records why anything")
    add("happened, so correctness here needs a surgeon and not a metric.")
    add("")
    add("-" * WIDTH)
    add("ANCHORING -- is the cause specific to its own record?")
    add("-" * WIDTH)
    add("")
    add("A cause is anchored if it contains a content word from its own recorded error")
    add("type or its own action label. An unanchored cause would read identically")
    add("attached to a different record, which is the structural form of the judge's")
    add('prose verdict "plausible but generic, applies to many errors of that type".')
    add("")
    add(f"  anchored     {n - len(unanchored):4d} of {n}"
        f"   ({(n - len(unanchored)) * 100 / n:.0f}%)")
    add(f"  unanchored   {len(unanchored):4d} of {n}"
        f"   ({len(unanchored) * 100 / n:.0f}%)   <- interchangeable as written")
    add("")
    add("-" * WIDTH)
    add("PHRASE REUSE -- how much of each cause appears in another cause")
    add("-" * WIDTH)
    add("")
    add(f"Share of each cause's {NGRAM}-grams that also occur in a different cause in")
    add("this batch.")
    add("")
    add(f"  mean reuse   {mean_reuse * 100:.0f}%")
    buckets = [(0.0, 0.1), (0.1, 0.25), (0.25, 0.5), (0.5, 1.01)]
    for lo, hi in buckets:
        k = sum(1 for r in rows if lo <= r["reuse"] < hi)
        add(f"  {lo * 100:3.0f}-{min(hi, 1.0) * 100:3.0f}%   {k:4d} causes")
    add("")
    add("Repeated openings. Causes are assigned an opening by hash of the record seed,")
    add("so this is the hedge bank showing through rather than the model converging.")
    add("")
    for op, k in openings.most_common(8):
        if k > 1:
            add(f"  {k:3d}  \"{op}...\"")
    add("")
    add("-" * WIDTH)
    add(f"UNOBSERVABLE REFERENTS -- {len(flagged)} causes to read")
    add("-" * WIDTH)
    add("")
    add("Rule 3.5 in qa-design-rules.md forbids claims about grip, wrists, tremor,")
    add("posture or state of mind, in the inference field too, and a hedge does not")
    add("license one. This is a LEXICAL pre-screen and will both over- and under-fire:")
    add("rule 5.2 says every pattern built by enumeration has needed rewriting. Treat")
    add("these as candidates to read. cause_check in llm-rubric-v4.md is the actual")
    add("check, because it reads the sentence.")
    add("")
    if not flagged:
        add("  none matched.")
    else:
        for r in flagged:
            add(f"  {r['trial']} {r['label']}   [{', '.join(r['unobservable'])}]")
            for line in wrap("      ", r["cause"]):
                add(line)
    add("")
    add("-" * WIDTH)
    add(f"MOST GENERIC -- unanchored first, then by reuse")
    add("-" * WIDTH)
    add("")
    add("Where to look if the generator's cause prompt is being tightened.")
    add("")
    rows.sort(key=lambda r: (r["anchored"], -r["reuse"]))
    for r in rows[:args.worst]:
        tag = "unanchored" if not r["anchored"] else \
            f"anchored on {', '.join(r['anchor_words'])}"
        add(f"  {r['trial']} {r['label']}   reuse {r['reuse'] * 100:.0f}%   {tag}")
        for line in wrap("      ", r["cause"]):
            add(line)
        add("")
    add("-" * WIDTH)
    add("WHAT THIS DOES NOT TELL YOU")
    add("-" * WIDTH)
    add("")
    add("Whether any of these causes is true. An anchored, unique, rule-clean cause can")
    add("still be the wrong explanation, and no figure in this report would move. The")
    add("causes need a reader who operates; this only says which ones are boilerplate.")

    out = Path(args.output) if args.output else (
        (path if path.is_dir() else path.parent) / "cause_genericity.txt")
    text = "\n".join(L) + "\n"
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out}")
    print(f"  {n} causes, {len(unanchored)} unanchored, mean reuse "
          f"{mean_reuse * 100:.0f}%, {len(flagged)} with unobservable referents")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
