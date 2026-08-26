#!/usr/bin/env python3
"""Dump an event QA batch as readable text -- no comparison, just the records.

For sending to a reviewer who asked for raw text rather than screenshots. Writes
the file itself with an explicit encoding rather than relying on a shell redirect:
on Windows, Python's stdout defaults to cp1252 when redirected, which silently
produced a file that would not decode as UTF-8 the first time this was needed.

Each record shows the question, the answer, the model's own account of what it
inferred, and the measurement the question was built from -- so a reviewer can
check the answer against its evidence without opening the JSONL or the video.

    python3 scripts/dump_event_qa.py outputs/event_qa_core_8-4-2026
    python3 scripts/dump_event_qa.py outputs/event_qa_core_8-4-2026 -o samples.txt
"""
from __future__ import annotations

import argparse
import json
import textwrap
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_event_qa import WATCH, check_batch, check_record


def phrase_shares(recs: list[dict]) -> list[tuple[str, float]]:
    """Share of answers containing each tracked phrase, worst first.

    Reported so a clean batch says what its numbers actually are rather than only
    that it passed -- "no issues" is much less informative than "25%".
    """
    import re as _re
    answers = [str((r["qa"][0] if isinstance(r["qa"], list) else r["qa"]).get("answer", ""))
               for r in recs if r.get("validation_status") == "valid" and r.get("qa")]
    if not answers:
        return []
    out = [(label, sum(1 for a in answers if _re.search(pat, a, _re.I)) / len(answers))
           for label, pat in WATCH.items()]
    return sorted(out, key=lambda kv: -kv[1])

WIDTH = 84

KINDS = {
    "error": "an error a human reviewer recorded while watching the video, at that span",
    "locate": "a repeated gesture, named by no timestamp or ordinal, where the answer"
              "\n                        must say which occurrence went wrong or that "
              "none did",
    "outlier": "a gesture that took far longer than the strongest recorded attempts at it",
    "wandering": "a span where the instrument travelled much further than in those attempts",
    # Retired: no measurable relationship to the graded scores. Kept here so an
    # older batch containing them still prints a description rather than
    # "(undocumented kind)".
    "repetition": "a step returned to more often than the strongest attempts need"
                  "  [RETIRED: rho +0.04 against the trial scores]",
    "economy": "total gesture count against the task median, as a closed choice"
               "  [RETIRED: rho +0.05]",
    "clean": "a span completed faster than the strongest attempts"
             "  [RETIRED: rho +0.05]",
}
RETIRED = {"repetition", "economy", "clean"}


def wrap(label: str, text: str) -> str:
    return textwrap.fill(f"{label}{text}", WIDTH, subsequent_indent=" " * len(label))


# The worked example under "HOW TO READ THE TIMESTAMP", computed from the batch being
# dumped rather than hardcoded. An earlier version pasted one JIGSAWS trial's numbers
# in, which meant a SAR-RARP50 report illustrated itself with gesture ids that do not
# exist in that dataset -- and would have gone stale the moment a batch was regenerated.
def _t(span: str) -> float:
    """Seconds from '0:43.4', or a bare frame number from '11729'."""
    span = span.strip()
    if ":" in span:
        m, s = span.split(":")
        return int(m) * 60 + float(s)
    return float(span)


def pick_example(recs: list[dict]) -> str | None:
    """A trial worth walking through: several records, at least one of them faulty.

    Prefers Needle_Passing_B002 when present, because that is the trial review asked
    about twice and the one the explanation was written against.
    """
    by_trial: dict[str, list[dict]] = defaultdict(list)
    for r in recs:
        by_trial[r["trial_id"]].append(r)
    usable = {t: g for t, g in by_trial.items()
              if len(g) >= 2 and any((r.get("grounding") or {}).get("faults") for r in g)
              and all(r.get("span") for r in g)}
    if not usable:
        return None
    if "Needle_Passing_B002" in usable:
        return "Needle_Passing_B002"
    return max(usable, key=lambda t: (len(usable[t]), t))


def example_block(recs: list[dict], trial: str, noun: str) -> list[str]:
    """The timeline, the per-occurrence table, and the faults in time order."""
    group = sorted((r for r in recs if r["trial_id"] == trial),
                   key=lambda r: (r.get("grounding") or {}).get("gesture") or "")
    out: list[str] = []
    spans = [(_t(r["span"].split("-")[0]), _t(r["span"].split("-")[1])) for r in group]
    lo, hi = min(a for a, _ in spans), max(b for _, b in spans)
    if hi <= lo:
        return out
    W = 62

    def col(t: float) -> int:
        return int((t - lo) / (hi - lo) * (W - 1))

    out.append(f"Worked example: {trial}, every record it produced, on one clock.")
    out.append("")
    for r, (a, b) in zip(group, spans):
        g = r["grounding"] or {}
        row = [" "] * W
        for i in range(col(a), col(b) + 1):
            row[i] = "-"
        row[col(a)], row[col(b)] = "[", "]"
        for f in g.get("faults") or []:
            fs = f.get("span") or f"{f.get('start_frame')}-{f.get('end_frame')}"
            fa, fb = (_t(x) for x in fs.split("-"))
            for i in range(col(fa), max(col(fb), col(fa)) + 1):
                row[i] = "#"
        out.append(f"  {(g.get('gesture') or g.get('action_name') or '?')[:6]:<7s}"
                   f"{''.join(row)}")
    out.append("")
    out.append(f"  [---] all occurrences of one {noun}       # a faulty occurrence")
    out.append("  A bar opening with # means its FIRST occurrence was the faulty one.")
    out.append("")
    out.append(f"Every occurrence, clean ones included -- these are not in the records")
    out.append("themselves, which list only the faults:")
    out.append("")
    for r in group:
        g = r["grounding"] or {}
        name = g.get("gesture") or g.get("action_name") or "?"
        n = g.get("occurrences") or 0
        fa = {f["index"]: f for f in g.get("faults") or []}
        out.append(f"  {name}  --  {n} occurrences, span {r['span']}")
        for i in range(1, n + 1):
            f = fa.get(i)
            if f:
                sp = f.get("span") or f"frames {f.get('start_frame')}-{f.get('end_frame')}"
                what = "; ".join(f.get("error_types") or []) or "error recorded"
                out.append(f"      {i}/{n}   {sp:<20s} {what}")
            else:
                out.append(f"      {i}/{n}   {'(no span -- clean)':<20s} clean")
        out.append("")
    ordered = []
    for r in group:
        g = r["grounding"] or {}
        name = g.get("gesture") or g.get("action_name") or "?"
        for f in g.get("faults") or []:
            sp = f.get("span") or f"{f.get('start_frame')}-{f.get('end_frame')}"
            what = "; ".join(f.get("error_types") or []) or "error recorded"
            ordered.append((_t(sp.split("-")[0]), sp, name, f["index"],
                            g.get("occurrences"), what))
    if ordered:
        out.append("The faults alone, in time order. This is what a single record cannot")
        out.append(f"show you, because each record sees one {noun} only:")
        out.append("")
        for _, sp, name, i, n, what in sorted(ordered):
            out.append(f"  {sp:<20s} {name:<7s} occurrence {i} of {n}   {what}")
        out.append("")
    return out


def evidence_line(grounding: dict) -> str:
    """The measurement in one line, whichever kind of event it came from."""
    g = grounding or {}
    # Locate records first: their grounding also carries "occurrences", which the
    # retired repetition question used with a different meaning, so shape matters
    # more than key presence here.
    if "faults" in g:
        n = g.get("occurrences", 0)
        faults = g.get("faults") or []
        # SAR-RARP50 names the action differently and describes a fault differently.
        # Its labels are binary, so a fault has no error type to print; what it has
        # instead is how many separate error episodes the instance contained and how
        # many 5 Hz samples they covered. And there is one source per dataset rather
        # than a list of annotator files.
        label = g.get("gesture") or g.get("action_name") or "the action"
        source = ", ".join(g.get("source_files", [])) or g.get("source", "")
        if not faults:
            return f"{label} occurs {n} times; none marked as an error, in {source}"
        if "span" in faults[0]:
            parts = ", ".join(
                f"occurrence {f['index']} ({f['span']}): {'; '.join(f['error_types'])}"
                for f in faults)
        else:
            parts = ", ".join(
                f"occurrence {f['index']} (frames {f['start_frame']}-{f['end_frame']}): "
                f"{f['episodes']} episode{'s' if f['episodes'] != 1 else ''}, "
                f"{f['error_samples']} samples"
                for f in faults)
        # Name the clean ones rather than leaving them to subtraction. This line listed
        # only the faults, so "occurs 3 times" followed by two entries made a reader
        # look for a missing third -- asked at review, and a fair question: the absent
        # occurrence and an occurrence we failed to print look identical on the page.
        clean = [i for i in range(1, n + 1)
                 if i not in {f["index"] for f in faults}]
        if clean:
            which = ", ".join(str(i) for i in clean)
            tail = (f" No error recorded for occurrence{'s' if len(clean) > 1 else ''} "
                    f"{which}, which is why {'they are' if len(clean) > 1 else 'it is'} "
                    f"not listed above.")
        else:
            tail = " Every occurrence is listed, because every one carries an error."
        return (f"{label} occurs {n} times. {parts}.{tail} "
                f"Recorded in {source}")
    if g.get("error_types"):
        # Provenance first: the error type is the fact the question rests on, and the
        # source file makes any record traceable back to the exact annotation row.
        s = " + ".join(g["error_types"])
        s += f", recorded in {', '.join(g['source_files'])}"
        s += f"; gesture {g.get('gesture')}, frames {g.get('start_frame')}-{g.get('end_frame')}"
        if g.get("duration_s") and g.get("expert_median_s"):
            s += (f"; span ran {g['duration_s']:.1f}s against a "
                  f"{g['expert_median_s']:.1f}s median")
        return s
    if "duration_s" in g and "expert_median_s" in g:
        s = f"{g['duration_s']:.1f}s against a {g['expert_median_s']:.1f}s median"
        if "ratio" in g:
            s += f" ({g['ratio']:.1f}x)"
        return s
    if "ratio" in g and "side" in g:
        return f"{g['side']} instrument travelled {g['ratio']:.1f}x further than the median"
    if "occurrences" in g:
        return (f"{g['occurrences']} occurrences against a peer median of "
                f"{g['peer_median']:.0f}")
    if "segments" in g:
        return f"{g['segments']} gesture segments against a task median of {g['task_median']:.0f}"
    return json.dumps(g, ensure_ascii=False)


def pick_examples(recs: list[dict], n: int) -> list[dict]:
    """N records spread across tasks, question kinds and score bands.

    Taking the first N would give several records from one trial, which reads as
    padding and hides whether the set generalises. Greedy: each pick is the record
    whose (task, kind, score band) combination is least represented so far.
    """
    usable = [r for r in recs if r.get("qa")]
    if len(usable) <= n:
        return usable

    def band(rec: dict) -> str:
        g = rec.get("source_annotation", {}).get("grs_total") or 0
        return "low" if g <= 12 else "mid" if g <= 20 else "high"

    chosen: list[dict] = []
    seen_task: Counter = Counter()
    seen_kind: Counter = Counter()
    seen_band: Counter = Counter()
    seen_trial: Counter = Counter()
    remaining = list(usable)
    while len(chosen) < n and remaining:
        # Lower score is better: prefer whatever is least covered so far. Trial is
        # weighted hardest so two records from one video are a last resort.
        remaining.sort(key=lambda r: (seen_trial[r["trial_id"]] * 3
                                      + seen_task[r["task"]]
                                      + seen_kind[r["question_kind"]]
                                      + seen_band[band(r)],
                                      r["trial_id"], r["question_kind"]))
        pick = remaining.pop(0)
        chosen.append(pick)
        seen_task[pick["task"]] += 1
        seen_kind[pick["question_kind"]] += 1
        seen_band[band(pick)] += 1
        seen_trial[pick["trial_id"]] += 1
    return sorted(chosen, key=lambda r: (r["task"], r["trial_id"], r["question_kind"]))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("batch", help="directory holding qa_records.jsonl, or the file itself")
    ap.add_argument("-o", "--output", default=None,
                    help="default: <batch>/event_qa_samples.txt")
    ap.add_argument("--examples", type=int, default=0,
                    help="show only N records, chosen to spread across tasks, question "
                         "kinds and score bands rather than taken from the front")
    args = ap.parse_args()

    path = Path(args.batch)
    f = path / "qa_records.jsonl" if path.is_dir() else path
    if not f.exists():
        raise SystemExit(f"no records at {f}")
    recs = [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
    if not recs:
        raise SystemExit(f"{f} is empty")

    out = Path(args.output) if args.output else (
        (path if path.is_dir() else path.parent) / "event_qa_samples.txt")

    all_recs = recs
    if args.examples:
        recs = pick_examples(recs, args.examples)

    lines: list[str] = []
    add = lines.append

    valid = [r for r in recs if r.get("validation_status") == "valid"]
    kinds = Counter(r["question_kind"] for r in recs)
    trials = sorted({r["trial_id"] for r in recs})
    words = [len(str(r["qa"][0]["answer"]).split()) for r in valid if r.get("qa")]

    # Both kinds are built from the UVA-DSA labels, so both belong on the
    # error-grounded branch. Testing only for "error" sent a 38-record locate batch
    # down the proxy branch, where it was described as stating "one measured fact
    # about one span" -- the opposite of what a locate question does -- and asserted
    # "there are no 'good execution' records" when 25 of the 38 were exactly that.
    # A report generator that misdescribes its own input is worse than no report.
    locate_grounded = bool(kinds.get("locate"))
    error_grounded = bool(kinds.get("error")) or locate_grounded
    # The locate design now runs on two datasets, and the paragraphs below make
    # dataset-specific claims: which annotations the verdicts come from, what is
    # excluded and why, and what an answer is able to report. Printing the JIGSAWS
    # provenance over SAR-RARP50 records would credit the wrong annotators, name an
    # exclusion that does not apply, and promise an error type the labels do not
    # carry. A report generator that misdescribes its own input is worse than none,
    # so branch on what the records say they are rather than on the question kind.
    rarp = {r.get("dataset") for r in recs} == {"SAR-RARP50"}
    add("ERROR-GROUNDED QA SAMPLES" if error_grounded else "EVENT-GROUNDED QA SAMPLES")
    add("=" * WIDTH)
    add("")
    if locate_grounded:
        negatives = sum(1 for r in recs
                        if not (r.get("grounding") or {}).get("faults"))
        if rarp:
            add("Each question names an action the surgeon performs several times in one")
            add("recording and asks how those went. It gives no timestamp, no ordinal and no")
            add("count, so the model has to find which occurrence went wrong -- the half of")
            add("the task a timestamped question removes. The model never saw the video: it")
            add("is given, separately from the question, which occurrences carry a recorded")
            add("error and which do not.")
        else:
            add("Each question names a gesture the trial performs several times and asks how")
            add("those went. It gives no timestamp, no ordinal and no count, so the model has")
            add("to find which occurrence went wrong -- the half of the task a timestamped")
            add("question removes. The model never saw the video: it is given, separately from")
            add("the question, which occurrences carry a recorded error and which do not.")
        add("")
        if rarp:
            add("This is only well posed because the SEDMamba labels are exhaustive: every")
            add("sampled frame carries a verdict, so for a given recording and action we know")
            add(f"which occurrences are clean, an answer naming the wrong one is measurably")
            add("wrong, and an action with no errors at all is a valid question whose correct")
            add("answer is that nothing went wrong.")
        else:
            add("This is only well posed because the UVA-DSA labels are exhaustive rather than")
            add("a list of errors. Every gesture instance is explicitly scored, so for a given")
            add("trial and gesture we know which occurrences are clean, an answer naming the")
            add("wrong one is measurably wrong, and a gesture with no errors at all is a valid")
            add("question whose correct answer is that nothing went wrong.")
        add("")
        add(f"{negatives} of these {len(recs)} records are such negatives -- the")
        add("direct test of whether the model invents a fault where there is none,")
        add("which no fault-only batch can measure.")
        add("")
        if rarp:
            # Dated to its basis on purpose. These are population figures, not derived
            # from the batch being dumped, so they drift whenever the parser changes --
            # and they already did: the 9-record sample of job 30486 was drawn from a
            # 153-record pool over 44 videos, before six split-part error files were
            # recovered. Printing the current figures against an older batch without
            # saying so states a provenance that is not true.
            add("Across the full set the negatives are far scarcer than in this sample.")
            add("Measured over the 51-video parse: 15 of 183 records are all-clean, 8%.")
            add("(The same parse over 44 videos, before the split-part error files were")
            add("recovered, gave 11 of 153 -- 7%. A batch generated before that recovery")
            add("was sampled from the smaller pool.) The per-instance error rate here is")
            add("~0.5 against JIGSAWS' ~0.20, and actions recur 10-16 times against 2-7,")
            add("so (1-p)^n makes an all-clean record nearly impossible. A sampled batch")
            add("is BETTER balanced than the whole set, because the sampler takes every")
            add("clean record it can find. Do not read this sample's balance as the")
            add("population's.")
            add("")
        add("Each answer carries only what the annotations state. Where a record has a")
        add("recorded fault, the likely explanation is in a separate `inferred_cause`")
        add("field, printed below under its own heading and never run together with the")
        add("answer. Nothing records whether those explanations are correct: the labels")
        if rarp:
            add("say THAT something went wrong and for how long, never WHY. Reviewing")
            add("whether the causes are clinically plausible is a separate question from")
            add("reviewing the answers, and needs someone who operates.")
        else:
            add("say THAT the needle was at the wrong angle, never WHY. Keeping them in one")
            add("field left 31% of the answer text unverifiable with nothing marking which")
            add("31%. Reviewing whether the causes are clinically plausible is a separate")
            add("question from reviewing the answers, and needs someone who operates.")
        add("")
        if rarp:
            add("Two sources, joined by frame index. SAR-RARP50's action_continuous.txt gives")
            add("which action ran over which frames, so 'which occurrence' has a referent.")
            add("SEDMamba's error_GT gives one binary label per sampled frame, at 5 Hz on 60")
            add("fps video. Runs of flagged samples are reconstructed into intervals and each")
            add("interval assigned to the one instance holding most of it, rather than")
            add("counting an instance faulty because any frame inside it was flagged -- which")
            add("charges an error straddling a boundary to both neighbours.")
            add("")
            add("THE LABELS ARE BINARY. They record that an error occurred, never which kind.")
            add("So an answer cannot name a type of problem, and one that does has invented")
            add("the most important word in the sentence. What the facts supply instead is")
            add("how many separate error episodes an instance contained and roughly how long")
            add("they lasted, both derived from the intervals and checkable against them.")
            add("")
            add("Two actions are excluded, by measurement rather than taste. Action 0 is a")
            add("catch-all for everything unnamed, and a span meaning 'none of the above'")
            add("cannot carry a verdict. 'Tying a knot' had 8 instances across 44 videos, 7 of")
            add("them faults -- a category whose negative case has one example cannot support")
            add("a question whose answer is sometimes that nothing went wrong.")
            add("")
            add("These are real prostatectomies performed by eight operators of differing")
            add("seniority, not bench-top exercises, so the questions say 'the surgeon' and")
            add("the prompt is Prompts_And_Pipeline/system-prompt-rarp.md rather than the")
            add("events prompt, which forbids naming anatomy on the grounds that there is no")
            add("patient.")
            add("")
            add("The error annotations are SEDMamba's, licensed CC BY-NC-SA 4.0. Whether a")
            add("derived QA dataset inherits ShareAlike is unresolved and is not a technical")
            add("question.")
        else:
            add("Error labels are from the UVA-DSA consensus annotations for JIGSAWS")
            add("(github.com/UVA-DSA/ExecProc_Error_Analysis, arXiv 2106.11962, Hutchinson et")
            add("al.), whose frame bounds match the JIGSAWS gesture transcriptions exactly.")
            add("A gesture is skipped unless every one of its occurrences in that trial carries")
            add("a label: without that, 'did any of them go wrong' has no defensible answer.")
            add("")
            add("Out of View labels are excluded. They are 57% of all labelled errors but")
            add("record an instrument leaving the camera frame, which is a framing problem whose")
            add("only coaching is 'keep it in view'.")
    elif error_grounded:
        add("Each question names an error that a human reviewer recorded while watching the")
        add("video, at the span where it happened, and asks about that error specifically.")
        add("The model itself never saw the video: it is given the recorded error, the")
        add("gesture, the timestamps and a duration comparison, and nothing else. So the")
        add("subject of every question is a fact, not an inference, which is what allows an")
        add("answer to be checked rather than merely judged plausible.")
        add("")
        add("Error labels are from the UVA-DSA consensus annotations for JIGSAWS")
        add("(github.com/UVA-DSA/ExecProc_Error_Analysis, arXiv 2106.11962, Hutchinson et")
        add("al.). Their frame bounds match the JIGSAWS gesture transcriptions exactly --")
        add("4,159 rows, 100% exact, gesture IDs agreeing throughout -- and generation")
        add("refuses to run unless that check passes, because attaching the right error to")
        add("the wrong moment would produce a batch that looks healthy and is wrong")
        add("throughout. Each record below cites the CSV it came from.")
        add("")
        add("Out of View labels are excluded. They are 57% of all labelled errors but")
        add("record an instrument leaving the camera frame, which is a framing problem whose")
        add("only coaching is 'keep it in view'.")
    else:
        add("Each question states one measured fact about one span of the recording, taken")
        add("from the JIGSAWS gesture transcriptions and kinematics. No frames were used and")
        add("the model never saw the video, so every answer rests only on the figure in its")
        add("own question plus general surgical knowledge -- which is what makes it checkable.")
        add("Every stated duration was verified against the raw gesture transcription.")
    add("")
    if args.examples and len(all_recs) > len(recs):
        add(f"{len(recs)} examples shown, chosen to spread across tasks, question kinds and")
        add(f"score bands, out of {len(all_recs)} records over "
            f"{len({r['trial_id'] for r in all_recs})} trials.")
    else:
        add(f"{len(recs)} records over {len(trials)} trials. {len(valid)} valid.")
    if words:
        add(f"Answer length: mean {sum(words)//len(words)}, min {min(words)}, "
            f"max {max(words)} words.")
    add("")
    add("Question kinds:")
    for kind, desc in KINDS.items():
        if kinds.get(kind):
            add(f"  {kind:11s} {kinds[kind]:>2}   {desc}")
    unknown = set(kinds) - set(KINDS)
    for kind in sorted(unknown):
        add(f"  {kind:11s} {kinds[kind]:>2}   (undocumented kind)")
    add("")
    if error_grounded:
        # Measured from these records, never hardcoded. An earlier report generator in
        # this project stated "0 rejected" as a literal string and was wrong.
        # Per-record defects, counted rather than described. A report that lists a
        # batch's strengths and leaves the reader to find its faults is worth less
        # than one that states both, and this section is generated from the same
        # checks a reviewer would run, so it cannot drift from the truth.
        per_record = [(r, check_record(r)) for r in all_recs]
        flagged = [(r, i) for r, i in per_record if i]
        add(f"KNOWN DEFECTS: {len(flagged)} of {len(all_recs)} records, from the "
            f"automated checks in scripts/check_event_qa.py.")
        if flagged:
            for r, iss in flagged:
                add(f"  {r['trial_id']} {(r.get('grounding') or {}).get('gesture','')}: "
                    f"{iss[0]}")
        else:
            add("  none.")
        add("")

        # Repetition, which a reader of a 295-record file notices immediately and
        # which is structural rather than a fault. Distinct question strings are
        # capped at (gesture labels x templates); most records are negatives, and two
        # negatives about the same gesture with the same occurrence count have the
        # same correct answer.
        qs = [str((r.get("qa") or [{}])[0].get("question", "")) for r in all_recs]
        ansl = [str((r.get("qa") or [{}])[0].get("answer", "")) for r in all_recs]
        qd, ad = Counter(qs), Counter(ansl)
        add(f"REPETITION: {len(qd)} distinct questions and {len(ad)} distinct answers "
            f"across {len(all_recs)} records.")
        add(f"  The most repeated question appears {qd.most_common(1)[0][1]} times, the "
            f"most repeated answer {ad.most_common(1)[0][1]} times.")
        # Same argument either way; the two datasets just call the unit something
        # different. Written out rather than interpolated, because substituting one
        # word mid-sentence silently rewraps the whole paragraph.
        if rarp:
            add("  Both are expected. A question names an action and asks which occurrence")
            add("  went wrong, so distinct wordings are capped by the number of action")
            add("  labels times the number of templates. And two recordings where the same")
            add("  action was performed the same number of times with nothing wrong have")
            add("  the same correct answer. The repetition is across recordings, never")
            add("  within one.")
        else:
            add("  Both are expected. A question names a gesture and asks which occurrence")
            add("  went wrong, so distinct wordings are capped by the number of gesture")
            add("  labels times the number of templates. And two recordings where the same")
            add("  gesture was performed the same number of times with nothing wrong have")
            add("  the same correct answer. The repetition is across recordings, never")
            add("  within one.")
        add("")

        batch_issues = check_batch(all_recs)
        if batch_issues:
            add("KNOWN LIMITATION, stated rather than left to be noticed. Measured across")
            add("this batch:")
            for issue in batch_issues:
                add(f"  - {issue}")
            add("Answers converging on one phrasing is the reviewer's original complaint")
            add("reappearing a sentence further in, so it is reported here rather than")
            add("left to be noticed.")
        else:
            shares = phrase_shares(all_recs)
            add("No phrase appears in more than 40% of these answers, and no word sequence")
            add("in more than half, on the automated check in scripts/check_event_qa.py.")
            if shares:
                add("The most repeated tracked phrases, for reference:")
                for label, share in shares[:3]:
                    add(f"  - {label}: {share:.0%} of answers")
            # The two figures were measured on the JIGSAWS batches, where the tracked
            # phrases come from. Stated unattributed they read as measurements of
            # whatever batch is being dumped, which for a second dataset is wrong.
            if rarp:
                add("The tracked phrases and the two figures below come from the JIGSAWS")
                add("batches, not from this one; they are the design history of the hedge and")
                add("opening machinery this dataset inherits. There, asking about a recorded")
                add("error rather than an inferred one took the worst case from 93% of answers")
                add("to 25%, and assigning each record its hedge and its opening rather than")
                add("asking for variety took it the rest of the way.")
            else:
                add("That was not true of earlier batches. Asking about a recorded error rather")
                add("than an inferred one took the worst case from 93% of answers to 25%,")
                add("and assigning each record its hedge and its opening rather than asking")
                add("for variety took it the rest of the way.")
    elif RETIRED & set(kinds):
        add("This batch contains retired question kinds. Their measures were correlated")
        add("against the graded scores over all 103 trials and showed no relationship, so")
        add("they are no longer generated: a question can be cleanly verifiable and still")
        add("be about the wrong quantity.")
    else:
        add("KNOWN LIMITATION, stated rather than left to be noticed. The corrections in")
        add("these answers read alike -- most name an indirect path or mid-action")
        add("hesitation and prescribe committing to a direct one. That is not a prompting")
        add("failure but a consequence of the evidence available: the annotations record")
        add("that a span took too long or travelled too far, and never why. One signal")
        add("admits one plausible explanation, so the model gives it every time. What can")
        add("be claimed for these records is narrow and true -- they localize WHERE a")
        add("trial went wrong, at Spearman -0.44 (duration) and -0.35 (distance) against")
        add("the graded scores. They do not establish why. Gesture-level error labels,")
        add("which name four distinct failure types, are what would make the cause")
        add("answerable and the corrections genuinely different from each other.")
    add("")
    if not error_grounded:
        add("")
        add("There are no 'good execution' records. A detector for well-executed spans was")
        add("built and measured at Spearman +0.05, meaning it found nothing, so it was")
        add("withdrawn rather than shipped. A trial can therefore yield no records at all:")
        add("nothing in it crosses a fault threshold. (Locate batches do have negatives --")
        add("see above -- because a recorded label can state that a span was clean, which")
        add("a motion proxy cannot.)")
    add("")

    # Asked at review twice, both times by someone reading the timestamps and
    # reasonably concluding the records were consecutive chunks of the recording. They
    # are not, and nothing on the page said so.
    if locate_grounded:
        noun = "action" if rarp else "gesture"
        add("")
        add("-" * WIDTH)
        add("HOW TO READ THE TIMESTAMP ON EACH RECORD")
        add("-" * WIDTH)
        add("")
        add(f"The span beside [locate] is NOT when that record happened. It is the")
        add(f"stretch of video containing every occurrence of that one {noun}: from the")
        add(f"start of its first to the end of its last.")
        add("")
        unit = "recording" if rarp else "trial"
        ex = pick_example(recs)
        if ex:
            add(f"So the records for one {unit} nearly all cover the same stretch,")
            add(f"because each {noun} recurs throughout it. They are the same minute or")
            add(f"two looked at once per {noun}, not consecutive chunks end to end.")
            add("")
            add(f"The ends differ because each {noun}'s first and last occurrence fall")
            add("at different points in the cycle -- positioning comes first in a stitch,")
            add("so it starts earliest; pulling suture comes last, so it ends latest.")
            add("")
            for line in example_block(recs, ex, noun):
                add(line)
        else:
            # A sampled batch is usually one record per recording, drawn across as many
            # recordings as possible. There is then no sibling record to overlap with,
            # and claiming otherwise would describe a batch this is not.
            add(f"This batch holds at most one record per {unit}, so the overlapping")
            add(f"spans you would see in a full run do not arise here -- there is no")
            add(f"second {noun} from the same {unit} to overlap with. The span still")
            add(f"means what it says above: the stretch holding every occurrence of the")
            add(f"one {noun} the question asks about, which is most of the {unit}.")
            add("")
        add(f"AND WHY ONE {noun.upper()} PER RECORD. The question asks which OCCURRENCE went")
        add(f"wrong, and \"the second occurrence\" only means something within a single")
        add(f"{noun}. Merged into one record, occurrence 2 might be a transfer while")
        add("occurrence 3 is a positioning, and there would be nothing coherent to count.")
        add("")

    for trial in trials:
        group = [r for r in recs if r["trial_id"] == trial]
        info = group[0].get("source_annotation") or {}
        add("")
        add("=" * WIDTH)
        # SAR-RARP50 has no per-recording skill label or GRS score -- its operators are
        # graded by role, not scored -- so the JIGSAWS header printed "skill None
        # GRS None/30", which reads as missing data rather than as a column that does
        # not exist for this dataset.
        if info.get("skill_level") is not None or info.get("grs_total") is not None:
            add(f"{trial}   skill {info.get('skill_level')}   "
                f"GRS {info.get('grs_total')}/30   {len(group)} records")
        else:
            add(f"{trial}   {len(group)} records")
        add("=" * WIDTH)
        for rec in group:
            add("")
            add(f"[{rec['question_kind']}]  {rec.get('span', '')}")
            add("-" * WIDTH)
            if not rec.get("qa"):
                add(f"  REJECTED: {rec.get('validation_error')}")
                continue
            qa = rec["qa"][0]
            add(wrap("Q: ", str(qa.get("question", ""))))
            add("")
            add(wrap("A: ", str(qa.get("answer", ""))))
            # Printed under its own heading, and never run together with the answer.
            # The whole reason it is a separate field is that a reader cannot tell an
            # annotation-supported statement from an inference once they share a
            # paragraph -- so a report that reflows them into one would undo the
            # thing being reported.
            if str(qa.get("inferred_cause", "") or "").strip():
                add("")
                add(wrap("Inferred cause (NOT recorded anywhere -- an inference): ",
                         str(qa["inferred_cause"])))
            if qa.get("rationale"):
                add("")
                add(wrap("Rationale: ", str(qa["rationale"])))
            add("")
            add(wrap("Measured from the annotations: ", evidence_line(rec.get("grounding"))))

    text = "\n".join(lines) + "\n"
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out}")
    print(f"  {len(recs)} records, {len(lines)} lines, {len(text)} chars, UTF-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
