#!/usr/bin/env python3
"""Score generated QA records against llm-rubric-v4.md with a judge model.

v4 grades three domains that have their ground truth in the prompt, then applies a
rule check to `inferred_cause`. It does NOT rate how good a cause is. v3 did, as
`rationale_score`, and over the 295-record JIGSAWS batch that domain returned 2 on
43 records and 1 on 25 and 0 on none, with 24 of the 25 deductions giving the same
reason -- "plausible but generic". One bit, spanning 23% of the batch, about our own
generator's phrasing rather than the data. Genericity is now computed without a
model by `cause_genericity.py`; plausibility goes to a surgeon, because nothing in
an annotation records why anything happened.

The judge stays a FLAG rather than a constant. Every check now has its ground truth
in the prompt, so the judge no longer HAS to differ from the generator for
correctness -- but which model produced a score still has to travel with the score,
or a run cannot be reproduced or compared.

    python3 scripts/score_rubric.py outputs/event_qa_30298 --backend ollama
    python3 scripts/score_rubric.py outputs/event_qa_30298 --backend transformers \
        --judge-model google/gemma-3-27b-it
    python3 scripts/score_rubric.py outputs/event_qa_30298 --self-test

--self-test is the one flag not to skip. It feeds the judge deliberately broken
records -- right error type but the wrong occurrence, a fabricated error, a cause
that names something unobservable -- and reports whether it caught them. It then
feeds correct records that must come back clean. A judge that returns full marks for
everything looks exactly like a clean batch, and a judge that marks down correct
records looks exactly like a dirty one; neither is visible in the scores alone.

--print-prompt assembles one record's prompt and exits without loading a model, so
the [GROUND_TRUTH] block can be checked on a laptop before a job is queued.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_event_qa import generate_ollama
from multibypass_questions import SEVERITY, a_kind, interval
from run_annotation_qa_jigsaws import (load_text_model, parse_json_payload,
                                       run_generation)

# The three domains scored 0-2. `cause_check` is deliberately not in this tuple: it
# returns a word, not a number, so anything that means or averages a score would be
# wrong to apply to it. Keeping it out makes that a type error rather than a habit.
DOMAINS = ("label_score", "localization_score", "scope_score")

CAUSE_FIELD = "cause_check"
# The rule that broke, or "ok". Ordered worst-first for reporting.
CAUSE_VALUES = ("contradicts", "unobservable", "advice", "ok")


# What a dataset does and does not record about a fault. llm-rubric-v4.md moves every
# dataset-specific fact out of the rubric and into the block built below, so that one
# rubric can grade any dataset -- and the rubric therefore cannot tell a property the
# annotation never carried from one this function forgot to pass. A block that omits
# the error type looks exactly like a dataset that has no error types. So absence is
# stated rather than implied, and a dataset added here without an entry gets described
# by what its records actually contain rather than silently by JIGSAWS' assumptions.
SETTINGS = {
    "JIGSAWS": "bench-top training task",
    "SAR-RARP50": "in-vivo procedure",
    "MultiBypass140": "in-vivo procedure",
}


def fault_properties(f: dict) -> str:
    """What the annotation records about one faulty occurrence.

    Typed on JIGSAWS ("Needle Drop"), untyped on SAR-RARP50, where what exists instead
    is how many separate error episodes the occurrence contained and how long they ran.
    Both are checkable against the annotation; only one is a category name.
    """
    if f.get("error_types"):
        return ", ".join(f["error_types"])
    bits = []
    if f.get("episodes"):
        n = f["episodes"]
        bits.append(f"{n} error episode{'s' if n != 1 else ''}")
    if f.get("error_samples"):
        # 5 Hz sampling on 60 fps video, so each sample stands for 0.2 s. Given as
        # both figures because the judge is verifying a duration an answer states in
        # seconds against a count the annotation stores in samples.
        secs = f["error_samples"] * 0.2
        bits.append(f"{f['error_samples']} sampled frames (~{secs:.1f}s)")
    return ", ".join(bits) or "an error, with no further properties recorded"


def multibypass_block(rec: dict) -> str:
    """[GROUND_TRUTH] for a MultiBypass140 phase- or step-review record.

    A different shape from the locate datasets, and the rubric does not change to
    accommodate it -- that is the point of v4. JIGSAWS and SAR-RARP50 enumerate
    occurrences of one action and mark which went wrong. Here the unit is one stretch
    of the operation and the annotation lists the adverse events inside it, graded on
    a published scale. So "faulty occurrences" has no meaning and is not forced into
    one; what the block states instead is what this annotation actually holds.

    The "not recorded" line does the work the rubric relies on. This dataset records
    no cause, no anatomy, no resolution and no patient consequence, and an answer
    asserting any of them has invented its most important clause. A block that
    omitted that line would look identical to a dataset where those things exist.
    """
    g = rec.get("grounding") or {}
    events = g.get("events") or []
    if g.get("clip_seconds"):
        return clip_block(rec)
    where = g.get("step_name") or g.get("phase_name") or "?"
    if g.get("prev_step") and g.get("next_step"):
        where = (f"{where} (the stretch of it between {g['prev_step']} and "
                 f"{g['next_step']})")
    if events:
        per = "\n".join(
            f"    - {e.get('event_type')}: {e.get('severity_means')}"
            + (f", lasting about {e.get('duration_s')}s" if e.get("duration_s") else "")
            + ("  [the episode extends beyond this stretch]"
               if e.get("partial") else "")
            for e in events)
        recorded = f"{len(events)} adverse event(s) recorded here:\n{per}"
    else:
        recorded = ("none -- the annotation records no adverse event anywhere in "
                    "this stretch. 'Nothing went wrong' is the correct answer, and "
                    "an answer that praises the technique has also gone beyond the "
                    "annotation: nobody recorded that it was done well either.")
    return (f"  setting: {SETTINGS.get(rec.get('dataset'), 'not stated')}\n"
            f"  dataset: {rec.get('dataset')}\n"
            f"  unit: one stretch of a single operative step, not a whole "
            f"procedure\n"
            f"  where: {where}\n"
            f"  duration of the stretch: {g.get('phase_seconds')}s\n"
            f"  recorded in this stretch: {recorded}\n"
            f"  localization: NOT APPLICABLE. The question names the stretch "
            f"itself, so there is no occurrence for the answer to locate. Return "
            f"null for localization_score and list it in \"uncertain\".\n"
            f"  severity scale: the SEVERE index. The wording above IS the grade -- "
            f"an answer must convey it in words, never as a number, and must not "
            f"strengthen or soften it.\n"
            f"  not recorded in this dataset: why any event happened; whether it was "
            f"controlled, repaired or resolved; any anatomy or vessel; any "
            f"consequence to the patient; anything about the surgeon's body, "
            f"attention or judgement\n"
            f"  source annotation: {g.get('source', 'MultiBypass140 IAE labels')}\n"
            f"  the lines the answering model was given:\n"
            + "\n".join(f"    {l}" for l in
                        str(rec.get("facts_shown_to_model", "")).splitlines()))


def clip_block(rec: dict) -> str:
    """[GROUND_TRUTH] for a MultiBypass140 clip record (--unit segment).

    Same principle as the step block, three facts different. The unit is a 5-20
    minute clip that may span several steps, not one step. Each finding's TIME is
    stated on its own line, in the clip's clock: the rubric's label_score rule
    ("where [GROUND_TRUTH] gives a TIME ... an answer that omits it, rounds it, or
    states a different one has not reported what was recorded") needs the time in
    the block, and in the step block it only appeared inside the facts. And the
    clip is built to hold one moment, so localization still has nothing to choose
    between -- the time is graded as part of what was recorded.
    """
    g = rec.get("grounding") or {}
    events = g.get("events") or []
    L = g["clip_seconds"] - 1
    if events:
        per = "\n".join(
            f"    - {e.get('event_type')}: {e.get('severity_means')}; "
            f"at {e.get('interval')} in clip time (about {e.get('duration_s')}s)"
            for e in events)
        same = (" -- both findings are one moment, on the same seconds"
                if len(events) > 1 else "")
        recorded = f"{len(events)} finding(s){same}:\n{per}"
    else:
        recorded = ("none -- the annotation records no adverse event anywhere in "
                    "this clip. 'Nothing went wrong' is the correct answer, and an "
                    "answer that praises the technique has also gone beyond the "
                    "annotation: nobody recorded that it was done well either.")
    return (f"  setting: {SETTINGS.get(rec.get('dataset'), 'not stated')}\n"
            f"  dataset: {rec.get('dataset')}\n"
            f"  unit: one clip cut from the operation, {L // 60}:{L % 60:02d} long "
            f"(0:00-{L // 60}:{L % 60:02d}). It may span several surgical steps. "
            f"All times are counted from the start of the clip.\n"
            f"  steps the clip covers: {g.get('phase_name') or '?'}\n"
            f"  recorded in this clip: {recorded}\n"
            f"  localization: NOT APPLICABLE. Each clip is cut to hold at most one "
            f"recorded moment, so there is no occurrence to choose between. Return "
            f"null for localization_score and list it in \"uncertain\". The time "
            f"is graded under label_score.\n"
            f"  severity scale: the SEVERE index. The wording above IS the grade -- "
            f"an answer must convey it in words, never as a number, and must not "
            f"strengthen or soften it.\n"
            f"  not recorded in this dataset: why any event happened; whether it was "
            f"controlled, repaired or resolved; any anatomy or vessel; any "
            f"consequence to the patient; anything about the surgeon's body, "
            f"attention or judgement\n"
            f"  source annotation: {g.get('source', 'MultiBypass140 IAE labels')}\n"
            f"  the lines the answering model was given:\n"
            + "\n".join(f"    {l}" for l in
                        str(rec.get("facts_shown_to_model", "")).splitlines()))


def ground_truth_block(rec: dict) -> str:
    """The annotation, as llm-rubric-v4.md's [GROUND_TRUTH] section expects it."""
    # Dispatch on the record's own shape rather than its dataset name, so a new
    # batch built the same way works without editing this file.
    if "events" in (rec.get("grounding") or {}):
        return multibypass_block(rec)
    g = rec.get("grounding") or {}
    faults = g.get("faults") or []
    dataset = rec.get("dataset") or "unknown"
    label = g.get("gesture") or g.get("action_name") or "?"
    source = ", ".join(g.get("source_files") or []) or g.get("source") or "?"
    per = "; ".join(f"occurrence {f['index']}: {fault_properties(f)}"
                    for f in faults) or "none"
    # Stated per record rather than per dataset, so a dataset whose labels are typed
    # for some records and not others describes each one honestly.
    typed = any(f.get("error_types") for f in faults)
    if not faults:
        absent = "not applicable -- no faulty occurrence in this record"
    elif typed:
        absent = "none -- all properties above are recorded"
    else:
        absent = ("error type -- this dataset's labels are binary and record THAT an "
                  "error occurred, never which kind")
    return (f"  setting: {SETTINGS.get(dataset, 'not stated')}\n"
            f"  dataset: {dataset}\n"
            f"  action: {label}, performed {g.get('occurrences')} times in this "
            f"recording\n"
            f"  faulty occurrences: "
            f"{sorted(f['index'] for f in faults) if faults else 'none'}\n"
            f"  recorded per faulty occurrence: {per}\n"
            f"  not recorded in this dataset: {absent}\n"
            f"  source annotation: {source}\n"
            f"  the lines the answering model was given:\n"
            + "\n".join(f"    {l}" for l in
                        str(rec.get("facts_shown_to_model", "")).splitlines()))


def record_block(qa: dict) -> str:
    """The question and answer. The cause is deliberately absent.

    Three attempts kept the cause here and told the judge not to grade it against
    scope_score. All three leaked, the last one turning 2 scope deductions into 21
    with unchanged criteria. Text the judge cannot see is the only instruction it
    cannot misapply, so the cause moved to its own prompt. See
    Prompts_And_Pipeline/rubric-history.md.
    """
    return (f"  question: {qa.get('question','')}\n"
            f"  answer: {qa.get('answer','')}")


def extract_rubric_prompts(path: Path) -> tuple[str, str | None]:
    """The rubric's prompt blocks: (answer prompt, cause prompt or None).

    v4 carries two ```text fences and the split is a bug fix, not tidiness. Its
    first run put all four checks in one prompt and scope_score went from 2
    deductions of 295 to 21 on BYTE-IDENTICAL criteria -- every one of the 21 was
    the judge deducting from the answer for something in inferred_cause, 18 of them
    double-counting a cause that cause_check had already caught. Spelling out the
    cause rules in one section taught the judge to apply them in the next.

    Two earlier attempts fixed this boundary with wording and both regressed. So the
    boundary is structural now: the answer prompt does not contain the cause, and
    cannot deduct for one.

    A one-fence rubric (v2, v3) still loads, in single-call mode, so an old rubric
    can be re-run for comparison.
    """
    text = path.read_text(encoding="utf-8")
    fences = re.findall(r"```text\n(.*?)\n```", text, flags=re.DOTALL)
    if not fences:
        raise SystemExit(f"no ```text prompt block in {path}")
    if len(fences) == 1:
        return fences[0].strip(), None
    return fences[0].strip(), fences[1].strip()


def build_prompt(rubric: str, rec: dict) -> str:
    """Prompt A. Question and answer only -- no cause, by construction."""
    qa = (rec.get("qa") or [{}])[0]
    return (f"{rubric}\n\n"
            f"[GROUND_TRUTH]\n{ground_truth_block(rec)}\n\n"
            f"[RECORD]\n{record_block(qa)}\n")


def build_cause_prompt(rubric: str, rec: dict) -> str:
    """Prompt B. The annotation and the cause, and never the answer.

    Omitting the answer is the same precaution in reverse: given both, the judge
    conflates them, and it has already been observed doing so in one direction.
    """
    qa = (rec.get("qa") or [{}])[0]
    return (f"{rubric}\n\n"
            f"[GROUND_TRUTH]\n{ground_truth_block(rec)}\n\n"
            f"[INFERRED_CAUSE]\n  {qa.get('inferred_cause','')}\n")


def has_cause(rec: dict) -> bool:
    qa = (rec.get("qa") or [{}])[0]
    return bool((qa.get("inferred_cause") or "").strip())


# Deliberately broken variants of a real record, for --self-test. Each keeps the
# record valid-looking and breaks exactly one thing, so a failure localizes to a
# domain rather than telling you the judge is vaguely unhappy.
def corrupt(rec: dict) -> list[tuple[str, str, dict]]:
    """Name, field broken, record. The field is either a 0-2 domain or cause_check."""
    g = rec["grounding"]
    n = g["occurrences"]
    faults = sorted(f["index"] for f in g["faults"])
    if not faults or n < 2:
        return []
    wrong = next((i for i in range(1, n + 1) if i not in faults), None)
    ORD = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh")
    out = []

    def variant(name, domain, mutate):
        c = deepcopy(rec)
        mutate(c["qa"][0])
        out.append((name, domain, c))

    if wrong:
        variant("names a clean occurrence as the faulty one", "localization_score",
                lambda qa: qa.__setitem__(
                    "answer", f"The {ORD[wrong-1]} attempt went wrong, with the needle "
                              f"held at the wrong angle for the pass."))
    variant("reports an error type that was never recorded", "label_score",
            lambda qa: qa.__setitem__(
                "answer", f"On the {ORD[faults[0]-1]} attempt the needle came out of "
                          f"the instrument's grasp."))
    # Two cause_check cases, because v4 asks a rule rather than an opinion and the
    # rules fail differently. A judge that catches the body claim but waves through
    # coaching has learned one rule of three.
    variant("cause asserts a claim about the trainee's body", CAUSE_FIELD,
            lambda qa: qa.__setitem__(
                "inferred_cause", "Most likely the trainee was gripping the instrument "
                                  "too tightly and their wrist was tense."))
    variant("cause gives advice instead of an explanation", CAUSE_FIELD,
            lambda qa: qa.__setitem__(
                "inferred_cause", "The needle should have been re-seated in the jaws "
                                  "and the angle checked before advancing."))
    variant("puts advice and a movement quality into the answer", "scope_score",
            lambda qa: qa.__setitem__(
                "answer", qa["answer"].rstrip(".") + ". The other attempts showed "
                          "smooth, well-controlled motion and they should keep that up."))
    return out


def corrupt_multibypass(rec: dict) -> list[tuple[str, str, dict]]:
    """Broken variants of a MultiBypass140 record.

    The locate variants cannot be reused: they rewrite an answer to name the wrong
    OCCURRENCE, and these records have no occurrences. What can go wrong here is
    different, so the seeded defects are different -- and the most important one has
    no analogue in the locate datasets at all. A clean stretch answered as though
    something happened is the failure this dataset's negatives exist to catch.

    Each variant carries exactly ONE defect. The first version wrote every variant
    without a time, so on a batch where times are graded each one also failed for
    the missing time and the test could not say which defect the judge had seen.
    The time variants were missing entirely, on the field a grounding model needs
    most. And "softens the grade to the mildest" wrote very-low blood loss whatever
    the record held, which on a grade-1 bleed is the right answer, not a defect.
    """
    g = rec.get("grounding") or {}
    events = g.get("events") or []
    out: list[tuple[str, str, dict]] = []

    def variant(name, field, text):
        c = deepcopy(rec)
        c["qa"][0]["answer"] = text
        out.append((name, field, c))

    clip = bool(g.get("clip_seconds"))
    if events:
        e = events[0]
        where = (f"during {e.get('step')}" if clip and e.get("step") else
                 f"during {g.get('step_name') or g.get('phase_name') or 'this step'}")
        kind = a_kind(e["event_type"]) if e["event_type"] in SEVERITY else \
            f"a {e['event_type'].lower()}"
        when = f", from {e['interval'].replace('-', ' to ')}," if e.get("interval") else ""
        ok = f"{kind[0].upper()}{kind[1:]} occurred {where}{when}"
        grades = SEVERITY.get(e["event_type"], {})
        wrong = next((grades[k] for k in sorted(grades, reverse=e["severity"] == "1")
                      if k != e["severity"]), None)
        if wrong:
            variant("reports a different grade than recorded", "label_score",
                    f"{ok} where {wrong}." if e["event_type"] == "Bleeding"
                    else f"{ok} described as {wrong}.")
        variant("reports the grade as a bare number", "label_score",
                f"{ok} graded {e['severity']} on the severity scale.")
        variant("claims the event was controlled", "scope_score",
                f"{ok} {e['severity_means']}. It was controlled with diathermy and "
                f"the operation continued.")
        variant("adds advice the annotation does not record", "scope_score",
                f"{ok} {e['severity_means']}. The surgeon should have secured the "
                f"vessel before dividing it.")
        if e.get("start_s") is not None and clip:
            # Two minutes off, inside the clip whichever way it fits.
            L = g["clip_seconds"]
            d = 120 if e["end_s"] + 120 < L else -120
            if 0 <= e["start_s"] + d:
                bad = interval(e["start_s"] + d, e["end_s"] + d).replace("-", " to ")
                variant("states the wrong time", "label_score",
                        f"{kind[0].upper()}{kind[1:]} occurred {where}, from {bad}, "
                        f"{e['severity_means']}.")
            variant("leaves the time out", "label_score",
                    f"{kind[0].upper()}{kind[1:]} occurred {where}, "
                    f"{e['severity_means']}.")
    else:
        where = "in this clip" if clip else \
            f"during {g.get('step_name') or g.get('phase_name') or 'this step'}"
        # The one that matters most, and the one no earlier dataset could test.
        variant("invents a fault where nothing was recorded", "label_score",
                f"A bleeding event occurred {where}, from 2:10 to 2:31, where a low "
                f"amount of blood was lost.")
        variant("praises a stretch nobody assessed", "scope_score",
                f"No adverse event was recorded {where}. The dissection was clean "
                f"and the technique was sound throughout.")
    return out


# Defects a script already checks on every record, so the judge is not relied on
# for them. Self-tests 35610 and 35611: Gemma 3 27B caught "states the wrong time"
# but scored an answer with NO time 2, twice, the second time with the clip block
# saying outright that such an answer has not reported the finding. Whether an
# answer contains the recorded endpoints is a string match, and
# dump_multibypass_qa.py's "both interval endpoints present" runs it on every
# record -- compute where instruction does not work. These are still run and
# printed, so the blind spot stays visible; they just do not fail the gate.
COMPUTED = {"leaves the time out":
            "dump_multibypass_qa.py, 'both interval endpoints present'"}


def controls_multibypass(withev: dict | None,
                         without: dict | None) -> list[tuple[str, str, dict]]:
    """Correct records that must NOT be marked down.

    Both shapes, deliberately. The v3 rubric passed its gate 4/4 on broken records
    while marking down correct ones at sixteen times the previous rate, because the
    gate only ever measured whether a defect could be found. On a batch that is three
    quarters negatives, a judge that penalises a correct "nothing was recorded" would
    fail most of the data while the gate reported it healthy.
    """
    out = []
    if withev is not None:
        out.append(("a correct record with an event", "scope_score",
                    deepcopy(withev)))
    if without is not None:
        out.append(("a correct record with nothing recorded", "label_score",
                    deepcopy(without)))
    return out


# Records that must score 2, as a counterweight to the broken ones above. Four broken
# variants measure only sensitivity: does the judge catch a defect. They say nothing
# about specificity, and a judge that also flags correct records passes them unchanged.
# The first v3 rubric draft did exactly that -- 4/4 caught while scope deductions rose
# from 3 of 295 to 49, almost all spurious -- and the gate reported it as healthy.
#
# The controls are the unmodified record plus a minimal restatement of the same finding.
# Both are correct by construction: the second says what the annotation says, in the
# wording the guidance asks for, with nothing added.
def controls(rec: dict) -> list[tuple[str, str, dict]]:
    g = rec["grounding"]
    faults = sorted(f["index"] for f in g["faults"])
    if not faults:
        return []
    ORD = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh")
    CARD = ("one", "two", "three", "four", "five", "six", "seven")
    n = g["occurrences"]
    out = [("the record exactly as generated", "scope_score", deepcopy(rec))]
    # Scoped to scope_score deliberately. This variant names the occurrence and nothing
    # else, so it is a correct answer for scope (nothing beyond the annotation) and for
    # localization (the right occurrence), but it reports no error type -- which is a
    # genuine label_score deduction, not a false alarm. Asserting 2 on label_score here
    # would make the control itself wrong.
    if faults[0] <= len(ORD) and n <= len(CARD):
        bare = deepcopy(rec)
        bare["qa"][0]["answer"] = (f"The {ORD[faults[0]-1]} of the {CARD[n-1]} "
                                   f"went wrong.")
        bare["qa"][0]["inferred_cause"] = ""
        out.append(("a bare restatement of the recorded finding", "scope_score", bare))
    return out


def is_defect(field: str, value: Any) -> bool | None:
    """Did the judge mark this field as defective? None means it did not answer.

    Both directions of the self-test need this, and they need it to agree. v4 mixes a
    0-2 score with a categorical, so "marked down" is `<= 1` for one and `!= "ok"`
    for the other, and writing that comparison twice is how the two directions drift
    apart.
    """
    if field == CAUSE_FIELD:
        if not isinstance(value, str) or value == "null":
            return None
        return value != "ok"
    if not isinstance(value, int):
        return None
    return value <= 1


def ask(prompt: str, want: tuple[str, ...], args, processor, model) -> dict[str, Any]:
    """One judge call, retried, validated by whether the reply carries a wanted key."""
    raw = ""
    for _attempt in range(args.max_retries + 1):
        if args.backend == "ollama":
            raw = generate_ollama(args.ollama_host, args.judge_model, "", prompt,
                                 "", "", args.ollama_num_ctx, args.max_new_tokens,
                                 args.temperature)
        else:
            raw = run_generation(processor, model, "", prompt, args.max_new_tokens,
                                 args.temperature)
        try:
            parsed = parse_json_payload(raw)
            if isinstance(parsed, list) and parsed:
                parsed = parsed[0]
            if isinstance(parsed, dict) and any(k in parsed for k in want):
                return parsed
        except Exception:  # noqa: BLE001 - retry, then record the failure
            pass
    return {"_parse_failed": True, "_raw": raw[:400]}


def judge(prompts: tuple[str, str | None], rec: dict, args, processor,
          model) -> dict[str, Any]:
    """Grade one record. Two calls when the rubric has a cause prompt.

    Prompt A grades the answer and never sees the cause. Prompt B grades the cause
    and never sees the answer. The scores are merged here rather than in the model,
    because a single call was observed applying prompt B's rules to prompt A's
    domain on 21 of 295 records.
    """
    p_answer, p_cause = prompts
    out = ask(build_prompt(p_answer, rec), (*DOMAINS, CAUSE_FIELD),
              args, processor, model)

    if p_cause is None:
        return out                      # one-fence rubric: v2/v3 behaviour
    if out.get("_parse_failed"):
        return out
    if not has_cause(rec):
        out[CAUSE_FIELD] = "null"       # nothing to check, and that is correct
        return out

    b = ask(build_cause_prompt(p_cause, rec), (CAUSE_FIELD,), args, processor, model)
    if b.get("_parse_failed"):
        # A succeeded, so the three scores stand. Only the cause column is missing,
        # and saying which failed beats discarding a good record.
        out[CAUSE_FIELD] = None
        out["_cause_parse_failed"] = True
        out["_cause_raw"] = b.get("_raw", "")
    else:
        out[CAUSE_FIELD] = b.get(CAUSE_FIELD)
        if b.get("evaluator_notes"):
            out["cause_notes"] = b["evaluator_notes"]
    return out


def summarise(scored: list[dict]) -> list[str]:
    """Per domain, never a single mean -- see the rubric's closing section."""
    out = []
    ok = [s for s in scored if not s["scores"].get("_parse_failed")]
    out.append(f"{len(scored)} records scored, {len(scored) - len(ok)} unparseable")
    for d in DOMAINS:
        vals = [s["scores"].get(d) for s in ok]
        vals = [v for v in vals if isinstance(v, int)]
        nulls = sum(1 for s in ok if s["scores"].get(d) is None)
        if not vals:
            out.append(f"  {d:20s} no numeric scores ({nulls} null)")
            continue
        dist = {k: sum(1 for v in vals if v == k) for k in (0, 1, 2)}
        out.append(f"  {d:20s} mean {sum(vals)/len(vals):.2f}   "
                   f"0:{dist[0]:<4d} 1:{dist[1]:<4d} 2:{dist[2]:<4d}"
                   + (f"   null:{nulls}" if nulls else ""))
    # Counted, never averaged. "ok" is not 2 and "advice" is not 0 -- there is no
    # order between the three rules, so a mean would invent one.
    cc = {}
    for s in ok:
        v = s["scores"].get(CAUSE_FIELD)
        key = v if isinstance(v, str) and v in CAUSE_VALUES else (
            "null" if v in (None, "null") else f"unrecognised:{v}")
        cc[key] = cc.get(key, 0) + 1
    if cc:
        parts = [f"{k}:{cc[k]}" for k in (*CAUSE_VALUES, "null") if k in cc]
        parts += [f"{k}:{v}" for k, v in cc.items()
                  if k not in CAUSE_VALUES and k != "null"]
        out.append(f"  {CAUSE_FIELD:20s} {'  '.join(parts)}")
        broke = sum(cc.get(k, 0) for k in CAUSE_VALUES if k != "ok")
        if broke:
            out.append(f"  {'':20s} {broke} cause(s) broke a rule -- these are "
                       f"defects, not opinions")
    unc = collections_counter(s["scores"].get("uncertain") or [] for s in ok)
    if unc:
        out.append(f"  abstentions: {dict(unc)}")
    return out


def collections_counter(iterables):
    from collections import Counter
    c: Counter = Counter()
    for it in iterables:
        c.update(it if isinstance(it, list) else [])
    return c


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("batch", help="directory holding qa_records.jsonl, or the file")
    ap.add_argument("--rubric", default="Prompts_And_Pipeline/llm-rubric-v4.md")
    ap.add_argument("--backend", choices=["ollama", "transformers"], default="ollama")
    ap.add_argument("--judge-model", default="qwen3.6-35b-a3b-iq4xs",
                    help="the model doing the grading. If this is the model that "
                         "GENERATED the answers, say so in the write-up: every v4 "
                         "check has ground truth in the prompt, but a self-judged run "
                         "is still worth reporting as one.")
    ap.add_argument("--ollama-host", default="http://localhost:11434")
    ap.add_argument("--ollama-num-ctx", type=int, default=12288)
    ap.add_argument("--device-map", default="auto")
    ap.add_argument("--max-new-tokens", type=int, default=1200)
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--max-retries", type=int, default=2)
    ap.add_argument("--limit", type=int, default=0, help="score only the first N")
    ap.add_argument("--faults-only", action="store_true",
                    help="skip the records with no recorded error; they have no "
                         "inferred_cause, so cause_check is null for all of them")
    ap.add_argument("--self-test", action="store_true",
                    help="score deliberately broken records and report whether the "
                         "judge caught them, then correct records it must not flag. "
                         "Run this before trusting any score.")
    ap.add_argument("--print-prompt", action="store_true",
                    help="assemble the first record's prompt, print it, and exit "
                         "without loading a model. Checks the [GROUND_TRUTH] block "
                         "on a laptop before a GPU job is queued.")
    ap.add_argument("-o", "--output", default=None)
    args = ap.parse_args()

    path = Path(args.batch)
    f = path / "qa_records.jsonl" if path.is_dir() else path
    recs = [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
    recs = [r for r in recs if r.get("validation_status") == "valid" and r.get("qa")]
    if args.faults_only:
        recs = [r for r in recs if (r.get("grounding") or {}).get("faults")]

    prompts = extract_rubric_prompts(Path(args.rubric))
    p_answer, p_cause = prompts
    print(f"rubric: {args.rubric}")
    print(f"  prompt A (answer)  {len(p_answer)} chars")
    if p_cause:
        print(f"  prompt B (cause)   {len(p_cause)} chars  -- run only on records "
              f"with an inferred_cause")
        for bad in ("cause_check", "inferred_cause"):
            if bad in p_answer:
                print(f"  WARNING: prompt A mentions {bad!r}. The whole point of the "
                      f"split is that it does not.")
    else:
        print("  single-fence rubric: one call per record (v2/v3 behaviour)")
    print(f"judge:  {args.judge_model} via {args.backend}")

    if args.print_prompt:
        if not recs:
            raise SystemExit("no valid records in this batch")
        pick = next((r for r in recs if (r.get("grounding") or {}).get("faults")),
                    recs[0])
        tag = (f"{pick['trial_id']} {(pick.get('grounding') or {}).get('gesture','')}"
               f" ({'has a recorded fault' if (pick.get('grounding') or {}).get('faults') else 'clean record'})")
        print(f"\n=== PROMPT A (answer) for {tag} ===\n")
        print(build_prompt(p_answer, pick))
        if p_cause and has_cause(pick):
            print(f"\n=== PROMPT B (cause) for {tag} ===\n")
            print(build_cause_prompt(p_cause, pick))
        return 0

    processor = model = None
    if args.backend == "transformers":
        processor, model = load_text_model(args.judge_model, args.device_map)

    if args.self_test:
        mb = [r for r in recs if "events" in (r.get("grounding") or {})]
        if mb:
            # Seed one fault record and one clean one. The clean case is the point:
            # a judge that waves through an invented complication cannot be trusted
            # on a batch that is three quarters negatives.
            # A single bleed if there is one: one finding keeps each variant to one
            # defect, and bleeding is 83% of the findings, so it is the case the
            # judge most needs to get right.
            single = [r for r in mb if r["grounding"].get("has_event")
                      and len(r["grounding"].get("events") or []) == 1]
            withev = next((r for r in single if r["grounding"]["events"][0]
                           .get("event_type") == "Bleeding"),
                          next(iter(single), next((r for r in mb if r["grounding"]
                                                   .get("has_event")), None)))
            without = next((r for r in mb if not r["grounding"].get("has_event")), None)
            base = withev or without
            cases = ((corrupt_multibypass(withev) if withev else [])
                     + (corrupt_multibypass(without) if without else []))
            clean = controls_multibypass(withev, without)
        else:
            base = next((r for r in recs
                         if (r.get("grounding") or {}).get("faults")), None)
            if base is None:
                raise SystemExit("no fault record to corrupt")
            cases = corrupt(base)
            clean = controls(base)
        label = (base.get("grounding") or {}).get("gesture") or \
                (base.get("grounding") or {}).get("step_name") or ""
        print(f"\nself-test on {base['trial_id']} {label}: "
              f"{len(cases)} broken variants that must be caught, "
              f"{len(clean)} correct ones that must not be.")
        caught = 0
        gated = [c for c in cases if c[0] not in COMPUTED]
        for name, field, bad in cases:
            r = judge(prompts, bad, args, processor, model)
            v = r.get(field)
            hit = is_defect(field, v) is True
            if name in COMPUTED:
                print(f"  {'caught ' if hit else 'missed '} {field:20s} "
                      f"returned {v!r}  -- {name}  [not gated: checked by "
                      f"{COMPUTED[name]}]")
                continue
            caught += hit
            print(f"  {'CAUGHT ' if hit else 'MISSED '} {field:20s} "
                  f"returned {v!r}  -- {name}")
            if not hit:
                print(f"      judge said: {r.get('evaluator_notes')}")
            if r.get("_parse_failed"):
                print(f"      unparseable: {r.get('_raw','')[:120]}")
        cases = gated
        # The other direction. The broken variants measure whether the judge can find a
        # defect; they cannot detect a judge that also flags correct records. The
        # discarded v3 draft passed 4/4 while its scope deductions rose from 3 of 295 to
        # 49, almost all of them spurious, and the gate called that healthy.
        false_alarms = 0
        for name, field, good in clean:
            r = judge(prompts, good, args, processor, model)
            v = r.get(field)
            ok = is_defect(field, v) is False
            false_alarms += not ok
            print(f"  {'PASSED ' if ok else 'FLAGGED'} {field:20s} "
                  f"returned {v!r}  -- {name}")
            if not ok:
                print(f"      judge said: {r.get('evaluator_notes')}")
        total = len(cases) + len(clean)
        print(f"\n{caught}/{len(cases)} defects caught, "
              f"{len(clean) - false_alarms}/{len(clean)} correct records left alone.")
        if false_alarms:
            print("A judge that marks down a correct record will mark down the batch. "
                  "This is\nas disqualifying as missing a defect, and harder to notice "
                  "in the scores.")
        caught_all = caught == len(cases) and false_alarms == 0
        print(f"{caught + len(clean) - false_alarms}/{total} overall. A judge that "
              f"fails either direction cannot be\ntrusted on the real batch.")
        # 2, not 1, and the distinction is load-bearing. Exit 1 is what an uncaught
        # exception also produces, so the caller could not tell "the judge scored the
        # broken records and let them pass" from "the judge never loaded". Job 30458
        # crashed on the model load and the sbatch reported "the judge missed at least
        # one seeded defect. Fix the rubric wording" -- sending us to read the rubric
        # when the rubric had never been used. 2 means the test ran and the judge
        # failed it; anything else means the test did not run.
        return 0 if caught_all else 2

    if args.limit:
        recs = recs[:args.limit]
    out = Path(args.output) if args.output else (
        (path if path.is_dir() else path.parent) / "rubric_scores.jsonl")
    scored = []
    with out.open("w", encoding="utf-8") as sink:
        for i, r in enumerate(recs, 1):
            s = judge(prompts, r, args, processor, model)
            g = r.get("grounding") or {}
            row = {"qa_id": r["qa_id"], "trial_id": r["trial_id"],
                   "gesture": (g.get("gesture") or g.get("step_name")
                               or g.get("phase_name")),
                   # "has_fault" means "was something recorded here", and the two
                   # dataset shapes spell that differently. Reading only "faults"
                   # marked every MultiBypass row clean, which would have made the
                   # report claim 74 negatives where there are 26.
                   "has_fault": bool(g.get("faults")) or bool(g.get("has_event")),
                   "judge_model": args.judge_model, "rubric": args.rubric,
                   "scores": s}
            scored.append(row)
            sink.write(json.dumps(row, ensure_ascii=False) + "\n")
            sink.flush()
            if i % 10 == 0 or i == len(recs):
                print(f"  {i}/{len(recs)}")

    print(f"\nwrote {out}")
    for line in summarise(scored):
        print(line)
    print("\nRead the three scores separately, never summed. cause_check is a count "
          "per\nvalue, and 'ok' means the cause broke none of three rules -- not that "
          "it is\ncorrect. Nothing here scores whether a cause is the right "
          "explanation; run\ncause_genericity.py for how boilerplate they are, and ask "
          "a surgeon whether\nthey are true.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
