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

# The order the rubric defines. Kept explicit rather than read from the first row's
# keys, so a run that dropped a domain shows a gap instead of silently reporting two
# domains as if there were two.
DOMAINS = ("label_score", "localization_score", "scope_score")

# v4 replaced the fourth 0-2 domain with a rule check that returns a word. Scores
# files from v2 and v3 still exist beside records in this repo and are still quoted in
# write-ups, so this reads either shape rather than crashing or silently dropping a
# column. Which shape it found goes in the header, because a report that does not say
# is a report someone will compare across rubric versions by accident.
CAUSE_FIELD = "cause_check"
CAUSE_VALUES = ("contradicts", "unobservable", "advice", "ok")
LEGACY_RATIONALE = "rationale_score"

CAUSE_MEANING = {
    "ok": "broke none of the three rules -- NOT a judgement that the cause is right",
    "unobservable": "claims grip, wrist, tremor, posture or state of mind (rule 3.5)",
    "contradicts": "inconsistent with the recorded fault, or explains a different one",
    "advice": "says what should have been done instead (rule 3.6)",
}

# Every v4 check has its ground truth in the judge's prompt. That is the point of the
# version: the one check that did not is gone.
GROUND_TRUTH = {
    "label_score": "verifiable -- what the annotation records is in the judge's prompt",
    "localization_score": "verifiable -- which occurrence went wrong is in the prompt",
    "scope_score": "verifiable -- whether a claim exceeds the annotations is checkable",
    "rationale_score": "NOT verifiable -- one model's opinion of another's reasoning "
                       "(removed in rubric v4)",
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

    # Find-it-in-the-recording batches (CholecT50, MultiBypass140 --unit locate) ask
    # when something happened, not whether anything went wrong: every record has
    # something recorded to report, and none has a cause.
    locate_only = bool(scores) and all(
        str(s.get("qa_id", "")).startswith("ct50_") or "_locate_" in str(s.get("qa_id", ""))
        for s in scores)
    has_cause = any(CAUSE_FIELD in s["scores"] for s in scores) and not locate_only
    has_legacy = any(LEGACY_RATIONALE in s["scores"] for s in scores)
    shape = " + ".join(
        [s for s in ("v4 (three scores + cause_check)" if has_cause else "",
                     "v2/v3 (four scores, incl. rationale_score)" if has_legacy else "")
         if s]) or "unrecognised"

    add("RUBRIC SCORES")
    add("=" * WIDTH)
    add("")
    add(f"Batch      {out_dir}")
    add(f"Scores     {args.scores}")
    add(f"Records    {len(scores)} scored")
    add(f"Generator  {', '.join(gen) or 'unknown'}")
    add(f"Judge      {', '.join(judges) or 'unknown'}")
    add(f"Rubric     {', '.join(rubrics) or 'unknown'}")
    add(f"Shape      {shape}")
    add("")
    if has_cause:
        add("Every check in this run has its ground truth in the judge's prompt, so the")
        add("judge is verifying rather than opining and its identity affects")
        add("reproducibility rather than validity. That is what rubric v4 changed: the")
        add("one domain without ground truth, rationale_score, is gone. It rated whether")
        add("an inferred cause was plausible, which nothing in an annotation records.")
    else:
        add("This run used a rubric with rationale_score, which has nothing to check")
        add("against: a model judging its own output would find its own reasoning")
        add("plausible, having drawn on the same priors to write it. Read that domain as")
        add("one model's opinion. Rubric v4 removed it -- see rubric-history.md for the")
        add("measurements that decided it.")
    add("")

    unparseable = [s for s in scores if s["scores"].get("_parse_failed")]
    ok = [s for s in scores if not s["scores"].get("_parse_failed")]

    add("-" * WIDTH)
    add("PER DOMAIN")
    add("-" * WIDTH)
    add("")
    add("Do not add these together. A single figure would hide which check failed, and")
    add("they are not interchangeable: a localization deduction is the wrong occurrence")
    add("named, a scope deduction is a sentence that needs deleting.")
    add("")
    all_abstained = {d for d in DOMAINS
                     if ok and all(s["scores"].get(d) is None for s in ok)}
    for d in (*DOMAINS, *((LEGACY_RATIONALE,) if has_legacy else ())):
        vals = [s["scores"].get(d) for s in ok]
        nums = [v for v in vals if isinstance(v, int)]
        nulls = sum(1 for v in vals if v is None)
        add(f"{d}")
        if d in all_abstained:
            add("  not applicable to this batch -- the judge abstained on every")
            add("  record, as the ground-truth block instructs when there is no")
            add("  occurrence to choose between -- the question names the unit, or the")
            add("  clip is cut to hold a single moment, whose time is graded under")
            add("  label_score instead")
        else:
            add(f"  {GROUND_TRUTH[d]}")
        if not nums:
            add(f"  no numeric scores ({nulls} abstained)")
            add("")
            continue
        dist = Counter(nums)
        add(f"  mean {sum(nums)/len(nums):.2f} over {len(nums)} scored"
            + (f", {nulls} abstained" if nulls else ""))
        if max(nums) > 2:   # v5's 1-5 scale
            add("  " + "  ".join(f"{k}: {dist[k]}" for k in (5, 4, 3, 2, 1)) + "   (3 or below is a defect)")
        else:
            add(f"  2 (good) {dist[2]:<5d} 1 (partial) {dist[1]:<5d} 0 (wrong) {dist[0]}")
        # label_score gets sliced by whether there was anything to report. A record
        # with no recorded fault scores 2 for correctly saying so, which is right but
        # tests nothing -- on the JIGSAWS batch 227 of 295 are that case, and they
        # dominate the mean. Three rubric drafts asked the judge to return null on
        # them instead and it scored 2 every time, which is a defensible reading of
        # its own criteria. So the split is computed here rather than requested there.
        if d == "label_score" and locate_only:
            add("    Every record asks when something recorded happens, so every one has")
            add("    something to report: what it is and its exact time span.")
        elif d == "label_score":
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
    # A v4 run makes two calls per record with a cause. The second can fail while the
    # first succeeds, which costs the cause column and nothing else -- worth saying
    # rather than letting the reader read a missing value as "no cause".
    cause_failed = [s for s in ok if s["scores"].get("_cause_parse_failed")]
    if cause_failed:
        add(f"{len(cause_failed)} records scored on the answer but returned no parseable")
        add("cause verdict. The three scores for those stand; only cause_check is")
        add("missing, and it is missing because of the judge rather than the record.")
        add("")

    clean = sum(1 for s in ok if not s.get("has_fault"))

    # cause_check counted per value, never averaged: there is no order between the
    # three rules, so a mean would invent one. "ok" is not 2 and "advice" is not 0.
    if has_cause:
        counts: Counter = Counter()
        for s in ok:
            v = s["scores"].get(CAUSE_FIELD)
            counts[v if isinstance(v, str) and v in CAUSE_VALUES
                   else ("null" if v in (None, "null") else f"unrecognised ({v!r})")] += 1
        add("-" * WIDTH)
        add("CAUSE CHECK")
        add("-" * WIDTH)
        add("")
        add("Three rules applied to inferred_cause, not a score. A non-ok value is a")
        add("defect to fix in the record, the same standing as a scope deduction.")
        add("")
        for k in (*CAUSE_VALUES, "null"):
            if k in counts:
                why = CAUSE_MEANING.get(
                    k, "no inferred_cause -- correct for a record with no fault")
                add(f"  {k:14s} {counts[k]:4d}   {why}")
        for k, n in counts.items():
            if k not in CAUSE_VALUES and k != "null":
                add(f"  {k:14s} {n:4d}   not a value the rubric defines -- check the "
                    f"judge output")
        add("")
        broke = sum(n for k, n in counts.items() if k in CAUSE_VALUES and k != "ok")
        graded = sum(n for k, n in counts.items() if k in CAUSE_VALUES)
        if graded:
            add(f"{broke} of {graded} graded causes broke a rule.")
        add("")
        add("What this does NOT say: whether any cause is the right explanation. Nothing")
        add("in the annotations records why anything happened, so no model in this")
        add("pipeline can answer that -- a surgeon has to. For how much of the cause")
        add("text is boilerplate, run scripts/cause_genericity.py, which measures it")
        add("from the text with no judge and no run-to-run variance.")
        add("")

    # Abstentions are a feature of the rubric, not a gap in the run, and the arithmetic
    # is worth showing: the count should equal the clean records, because a clean record
    # has no inferred_cause to check.
    null_field = LEGACY_RATIONALE if has_legacy else CAUSE_FIELD
    n_null = sum(1 for s in ok
                 if s["scores"].get(null_field) in (None, "null"))
    # A batch generated without any inferred_cause field -- MultiBypass140 is one --
    # has every row null, and comparing that against the clean-record count is
    # meaningless. The arithmetic below only means something where SOME records
    # carry a cause. Without this the report cried "74 vs 26, worth looking into"
    # about a batch that is working exactly as designed.
    if n_null == len(ok) and ok:
        add(f"No record in this batch carries an inferred_cause, so {null_field} is")
        add("null throughout. That is the design, not missing data: this dataset")
        add("records nothing about why anything happened, so the field was removed")
        add("rather than filled with guesses.")
        add("")
    elif n_null:
        add(f"{n_null} of {len(ok)} records have no cause to check ({null_field}).")
        add(f"There are {clean} records with no recorded fault, and a record with no")
        if n_null == clean:
            add("fault carries no inferred_cause -- so the two figures agreeing is the")
            add("expected result, and these are correct rather than missing data.")
        else:
            add(f"fault carries no inferred_cause. Those two figures should match and do")
            add(f"not ({n_null} vs {clean}), which is worth looking into before trusting")
            add("this column.")
        add("")

    # Everything the judge marked, across both shapes. cause_check lands here too: a
    # broken rule is a defect in the record, so it belongs in the list someone reads
    # to fix records rather than in a column they skim.
    ALL_FIELDS = (*DOMAINS, CAUSE_FIELD, LEGACY_RATIONALE)

    # v5 scores 1-5, where 3 or below is a defect; v2-v4 score 0-2, where 1 or below is.
    defect_max = 3 if any(isinstance(x["scores"].get(d), int) and x["scores"].get(d) > 2
                          for x in ok for d in DOMAINS) else 1

    def severity(field: str, value: Any) -> int | None:
        """Lower sorts first. None means not a deduction."""
        if field == CAUSE_FIELD:
            if isinstance(value, str) and value in CAUSE_VALUES and value != "ok":
                # A cause that contradicts the record is worse than one that coaches.
                return {"contradicts": 0, "unobservable": 0, "advice": 1}[value]
            return None
        if isinstance(value, int) and value <= defect_max:
            return value
        return None

    flagged: list[tuple[int, int, str, str, Any, dict]] = []
    for s in ok:
        for d in ALL_FIELDS:
            if d not in s["scores"]:
                continue
            sev = severity(d, s["scores"].get(d))
            if sev is not None:
                flagged.append((sev, ALL_FIELDS.index(d), s["trial_id"], d,
                                s["scores"].get(d), s))

    add("-" * WIDTH)
    add(f"MARKED DOWN: {len(flagged)} checks the judge marked")
    add("-" * WIDTH)
    add("")
    if not flagged:
        add("None. Read that against the self-test result in the job log: a judge that")
        add("scores everything 2 is indistinguishable from a clean batch unless it")
        add("demonstrably failed the deliberately broken records first.")
    else:
        add("Ordered by severity then domain. A 0 is a claim contradicted by the")
        add("annotations; a 1 is partial, vague or over-reaching. A cause_check value")
        add("other than ok names the rule the inferred cause broke.")
        add("")
        # Worst first, and within a severity the rubric's own field order, so the
        # records needing an edit sort above the ones needing a conversation.
        flagged.sort(key=lambda f: (f[0], f[1], f[2]))
        for _sev, _ord, trial, d, v, s in flagged:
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
            if d == CAUSE_FIELD:
                # Prompt B's own note. Falling back to prompt A's would print a
                # reason written about the answer beside a finding about the cause.
                note = s["scores"].get("cause_notes")
            else:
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
    add("Whether the inferred causes are TRUE. Nothing in the annotations records why")
    add("anything happened, so no check above touches it. Rubric v4 removed the score")
    add("that implied otherwise: rationale_score rated causes as plausible, and over")
    add("the 295-record JIGSAWS batch 24 of its 25 deductions gave one reason,")
    add("\"plausible but generic\", which is a fact about our generator's phrasing.")
    add("cause_check replaces it with three rules that have decidable answers. The")
    add("causes still need a reader who operates.")
    add("")
    add("Whether a model could find these findings in VIDEO. The generating model never")
    add("saw a frame; it turned an annotation into text. That is the claim these numbers")
    add("support, and it is weaker than the one a benchmark paper would be read as")
    add("making.")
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
