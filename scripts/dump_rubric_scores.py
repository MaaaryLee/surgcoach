#!/usr/bin/env python3
"""Readable report from a rubric_scores.jsonl, for review rather than for parsing.

score_rubric.py prints a four-line summary and writes one JSON row per record. That
is enough to know a run finished and not enough to discuss it: the summary hides
which records were marked down, and the JSONL hides the answers the scores refer to.
This joins the two and sorts by what needs attention.

Reads the batch's qa_records.jsonl alongside the scores, so a marked-down record can
be shown with the text that earned the mark.

    python3 scripts/dump_rubric_scores.py outputs/event_qa_30298
    python3 scripts/dump_rubric_scores.py outputs/event_qa_30298 -o notes.txt
"""
from __future__ import annotations

import argparse
import json
import textwrap
from collections import Counter
from pathlib import Path
from typing import Any

WIDTH = 84

# The order the rubric defines, which is also least to most subjective. Kept explicit
# rather than read from the first row's keys, so a run that dropped a domain shows a
# gap instead of silently reporting three domains as if there were three.
DOMAINS = ("label_score", "localization_score", "scope_score", "rationale_score")

# Which domains can be checked against something, and which cannot. This is the whole
# reason the rubric forbids summing them, so the report states it rather than assuming
# the reader remembers.
GROUND_TRUTH = {
    "label_score": "verifiable -- the recorded error type is in the judge's prompt",
    "localization_score": "verifiable -- which occurrence went wrong is in the prompt",
    "scope_score": "verifiable -- whether a claim exceeds the annotations is checkable",
    "rationale_score": "NOT verifiable -- one model's opinion of another's reasoning",
}


def load(path: Path, scores_name: str = "rubric_scores.jsonl"
         ) -> tuple[list[dict], dict[str, dict]]:
    d = path if path.is_dir() else path.parent
    scores_f = Path(scores_name)
    if not scores_f.is_absolute() and not scores_f.exists():
        scores_f = d / scores_name
    if not scores_f.exists():
        raise SystemExit(f"no {scores_name} under {d}")
    scores = [json.loads(l) for l in scores_f.read_text(encoding="utf-8").splitlines()
              if l.strip()]
    records: dict[str, dict] = {}
    recs_f = d / "qa_records.jsonl"
    if recs_f.exists():
        for l in recs_f.read_text(encoding="utf-8").splitlines():
            if l.strip():
                r = json.loads(l)
                records[r["qa_id"]] = r
    return scores, records


def wrap(label: str, text: str) -> list[str]:
    """Label on the first line, continuation aligned under the text."""
    body = textwrap.wrap(" ".join(str(text).split()), WIDTH - len(label)) or [""]
    return [label + body[0]] + [" " * len(label) + b for b in body[1:]]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("batch", help="a run directory containing rubric_scores.jsonl")
    ap.add_argument("-o", "--output", default=None,
                    help="default: rubric_report.txt beside the scores")
    # A batch scored twice -- two rubric versions, two judges -- has two score files
    # beside one set of records, and reading the wrong one silently produces a report
    # labelled for a run it does not describe. That happened once: a report written to
    # rubric_report_v3.txt was byte-identical to the v2 one, because only the output
    # name had changed.
    ap.add_argument("--scores", default="rubric_scores.jsonl",
                    help="which scores file to read, if the batch was scored more "
                         "than once (default: rubric_scores.jsonl)")
    args = ap.parse_args()

    path = Path(args.batch)
    scores, records = load(path, args.scores)
    out_dir = path if path.is_dir() else path.parent
    out_f = Path(args.output) if args.output else out_dir / "rubric_report.txt"

    L: list[str] = []
    add = L.append

    judges = sorted({s.get("judge_model") for s in scores if s.get("judge_model")})
    rubrics = sorted({s.get("rubric") for s in scores if s.get("rubric")})
    gen = sorted({(r.get("model") or {}).get("model_id")
                  for r in records.values()} - {None})

    add("RUBRIC SCORES")
    add("=" * WIDTH)
    add("")
    add(f"Batch      {out_dir}")
    add(f"Scores     {args.scores}")
    add(f"Records    {len(scores)} scored")
    add(f"Generator  {', '.join(gen) or 'unknown'}")
    add(f"Judge      {', '.join(judges) or 'unknown'}")
    add(f"Rubric     {', '.join(rubrics) or 'unknown'}")
    add("")
    add("The judge is not the model that wrote the answers, and that is a requirement")
    add("rather than hygiene. Three of the four domains have the ground truth in the")
    add("judge's prompt, so for those the judge is verifying and its identity barely")
    add("matters. rationale_score has nothing to check against: a model judging its own")
    add("output would find its own reasoning plausible, having drawn on the same priors")
    add("to write it, and the number would measure self-agreement while reading like")
    add("evidence.")
    add("")

    unparseable = [s for s in scores if s["scores"].get("_parse_failed")]
    ok = [s for s in scores if not s["scores"].get("_parse_failed")]

    add("-" * WIDTH)
    add("PER DOMAIN")
    add("-" * WIDTH)
    add("")
    add("Do not add these together. A low localization_score is a defect in the record;")
    add("a low rationale_score is a flag for human review. They are not commensurable,")
    add("and a single figure would average a fact with an opinion.")
    add("")
    for d in DOMAINS:
        vals = [s["scores"].get(d) for s in ok]
        nums = [v for v in vals if isinstance(v, int)]
        nulls = sum(1 for v in vals if v is None)
        add(f"{d}")
        add(f"  {GROUND_TRUTH[d]}")
        if not nums:
            add(f"  no numeric scores ({nulls} abstained)")
            add("")
            continue
        dist = Counter(nums)
        add(f"  mean {sum(nums)/len(nums):.2f} over {len(nums)} scored"
            + (f", {nulls} abstained" if nulls else ""))
        add(f"  2 (good) {dist[2]:<5d} 1 (partial) {dist[1]:<5d} 0 (wrong) {dist[0]}")
        # label_score gets sliced by whether there was anything to report. A record
        # with no recorded fault scores 2 for correctly saying so, which is right but
        # tests nothing -- on the JIGSAWS batch 227 of 295 are that case, and they
        # dominate the mean. Three rubric drafts asked the judge to return null on
        # them instead and it scored 2 every time, which is a defensible reading of
        # its own criteria. So the split is computed here rather than requested there.
        if d == "label_score":
            for tag, subset in (("records WITH a recorded finding",
                                 [x for x in ok if x.get("has_fault")]),
                                ("records with none (nothing to report)",
                                 [x for x in ok if not x.get("has_fault")])):
                sub = [x["scores"].get(d) for x in subset]
                sn = [v for v in sub if isinstance(v, int)]
                if not sn:
                    add(f"    {tag}: {len(subset)} records, none scored")
                    continue
                sd = Counter(sn)
                add(f"    {tag}: mean {sum(sn)/len(sn):.2f} over {len(sn)}"
                    f"   2:{sd[2]} 1:{sd[1]} 0:{sd[0]}")
            add("    The first line is the informative one. The second is a check that")
            add("    the model does not invent a finding where there is none.")
        add("")

    if unparseable:
        add(f"{len(unparseable)} records produced no parseable JSON after retries. Those are")
        add("judge failures, not record failures, and are excluded from the means above.")
        add("")

    # Abstentions are a feature of the rubric, not a gap in the run, and the arithmetic
    # is worth showing: on a locate batch the count should equal the clean records,
    # because a clean record has no inferred_cause for rationale_score to rate.
    n_null = sum(1 for s in ok if s["scores"].get("rationale_score") is None)
    if n_null:
        clean = sum(1 for s in ok if not s.get("has_fault"))
        add(f"{n_null} of {len(ok)} records abstained on rationale_score. There are {clean}")
        add("records with no recorded fault, and a record with no fault carries no")
        if n_null == clean:
            add("inferred_cause -- so the two figures agreeing is the expected result, and")
            add("the abstentions are correct rather than missing data.")
        else:
            add(f"inferred_cause. Those two figures should match and do not ({n_null} vs")
            add(f"{clean}), which is worth looking into before trusting this domain.")
        add("")

    flagged: list[tuple[str, str, int, dict]] = []
    for s in ok:
        for d in DOMAINS:
            v = s["scores"].get(d)
            if isinstance(v, int) and v <= 1:
                flagged.append((s["trial_id"], d, v, s))

    add("-" * WIDTH)
    add(f"MARKED DOWN: {len(flagged)} domain scores at 0 or 1")
    add("-" * WIDTH)
    add("")
    if not flagged:
        add("None. Read that against the self-test result in the job log: a judge that")
        add("scores everything 2 is indistinguishable from a clean batch unless it")
        add("demonstrably failed the deliberately broken records first.")
    else:
        add("Ordered by severity then domain. A 0 is a claim contradicted by the")
        add("annotations; a 1 is partial, vague or over-reaching.")
        add("")
        # 0 before 1, and within a score the verifiable domains first -- a wrong
        # localization is a defect to fix, a weak rationale is a question to ask a
        # surgeon, and reading them in that order puts the actionable ones on top.
        flagged.sort(key=lambda f: (f[2], DOMAINS.index(f[1]), f[0]))
        for trial, d, v, s in flagged:
            rec = records.get(s["qa_id"]) or {}
            qa = (rec.get("qa") or [{}])[0]
            add("")
            add(f"  {trial}   {s.get('gesture') or ''}   {d} = {v}")
            for line in wrap("    A: ", qa.get("answer", "(record not found)")):
                add(line)
            if qa.get("inferred_cause"):
                for line in wrap("    cause: ", qa["inferred_cause"]):
                    add(line)
            # evaluator_notes is the key the rubric asks for -- "one sentence
            # naming the main reason for any deduction". Guessing at "notes" printed
            # nothing, and the difference mattered: without the judge's stated reason
            # the marked-down list invites the reader to infer one, and the first
            # inference drawn from this batch was wrong.
            note = (s["scores"].get("evaluator_notes") or s["scores"].get("notes")
                    or s["scores"].get("note"))
            if note:
                for line in wrap("    judge: ", note):
                    add(line)
    add("")

    unc = Counter()
    for s in ok:
        for u in s["scores"].get("uncertain") or []:
            unc[u] += 1
    if unc:
        add("-" * WIDTH)
        add("ABSTENTIONS BY DOMAIN")
        add("-" * WIDTH)
        add("")
        add("The rubric gives the judge an explicit way to decline rather than guess.")
        for k, n in unc.most_common():
            add(f"  {k}: {n}")
        add("")

    add("-" * WIDTH)
    add("WHAT THIS DOES NOT TELL YOU")
    add("-" * WIDTH)
    add("")
    add("rationale_score is one language model's opinion of another's clinical")
    add("reasoning. A 2 there means the inferred cause reads as plausible, not that it")
    add("is correct -- nothing in the annotations records why anything happened. Those")
    add("claims still need a reader who operates. The scores above put them in a")
    add("sensible order to read; they do not substitute for reading them.")
    add("")
    add("The regex checker in scripts/check_event_qa.py catches a different class of")
    add("defect and neither subsumes the other. Run both.")

    text = "\n".join(L) + "\n"
    out_f.write_text(text, encoding="utf-8")
    print(f"wrote {out_f}")
    print(f"  {len(scores)} records, {len(L)} lines, {len(text)} chars, "
          f"{len(flagged)} marked down")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
