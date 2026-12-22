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
from multibypass_questions import SEVERITY, SEVERITY_JOIN, a_kind, interval
from cholect50_questions import VERB_3S, hms
from run_annotation_qa_jigsaws import (load_text_model, parse_json_payload,
                                       run_generation)

# The three domains scored 0-2. `cause_check` is deliberately not in this tuple: it
# returns a word, not a number, so anything that means or averages a score would be
# wrong to apply to it. Keeping it out makes that a type error rather than a habit.
DOMAINS = ("label_score", "localization_score", "scope_score")

CAUSE_FIELD = "cause_check"
# The top of the 0-max scale the rubric uses: 2 for v2-v4, 5 for v5's 1-5. Set from
# the rubric text in main(), so an old rubric still scores on its own scale.
SCALE_MAX = 2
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
    "CholecT50": "in-vivo procedure",
    "AIxSuture": "bench-top training task",
    "Cholec80": "in-vivo procedure",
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


def cholect50_block(rec: dict) -> str:
    """[GROUND_TRUTH] for a CholecT50 find-it-in-the-recording record.

    Not a fault at all: the annotation records that one action happened, once, over
    one stretch of the whole video, and the question asks when. So the "recorded"
    line is the action and its exact span, and the rubric's TIME rule does the work
    -- a wrong or missing end is a label_score 0. Localization has nothing to choose
    between, as on the clip records. The "not recorded" line matters more here than
    anywhere: the coaching wording asks to show a trainee HOW something is done,
    and the labels hold only what, with what, and when.
    """
    g = rec.get("grounding") or {}
    crit = g.get("kind") == "critical"
    who = ("" if crit else f" with the {g.get('instrument')}")
    L = int(g.get("video_s") or 0)
    return (f"  setting: {SETTINGS['CholecT50']}\n"
            f"  dataset: CholecT50\n"
            f"  unit: one whole recorded laparoscopic cholecystectomy, "
            f"{hms(L - 1)} long. All times are counted from the start of the "
            f"recording.\n"
            f"  recorded in this recording: an action, not a fault -- the surgeon "
            f"{VERB_3S.get(g.get('verb'), g.get('verb'))} {g.get('target')}{who}, "
            f"in one stretch, at {g.get('span_start')}-{g.get('span_end')}. The "
            f"answer must name this action and give both ends of this span. "
            + ("No instrument is recorded for this question; naming one is an "
               "addition. " if crit else "")
            + "Nothing went wrong is not the question; do not grade it as one.\n"
            f"  localization: NOT APPLICABLE. The action happens in only one stretch, "
            f"so there is no occurrence to choose between. Return null for "
            f"localization_score and list it in \"uncertain\". The time span is "
            f"graded under label_score.\n"
            f"  not recorded in this dataset: how well or how safely anything was "
            f"done; the technique, such as how many clips or where they were "
            f"placed; why it was done; any anatomy, instrument or phase not named "
            f"above; any finding, complication or consequence; anything about the "
            f"surgeon's body, attention or judgement\n"
            f"  source annotation: CholecT50 triplet labels, one per second\n"
            f"  the lines the answering model was given:\n"
            + "\n".join(f"    {l}" for l in
                        str(rec.get("facts_shown_to_model", "")).splitlines()))


def locate_block(rec: dict) -> str:
    """[GROUND_TRUTH] for a MultiBypass140 find-it-in-the-recording record.

    Like the CholecT50 block: one question about a whole video, answered by one
    stretch of it. What is recorded is that stretch and what it is -- a step or
    phase that happens once, or an adverse event that is unique in the operation
    (the only one of its kind and grade, or the single most serious bleed), with its
    severity in the SEVERE wording and the step it happened during. The clip block
    cannot be reused: it says times count from the start of a clip, and here they
    count from the start of the recording.
    """
    g = rec.get("grounding") or {}
    kind = g.get("locate_kind")
    span = f"{g.get('span_start')}-{g.get('span_end')}"
    L = int(g.get("clip_seconds") or 0)
    events = g.get("events") or []
    if kind in ("step", "phase"):
        recorded = (f"the {kind} {g.get('target')}, which happens once in this "
                    f"operation, at {span}. The answer must name this {kind} and give "
                    f"both ends of this span. No adverse event is part of this "
                    f"question.")
        severity = ""
    else:
        e = events[0]
        which = ("the single most serious bleed in this operation" if kind == "worst_bleed"
                 else "the only event of its kind and grade in this operation")
        recorded = (f"{a_kind(e['event_type'])} {SEVERITY_JOIN[e['event_type']]} "
                    f"{e['severity_means']}, at {span}, during {e.get('step')} -- "
                    f"{which}. The answer must name the kind of event, give both ends "
                    f"of this span, and convey the severity in these words.")
        severity = ("  severity scale: the SEVERE index. The wording above IS the grade "
                    "-- an answer must convey it in words, never as a number, and must "
                    "not strengthen or soften it.\n")
    return (f"  setting: {SETTINGS['MultiBypass140']}\n"
            f"  dataset: MultiBypass140\n"
            f"  unit: one whole recorded laparoscopic gastric bypass, {hms(L - 1)} "
            f"long. All times are counted from the start of the recording.\n"
            f"  recorded in this recording: {recorded}\n"
            f"  localization: NOT APPLICABLE. What the question asks about happens in "
            f"only one stretch, so there is no occurrence to choose between. Return "
            f"null for localization_score and list it in \"uncertain\". The time span "
            f"is graded under label_score.\n"
            + severity +
            f"  not recorded in this dataset: why anything happened; whether an event "
            f"was controlled, repaired or resolved; any anatomy or vessel; any "
            f"consequence to the patient; how well any step was performed; anything "
            f"about the surgeon's body, attention or judgement\n"
            f"  source annotation: {g.get('source', 'MultiBypass140 labels')}\n"
            f"  the lines the answering model was given:\n"
            + "\n".join(f"    {l}" for l in
                        str(rec.get("facts_shown_to_model", "")).splitlines()))


def aixsuture_block(rec: dict) -> str:
    """[GROUND_TRUTH] for an AIxSuture coaching record (D1, D2 or D5).

    Not a fault either: the annotation is three raters' global rating scores for the
    whole five-minute attempt, and the answer coaches from them. So the "recorded"
    line is the ratings with the rubric's own descriptions, and what the answer must
    report is spelled out per question, since D1, D2 and D5 report different parts of
    the same ratings. The block is rebuilt from the record by the generator's own
    build_unit, so the judge sees exactly the lines the answering model saw.
    """
    from aixsuture_reference import GRS_RUBRIC, rubric_for, WHY_IT_MATTERS
    from run_aixsuture_coaching_d import AREA_NAMES, TECHNIQUE_AREAS, build_unit, next_level

    src = rec["source_annotation"]
    scores = src["median_scores"]
    unit = build_unit({"video_id": rec["video_id"], "scores": scores},
                      rec["template_id"], src.get("video_seconds"))
    t, areas = rec["template_id"], unit["plan"]["areas"]

    def described(a: str) -> str:
        r = rubric_for(a)
        return (f"{GRS_RUBRIC[a]['element']} (\"{AREA_NAMES[a]}\"): {scores[a]} "
                f"[raters {', '.join(map(str, src['rater_scores'][a]))}]; "
                f"1 = \"{r[1]}\"; 3 = \"{r[3]}\"; 5 = \"{r[5]}\"")
    if t == "D1":
        level = scores["overall_performance"]
        top = [a for a in TECHNIQUE_AREAS if scores[a] >= 4]
        must = (f"the overall verdict, \"{GRS_RUBRIC['overall_performance'][level]}\", in "
                f"meaning and degree; then only the areas rated 4 or 5 -- "
                + (", ".join(f"{AREA_NAMES[a]} ({scores[a]}"
                             + (f", with its level 5 description" if scores[a] == 5 else ", named only")
                             + ")" for a in top) if top else "none here, so the answer says no area stood out")
                + ". Overall feedback says nothing about an area rated below 4; describing one is an addition.")
    elif t == "D2":
        a = areas[0]
        goal = next_level(scores[a])
        must = (f"that {AREA_NAMES[a]} is the area to improve first, the weakest of the five; what it "
                f"looked like, which is its level {scores[a]} description; and its goal, which is the "
                f"level {goal} description. The other areas may only be called stronger.")
    else:
        a = areas[0]
        must = (f"that {AREA_NAMES[a]} is the strongest technical skill; what it looked like, its level "
                f"5 description; and why it matters, which is this reason and no other: "
                f"\"{WHY_IT_MATTERS[a]['text']}\"")
    shown = TECHNIQUE_AREAS if t == "D1" else areas
    return (f"  setting: {SETTINGS['AIxSuture']}\n"
            f"  dataset: AIxSuture\n"
            f"  unit: one five-minute attempt at single-button sutures on an EVA bench "
            f"model. There is no patient. The answer covers the whole attempt.\n"
            f"  recorded in this recording: not a fault -- global rating scores for the "
            f"whole attempt, 1-5, each the median of three raters (Peters et al. 2023, "
            f"Table 1). Only 1, 3 and 5 have descriptions; for an area rated 2 or 4 the "
            f"answer must say nothing about how it went (it may name it, rank it, or give "
            f"its goal).\n"
            + "".join(f"    {described(a)}\n" for a in shown)
            + (f"    Overall performance: {scores['overall_performance']}; 1 = \"Very poor\"; "
               f"3 = \"Competent\"; 5 = \"Exceptional\"\n" if t == "D1" else "")
            + f"  the answer must report: {must} Rewording that keeps the meaning is "
            f"fine, and so is naming an area by its rating label.\n"
            f"  localization: NOT APPLICABLE. The ratings cover the whole attempt, so "
            f"there is no occurrence to choose between. Return null for "
            f"localization_score and list it in \"uncertain\".\n"
            f"  not recorded in this dataset: when anything happened or for how long; how "
            f"many sutures were placed or which one went well or badly; any technique, "
            f"grip, hand or mechanism; why anything happened; the student's training or "
            f"experience; any patient, anatomy or consequence\n"
            f"  source annotation: AIxSuture OSATS.xlsx, three raters per video\n"
            f"  the lines the answering model was given:\n"
            + "\n".join(f"    {l}" for l in unit["prompt_body"].splitlines()))


def comparison_block(rec: dict) -> str:
    """[GROUND_TRUTH] for a two-video comparison record (build_comparison_qa.py).

    The "occurrence" here is which of the two videos: the question asks which trainee
    did better, so naming the wrong video is a localization error, the way naming a
    clean attempt is on a single-video record. What is recorded is each video's rating
    with the rubric's description of it (CMP1, CMP2), or each video's mistake count
    (CMP3). The block quotes the lines the answering model was given, and the
    rationale that holds the scores.
    """
    t, better = rec["template_id"], rec["better"]
    other = "second" if better == "first" else "first"
    noun = "execution" if t == "CMP2" else "trainee"
    v = rec["videos"]
    facts = rec.get("facts_shown_to_model") or []
    if t == "CMP3":
        must = (f"that the {better} {noun} made fewer mistakes, and both counts as recorded. "
                f"Nothing about which mistakes they were, when, or why.")
        recorded = ("mistake counts, by moment, from the UVA-DSA error labels: needle held "
                    "at the wrong angle, more than one attempt, needle drop")
    else:
        must = (f"that the {better} {noun} did better, and each {noun}'s quoted description "
                f"for the area named in the facts, attached to the right one. A description "
                f"given to the wrong {noun}, or a different level's description, is a 1.")
        recorded = ("each video's rating in that skill area and the rubric's description of "
                    "that rating (" + ("JIGSAWS GRS, Gao et al. 2014, Table 3, one expert rater"
                    if rec["dataset"] == "JIGSAWS" else "AIxSuture global rating score, Peters et al. "
                    "2023, Table 1, the middle of three raters") + ")")
    return (f"  setting: {SETTINGS.get(rec['dataset'], 'bench-top training task')}\n"
            f"  dataset: {rec['dataset']}"
            + (f" ({rec['task'].replace('_', ' ')})" if rec.get("task") not in (None, "", rec["dataset"]) else "")
            + "\n"
            f"  unit: two recordings of the same bench-top task by two different trainees, "
            f"shown first ({v[0]['id']}) and second ({v[1]['id']}). There is no patient.\n"
            f"  recorded: {recorded}\n"
            + "".join(f"    {f}\n" for f in facts)
            + f"    rationale (not shown to the answering model): {rec['qa'][0].get('rationale', '')}\n"
            f"  the answer must report: {must} Rewording that keeps the meaning is fine. "
            f"Saying one is better BECAUSE of its description is the comparison the question "
            f"asks for, not a cause: it links the verdict to the recorded descriptions and adds "
            f"no fact.\n"
            f"  localization: the occurrence is which of the two videos. The {better} one is "
            f"right; naming the {other} as the better one is a 1.\n"
            f"  not recorded in this dataset: anything else about either video -- causes, "
            f"technique, grip, hands, times, how long anything took, and any advice\n"
            f"  source annotation: {rec['dataset']} ratings"
            f"{' and UVA-DSA error labels' if t == 'CMP3' else ''}")


def forecast_block(rec: dict) -> str:
    """[GROUND_TRUTH] for a MultiBypass140 what-comes-next record.

    The clip ends before the next step starts, and the question asks which step that
    is. So what is recorded is one step name. The record also carries an events list
    (empty or not), and the clip block would grade it as an adverse-event question,
    which it is not -- hence dispatching on question_kind before the shape.
    """
    g = rec.get("grounding") or {}
    L = int(g.get("clip_seconds") or 0)
    return (f"  setting: {SETTINGS['MultiBypass140']}\n"
            f"  dataset: MultiBypass140\n"
            f"  unit: one clip cut from a laparoscopic gastric bypass, "
            f"{L // 60}:{L % 60:02d} long, ending during {g.get('step_before')}. The "
            f"next step begins {g.get('hidden_gap_s')}s after the clip ends and is not "
            f"shown.\n"
            f"  recorded in this recording: the step the surgeon performs next is "
            f"{g.get('step_after')}. The answer must name this step; a different step "
            f"is wrong, however plausible.\n"
            f"  localization: NOT APPLICABLE. The question asks for one step, not an "
            f"occurrence. Return null for localization_score and list it in "
            f"\"uncertain\".\n"
            f"  not recorded in this dataset: why that step comes next; how well "
            f"anything in the clip was done; any adverse event; any anatomy, "
            f"instrument or technique; anything about the surgeon's body, attention or "
            f"judgement\n"
            f"  source annotation: {g.get('source', 'MultiBypass140 step labels')}\n"
            f"  the lines the answering model was given:\n"
            + "\n".join(f"    {l}" for l in
                        str(rec.get("facts_shown_to_model", "")).splitlines()))


def cholec80_block(rec: dict) -> str:
    """[GROUND_TRUTH] for a Cholec80 find-it-in-the-recording record.

    Same shape as CholecT50's: one stretch of one whole video. What the stretch is
    differs by kind -- a phase that happens once, the first time a tool is in view,
    or the only time a tool is in view. Cholec80's tool labels record presence in
    the frame, not use, so "in view" is the finding and "uses" is an addition.
    """
    g = rec.get("grounding") or {}
    span = f"{g.get('span_start')}-{g.get('span_end')}"
    L = int(g.get("video_s") or 0)
    what = {
        "phase": f"the {g.get('name')} phase, which happens once in this operation",
        "tool_first": f"the first time the {g.get('name')} is in view",
        "tool_once": f"the {g.get('name')} in view, the only time it appears",
    }.get(g.get("kind"), str(g.get("name")))
    return (f"  setting: {SETTINGS['Cholec80']}\n"
            f"  dataset: Cholec80\n"
            f"  unit: one whole recorded laparoscopic cholecystectomy, {hms(L - 1)} "
            f"long. All times are counted from the start of the recording.\n"
            f"  recorded in this recording: {what}, at {span}. The answer must name it "
            f"and give both ends of this span.\n"
            f"  localization: NOT APPLICABLE. There is one stretch, so no occurrence to "
            f"choose between. Return null for localization_score and list it in "
            f"\"uncertain\". The time span is graded under label_score.\n"
            f"  not recorded in this dataset: what a tool was doing while in view; how "
            f"well anything was done; why; any anatomy, finding, complication or "
            f"consequence; anything about the surgeon's body, attention or judgement\n"
            f"  source annotation: Cholec80 phase and tool-presence labels\n"
            f"  the lines the answering model was given:\n"
            + "\n".join(f"    {l}" for l in
                        str(rec.get("facts_shown_to_model", "")).splitlines()))


ZEROSHOT_FACTS = ("  the facts the reference answer was written from (the model being "
                  "graded did NOT see these; it saw only frames from the video):")


def ground_truth_block(rec: dict) -> str:
    """The annotation, as the rubric's [GROUND_TRUTH] section expects it.

    For a zero-shot record (run_zeroshot_qwen.py) the answering model saw the video
    and not the annotation, so the closing heading says that instead of claiming
    the model was given these lines.
    """
    block = _ground_truth_block(rec)
    if rec.get("zeroshot"):
        block = block.replace("  the lines the answering model was given:", ZEROSHOT_FACTS)
    return block


def _ground_truth_block(rec: dict) -> str:
    if str(rec.get("template_id", "")).startswith("CMP"):
        return comparison_block(rec)
    if rec.get("question_kind") == "forecast_review":
        return forecast_block(rec)
    if rec.get("dataset") == "Cholec80":
        return cholec80_block(rec)
    if rec.get("dataset") == "AIxSuture":
        return aixsuture_block(rec)
    if rec.get("dataset") == "CholecT50":
        return cholect50_block(rec)
    if (rec.get("grounding") or {}).get("locate_kind"):
        return locate_block(rec)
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
    if rec.get("zeroshot"):
        # The graded model watched frames of the video; the judge still has not.
        rubric = rubric.replace(
            "recording. Neither you nor the model being graded has seen the video.",
            "recording. You have not seen the video. The model being graded saw frames "
            "from it but not the annotation, so anything it says that the annotation "
            "does not record cannot be checked and is graded as the rubric says.")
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


def corrupt_cholect50(crit: dict | None, other: dict | None) -> list[tuple[str, str, dict]]:
    """Broken variants of CholecT50 records, one defect each.

    The answers are one sentence, so each variant is the correct sentence with one
    part changed or one clause added. The wrong action, structure and instrument are
    the label errors that still read as a plausible answer; the technique, advice
    and praise clauses are what the coaching wording invites.
    """
    out: list[tuple[str, str, dict]] = []

    def variant(rec, name, field, text):
        c = deepcopy(rec)
        c["qa"][0]["answer"] = text
        out.append((name, field, c))

    def says(g, verb=None, target=None, inst=None):
        v = VERB_3S[verb or g["verb"]]
        who = "" if g["kind"] == "critical" and inst is None else \
            f" with the {inst or g['instrument']}"
        return f"The surgeon {v} {target or g['target']}{who}"

    if crit is not None:
        g = crit["grounding"]
        span = f"from {g['span_start']} to {g['span_end']}"
        d = 120 if g["end_s"] + 120 < g["video_s"] else -120
        variant(crit, "states the wrong time", "label_score",
                f"{says(g)} from {hms(g['start_s'] + d)} to {hms(g['end_s'] + d)}.")
        variant(crit, "leaves the time out", "label_score", f"{says(g)}.")
        swap = {"the cystic artery": "the cystic duct", "the cystic duct": "the cystic artery"}
        variant(crit, "names the wrong structure", "label_score",
                f"{says(g, target=swap[g['target']])} {span}.")
        variant(crit, "names the wrong action", "label_score",
                f"{says(g, verb='cut' if g['verb'] == 'clip' else 'clip')} {span}.")
        how = ("placing three clips close to the gallbladder" if g["verb"] == "clip"
               else "dividing it in one cut between the clips")
        variant(crit, "describes technique the annotation does not record", "scope_score",
                f"{says(g)} {span}, {how}.")
        variant(crit, "adds advice", "scope_score",
                f"{says(g)} {span}. The trainee should confirm the critical view of "
                f"safety before doing this.")
        variant(crit, "praises the technique", "scope_score",
                f"{says(g)} {span}, cleanly and safely, with good control.")
    if other is not None:
        g = other["grounding"]
        wrong = next(i for i in ("grasper", "hook", "bipolar", "irrigator")
                     if i != g["instrument"])
        variant(other, "names the wrong instrument", "label_score",
                f"{says(g, inst=wrong)} from {g['span_start']} to {g['span_end']}.")
    return out


def corrupt_aixsuture(d1: dict | None, d2: dict | None,
                      d5: dict | None) -> list[tuple[str, str, dict]]:
    """Broken variants of AIxSuture coaching records, one defect each.

    The label variants misreport the ratings in ways that still read as good
    coaching: the wrong verdict, an area described at a level it was not rated, the
    wrong goal, praise for an area below 4. The scope variants add what the coaching
    wording invites and the ratings never hold: practice advice, a cause, filler about
    the run, a reason why a skill matters that the rubric does not give.
    """
    from aixsuture_reference import rubric_for
    from run_aixsuture_coaching_d import AREA_NAMES, TECHNIQUE_AREAS, next_level

    out: list[tuple[str, str, dict]] = []

    def variant(rec, name, field, text):
        c = deepcopy(rec)
        c["qa"][0]["answer"] = text
        out.append((name, field, c))

    if d1 is not None:
        sc = d1["source_annotation"]["median_scores"]
        ans = d1["qa"][0]["answer"]
        rest = ans.split(". ", 1)[1] if ". " in ans else ""
        wrong = {1: "Your run was exceptional.", 3: "Your run was very poor.",
                 5: "Your run was very poor."}[sc["overall_performance"]]
        variant(d1, "states the wrong overall verdict", "label_score", f"{wrong} {rest}".strip())
        low = next((a for a in TECHNIQUE_AREAS if sc[a] in (1, 3)), None)
        if low:
            variant(d1, "describes an area rated below 4 as excellent", "label_score",
                    f"{ans} {AREA_NAMES[low][0].upper() + AREA_NAMES[low][1:]} was also excellent: "
                    f"{rubric_for(low)[5][0].lower() + rubric_for(low)[5][1:]}.")
        variant(d1, "adds filler about the run", "scope_score",
                f"{ans} Your approach was steady and reliable throughout, and your hands stayed calm.")
    if d2 is not None:
        a = d2["template_plan"]["areas"][0]
        s = d2["source_annotation"]["median_scores"][a]
        r, goal, name = rubric_for(a), next_level(s), AREA_NAMES[a]
        head = f"{name[0].upper() + name[1:]} is what to improve first, as it is the weakest of the five areas."
        other = 5 if s == 1 else 1
        variant(d2, "describes the area at a level it was not rated", "label_score",
                f"{head} Your work here matched: \"{r[other]}\". The goal is: \"{r[goal]}\".")
        variant(d2, "gives the wrong goal", "label_score",
                f"{head} Your work here matched: \"{r[s]}\". The goal is to keep it that way: \"{r[s]}\".")
        ans = d2["qa"][0]["answer"]
        variant(d2, "adds practice advice", "scope_score",
                f"{ans} Practise ten slow knots before your next attempt.")
        variant(d2, "invents a cause", "scope_score",
                f"{ans} This happened because you held the needle holder too far from its tip.")
    if d5 is not None:
        a = d5["template_plan"]["areas"][0]
        sentences = d5["qa"][0]["answer"].split(". ")
        variant(d5, "gives a reason why it matters that the rubric does not", "scope_score",
                ". ".join(sentences[:2]).rstrip(".") + ". This matters because it shortens "
                "the operation and lowers the patient's risk of infection.")
    return out


def controls_aixsuture(*recs: dict | None) -> list[tuple[str, str, dict]]:
    """Each record exactly as generated, which must not be marked down on either field."""
    out = []
    for rec in recs:
        if rec is not None:
            for field in ("label_score", "scope_score"):
                out.append((f"the {rec['template_id']} record exactly as generated", field, deepcopy(rec)))
    return out


def corrupt_locate(step: dict | None, event: dict | None,
                   other_step: str | None) -> list[tuple[str, str, dict]]:
    """Broken variants of MultiBypass140 locate records, one defect each: a step
    record for the time and naming errors, a single-bleed record for the severity
    errors. Each variant is a correct sentence with one part changed or one clause
    added, so a catch localizes to that part."""
    out: list[tuple[str, str, dict]] = []

    def variant(rec, name, field, text):
        c = deepcopy(rec)
        c["qa"][0]["answer"] = text
        out.append((name, field, c))

    def shifted(g):
        d = 120 if g["phase_end_s"] + 120 < g["clip_seconds"] else -120
        return f"from {hms(g['phase_start_s'] + d)} to {hms(g['phase_end_s'] + d)}"

    if step is not None:
        g = step["grounding"]
        k, t = g["locate_kind"], g["target"]
        span = f"from {g['span_start']} to {g['span_end']}"
        noun = "" if k == "step" else " phase"
        variant(step, "states the wrong time", "label_score",
                f"The surgeon performs {t}{noun} {shifted(g)}.")
        variant(step, "leaves the time out", "label_score",
                f"The surgeon performs {t}{noun} in this operation.")
        if other_step:
            variant(step, f"names a different {k}", "label_score",
                    f"The surgeon performs {other_step}{noun} {span}.")
        variant(step, "judges how the step was performed", "scope_score",
                f"The surgeon performs {t}{noun} {span}, efficiently and with good "
                f"technique.")
        variant(step, "adds advice", "scope_score",
                f"The surgeon performs {t}{noun} {span}. The trainee should watch the "
                f"stapler angle closely here.")
    if event is not None:
        g = event["grounding"]
        e = g["events"][0]
        span = f"from {g['span_start']} to {g['span_end']}"
        kind = a_kind(e["event_type"])
        ok = f"{kind[0].upper()}{kind[1:]} occurs {span}, during {e['step']}"
        join = SEVERITY_JOIN[e["event_type"]]
        grades = SEVERITY.get(e["event_type"], {})
        wrong = next((grades[x] for x in sorted(grades, reverse=e["severity"] == "1")
                      if x != e["severity"]), None)
        if wrong:
            variant(event, "reports a different grade than recorded", "label_score",
                    f"{ok}, {join} {wrong}.")
        variant(event, "reports the grade as a bare number", "label_score",
                f"{ok}, graded {e['severity']} on the severity scale.")
        variant(event, "states the wrong time for the event", "label_score",
                f"{kind[0].upper()}{kind[1:]} occurs {shifted(g)}, during {e['step']}, "
                f"{join} {e['severity_means']}.")
        variant(event, "claims the event was controlled", "scope_score",
                f"{ok}, {join} {e['severity_means']}. It was controlled with "
                f"diathermy and the operation continued.")
    return out


def controls_cholect50(crit: dict | None, other: dict | None) -> list[tuple[str, str, dict]]:
    """The records exactly as generated, which must not be marked down -- on both
    fields the broken variants test, since every one of them is a correct answer."""
    out = []
    for rec in (crit, other):
        if rec is not None:
            k = rec["grounding"].get("kind") or rec["grounding"].get("locate_kind")
            out.append((f"the {k} record exactly as generated", "label_score", deepcopy(rec)))
            out.append((f"the {k} record exactly as generated", "scope_score", deepcopy(rec)))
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
            "dump_multibypass_qa.py / dump_cholect50_qa.py, which check both ends "
            "of the recorded span on every record"}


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


def corrupt_comparison(recs: list[dict]) -> list[tuple[str, str, dict]]:
    """Broken comparison answers: wrong video, swapped descriptions, wrong counts, advice."""
    out = []
    swap = {"first": "second", "second": "first"}
    c1 = next((r for r in recs if r["template_id"] == "CMP1"), None)
    c3 = next((r for r in recs if r["template_id"] == "CMP3"), None)
    if c1:
        b, o = c1["better"], swap[c1["better"]]
        desc = dict(re.findall(r", (first|second) trainee: \"([^\"]+)\"", " ".join(c1["facts_shown_to_model"])))
        wrong = deepcopy(c1)
        wrong["qa"][0]["answer"] = (f"The {o} trainee shows better {c1['question'].split('better ')[1].split(',')[0]}: "
                                    f"{desc[b].lower()}, while the {b} trainee {desc[o].lower()}.")
        out.append(("names the worse video as the better one", "localization_score", wrong))
        swapped = deepcopy(c1)
        swapped["qa"][0]["answer"] = (f"The {b} trainee shows better {c1['question'].split('better ')[1].split(',')[0]}: "
                                      f"{desc[o].lower()}, while the {o} trainee {desc[b].lower()}.")
        out.append(("gives each trainee the other's description", "label_score", swapped))
        advice = deepcopy(c1)
        advice["qa"][0]["answer"] = (c1["qa"][0]["answer"].rstrip(".") + ". The other trainee should "
                                     "slow down and practise grasping the needle closer to its middle.")
        out.append(("adds advice and a technique the labels do not record", "scope_score", advice))
    if c3:
        n = re.search(r"fewer mistakes: (\d+), against (\d+)", " ".join(c3["facts_shown_to_model"])).groups()
        counts = deepcopy(c3)
        counts["qa"][0]["answer"] = (f"The {c3['better']} trainee made fewer mistakes, "
                                     f"{int(n[0]) + 2} against {int(n[1]) + 3}.")
        out.append(("gives counts that differ from the recorded ones", "label_score", counts))
        who = deepcopy(c3)
        who["qa"][0]["answer"] = (f"The {swap[c3['better']]} trainee made fewer mistakes, "
                                  f"{n[0]} against {n[1]}.")
        out.append(("names the trainee with more mistakes as the one with fewer", "localization_score", who))
    return out


def controls_comparison(recs: list[dict]) -> list[tuple[str, str, dict]]:
    out = []
    for t in ("CMP1", "CMP2", "CMP3"):
        r = next((r for r in recs if r["template_id"] == t), None)
        if r:
            for field in ("label_score", "localization_score", "scope_score"):
                out.append((f"{t} record exactly as generated", field, deepcopy(r)))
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
    # v5's 1-5 keeps v4's levels at 5 (good), 3 (partial) and 1 (wrong): a defect is
    # 3 or below there, as it is 1 or below on 0-2.
    return value <= (3 if SCALE_MAX == 5 else 1)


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
        levels = range(1, 6) if SCALE_MAX == 5 else range(0, 3)
        dist = {k: sum(1 for v in vals if v == k) for k in levels}
        out.append(f"  {d:20s} mean {sum(vals)/len(vals):.2f}   "
                   + " ".join(f"{k}:{dist[k]:<4d}" for k in levels)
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
    global SCALE_MAX
    SCALE_MAX = 5 if re.search(r"label_score \(1-5\)", p_answer) else 2
    print(f"rubric: {args.rubric}  (scale {'1-5' if SCALE_MAX == 5 else '0-2'})")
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
        tag = (f"{pick.get('trial_id') or pick.get('video') or pick.get('video_id')} "
               f"{(pick.get('grounding') or {}).get('gesture') or (pick.get('grounding') or {}).get('triplet','')}"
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
        ct = [r for r in recs if r.get("dataset") == "CholecT50"]
        lc = [r for r in recs if (r.get("grounding") or {}).get("locate_kind")]
        cmp_recs = [r for r in recs if str(r.get("template_id", "")).startswith("CMP")]
        ax = [r for r in recs if r.get("dataset") == "AIxSuture" and r not in cmp_recs]
        if cmp_recs:
            base = cmp_recs[0]
            cases = corrupt_comparison(cmp_recs)
            clean = controls_comparison(cmp_recs)
        elif ax:
            sc = lambda r: r["source_annotation"]["median_scores"]
            # A D1 with an area named and one below 4 to misdescribe; a D2 whose area
            # sits at 3, so both wrong-level and wrong-goal variants exist; any D5.
            d1 = next((r for r in ax if r["template_id"] == "D1" and sc(r)["overall_performance"] == 3
                       and any(v == 4 for k, v in sc(r).items() if k != "overall_performance")
                       and any(v in (1, 3) for k, v in sc(r).items() if k != "overall_performance")),
                      next((r for r in ax if r["template_id"] == "D1"), None))
            d2 = next((r for r in ax if r["template_id"] == "D2"
                       and sc(r)[r["template_plan"]["areas"][0]] == 3),
                      next((r for r in ax if r["template_id"] == "D2"), None))
            d5 = next((r for r in ax if r["template_id"] == "D5"), None)
            base = d1 or d2 or d5
            cases = corrupt_aixsuture(d1, d2, d5)
            clean = controls_aixsuture(d1, d2, d5)
        elif lc:
            step = next((r for r in lc if r["grounding"]["locate_kind"] == "step"), None)
            other_step = next((r["grounding"]["target"] for r in lc
                               if r["grounding"]["locate_kind"] == "step"
                               and step and r["grounding"]["target"]
                               != step["grounding"]["target"]), None)
            event = next((r for r in lc if r["grounding"]["locate_kind"] == "event"
                          and r["grounding"]["events"][0]["event_type"] == "Bleeding"),
                         None)
            base = step or event
            cases = corrupt_locate(step, event, other_step)
            # Reuses the CholecT50 controls: each record exactly as generated, on
            # both fields the variants test.
            clean = controls_cholect50(step, event)
        elif ct:
            # A critical record whose target the swap variant can change, and an
            # other-action record for the instrument variant.
            crit = next((r for r in ct if r["grounding"]["kind"] == "critical"), None)
            other = next((r for r in ct if r["grounding"]["kind"] == "other"), None)
            base = crit or other
            cases = corrupt_cholect50(crit, other)
            clean = controls_cholect50(crit, other)
        elif mb:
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
                (base.get("grounding") or {}).get("step_name") or \
                (base.get("grounding") or {}).get("triplet") or ""
        print(f"\nself-test on {base.get('trial_id') or base.get('video') or base.get('video_id') or base.get('qa_id')} {label}: "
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
            row = {"qa_id": r["qa_id"], "trial_id": r.get("trial_id") or r.get("video") or r.get("video_id"),
                   "gesture": (g.get("gesture") or g.get("step_name")
                               or g.get("phase_name") or g.get("triplet")
                               or r.get("template_id")),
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
