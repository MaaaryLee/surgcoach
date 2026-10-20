#!/usr/bin/env python3
"""Severity questions for MultiBypass140, from the IAE labels in multibypass_labels.py.

A NEW question form, not a port. JIGSAWS and SAR-RARP50 record THAT something went
wrong; MultiBypass140 grades HOW BADLY on a published 1-5 scale, so it can ask a
question neither of the others supports. The rules in
Prompts_And_Pipeline/qa-design-rules.md are unchanged; four things differ.

THE UNIT IS A PHASE, AND THE QUESTION ASKS WHAT WENT WRONG IN IT, IF ANYTHING.

Two earlier designs were worse in opposite ways. The first named the event type AND
the step and asked only for the grade, so the answer contributed one fact and copied
the rest from the question -- a five-way classification written as prose. The second
named only the phase and asked about "the" event, which is unanswerable when a phase
holds several, so 257 usable events were discarded for having a neighbour and only
216 records survived.

Asking what went wrong in a phase, if anything, wastes nothing:

  1,257 phase-sized units in the dataset
    323 hold at least one usable event -- covering ALL 473 usable events
    934 hold none at all

The negatives are the point. A phase where nothing was recorded is a correct answer
of "nothing went wrong", and rule 1.2 says those are the only test of whether a model
invents a complication where none exists. JIGSAWS is 77% negatives and that property
is why it works; SAR-RARP50 is 8% and that is why it does not.

A phase holding an event we could NOT grade is neither. It is dropped rather than
called clean, because labelling a real complication as "nothing went wrong" would
teach the benchmark the one thing it must never learn.

NO INFERRED CAUSE. Earlier versions carried a second field holding a guess at why the
event happened. Nothing in this annotation records why -- an event is a run of
seconds with a type flag and a grade flag, and that is all -- so every one of those
sentences was invention, naming vessels and tissue planes that appear nowhere in the
data. The field is gone rather than constrained, because there was nothing to
constrain it against. Every clause of a record now traces to a line of the
annotation.

THE SCALE HAS PUBLISHED MEANINGS, so the facts use them. The labels are numbers, but
the SEVERE index the annotators followed defines each grade in words -- grade 1
bleeding is "very low amount of blood lost", grade 5 "very high". Handing the model a
bare integer would make every answer a number with a sentence wrapped round it; rule
4.2 says whatever is written in the facts appears in the answers, so the facts say
what the grade MEANS and the answer can describe the event. Source: Lavanchy et al.,
arXiv:2504.16749, which states the annotation followed the SEVERE index manual.

TWO TYPES, NOT FIVE. Bleeding appears in 138 videos and mechanical injury in 67;
thermal, ischemic and anastomotic injuries appear in 10, 6 and 3. A five-way question
would be two-way wearing a five-way label, so the rare three are excluded and the
exclusion is stated rather than silent.

AMBIGUOUS RECORDS ARE REFUSED, NOT RESOLVED. 33% of events span more than one step
and some change grade mid-event. Both are real properties of the data and neither has
a defensible single answer, so those records are dropped with the reason recorded
(rule 1.3: partial coverage is worse than none, because it looks answerable).

    python3 scripts/multibypass_questions.py --questions-only
    python3 scripts/multibypass_questions.py --questions-only --limit 12
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from multibypass_labels import (COMMON_TYPES, ROOT, build_events, load_iae,
                                load_names, prettify)
from generate_event_qa import generate_ollama
from run_annotation_qa_jigsaws import (extract_system_prompt, load_text_model,
                                       parse_json_payload, run_generation)

# Its own, deliberately. rarp_questions.py imports USER_PROMPT from
# generate_event_qa, which opens "A question about one moment of a bench-top surgical
# training recording" and calls the operator a trainee. That is wrong for an in-vivo
# batch and contradicts the system prompt sitting above it in the same request. These
# are real gastric bypass operations, so this file carries its own.
USER_PROMPT = (
    "A question about one phase of a recorded laparoscopic gastric bypass "
    "operation. No frames are attached.\n\n"
    "What the annotation records for that phase. The question asks whether "
    "anything went wrong and deliberately withholds the answer, so this is yours "
    "to report:\n"
    "{facts}\n\n"
    "The question (copy it verbatim into the question field):\n{question}\n\n"
    "Answer it in the third person. The surgeon is being described, not addressed, "
    "so \"you\" and \"your\" must not appear. Where something was recorded, report "
    "the severity in words using the annotation's own meaning, never a number or a "
    "grade, and say nothing about whether it was controlled or repaired -- nothing "
    "records that. Where nothing was recorded, say so plainly and stop.\n\n"
    "{guidance}\n"
)

# --- transition unit ----------------------------------------------------------------
# The coaching question this dataset can ground (meeting, 9/30): what the surgeon does
# next, and when. The step labels record the next step and the second it begins, and
# nothing about why or how well -- so the question names the step the clip opens on,
# and the answer is the next step's name and start time. Measured over 4,100 step
# changes, always naming the most common next step is right 61% of the time without
# watching; the start time is what cannot be guessed, and is why it is asked for.
TRANSITION_TEMPLATES = [
    "You are watching this clip of a gastric bypass with a surgical trainee. At one "
    "point the surgeon performs {step}. Which step does the surgeon move on to after "
    "that, and at what point in the clip does it begin?",
    "As the supervising surgeon reviewing this clip of a gastric bypass with a "
    "trainee: once the surgeon has performed {step}, which step comes next, and when "
    "in the clip does it start?",
    "Walking a trainee through this clip of a gastric bypass: what does the surgeon "
    "do after {step}, and when in the clip does that next step begin?",
    "Debriefing a trainee on this clip of a gastric bypass: which step follows "
    "{step}, and at what time in the clip does it start?",
]

# Full-sentence openings. The first set ("Open with the name of the next step",
# "Open with the time") produced fragments in 6 of 12 pilot answers (job 35615):
# "mesenteric opening begins at 9:01.", "0:36 in the clip, the surgeon moves on
# to ...". Each now shows the whole sentence shape, and names the step the
# question asked about, so the answer reads as a supervisor talking.
TRANSITION_OPENINGS = (
    "Start with \"After {x}, ...\" and make it one complete sentence.",
    "Start with \"At <time>, ...\" -- the words, not a bare number -- and say the "
    "surgeon finishes {x} and moves on to the next step.",
    "Make the surgeon the subject: \"The surgeon finishes {x} and moves on to ...\".",
)

TRANSITION_USER_PROMPT = (
    "A question about one clip, between 5 and 20 minutes long, cut from a recorded "
    "laparoscopic gastric bypass operation. No frames are attached. All times are "
    "in the clip's own time: the clip starts at 0:00.\n\n"
    "What the annotation records for that clip:\n{facts}\n\n"
    "The question (copy it verbatim into the question field):\n{question}\n\n"
    "{guidance}\n"
)

# --- forecast unit ------------------------------------------------------------------
# Yulu, 10/7: do not show the model the next step. The clip stops a few seconds before
# it begins, so the answer cannot be recognised on screen and has to be predicted from
# the operation so far. The question names no step -- naming the one the clip ends on
# would make it a textbook quiz, 61% answerable without watching -- and asks no time,
# because the next step is not in the clip.
# Yulu, 10/9: drop "which stops at the end of a step" and the trainee framing --
# "Based on the surgical progress shown, what step would you expect to follow?" is
# enough. One template: the question carries no per-clip information by design, so
# variants only varied the preamble.
FORECAST_TEMPLATES = [
    "Based on the surgical progress shown, what step would you expect to follow?",
]

# Yulu, 10/12: drop "After finishing jejunojejunal defect closing," -- the question
# asks only what comes next, so the answer names only that. None of these openings
# mentions the step the clip ends on.
FORECAST_OPENINGS = (
    "Start with \"Next, the surgeon ...\" and make it one complete sentence.",
    "Start with \"The surgeon moves on to ...\".",
    "Start with \"The next step is ...\".",
)

FORECAST_USER_PROMPT = (
    "A question about one clip, between 5 and 20 minutes long, cut from a recorded "
    "laparoscopic gastric bypass operation. No frames are attached. The clip stops "
    "a few seconds before the next step begins, so the next step is not in it.\n\n"
    "What the annotation records for that clip:\n{facts}\n\n"
    "The question (copy it verbatim into the question field):\n{question}\n\n"
    "{guidance}\n"
)

# Seconds cut before the next step begins. A step boundary placed a second or two
# late in the annotation would otherwise leak the first frames of the answer.
FORECAST_GAP_S = 5

# --- locate unit ----------------------------------------------------------------------
# VTS-shaped (Yulu, 10/12): one question about a WHOLE recording, answered by one
# stretch of it. Five kinds, each with exactly one answer in its video. Times are
# hours:minutes:seconds, since recordings run 37-178 minutes.
LOCATE_TEMPLATES = {
    "step": [
        "Show the trainee where in this operation the surgeon performs {target}.",
        "Where in this recording does the surgeon carry out {target}? Give the "
        "time span.",
        "A trainee wants to review {target}. When in this operation does the "
        "surgeon perform it?",
    ],
    "phase": [
        "When in this operation does the {target} phase take place?",
        "Show the trainee where the {target} phase of this operation begins and "
        "ends.",
    ],
    "event": [
        "Where in this operation is there {target}? Show the trainee when it "
        "happens.",
        "When in this operation does {target} occur?",
    ],
    "first_bleed": [
        "When does the first bleeding happen in this operation?",
        "Show the trainee the first bleed in this operation, and when it happens.",
    ],
    "worst_bleed": [
        "Show the trainee the most serious bleed in this operation.",
        "Where in this operation is the most serious bleeding, and how serious is "
        "it?",
    ],
}

LOCATE_USER_PROMPT = (
    "A question about one whole recorded laparoscopic gastric bypass operation. No "
    "frames are attached. All times are in the recording's own time, as "
    "hours:minutes:seconds.\n\n"
    "What the annotation records:\n{facts}\n\n"
    "The question (copy it verbatim into the question field):\n{question}\n\n"
    "{guidance}\n"
)


def hms(seconds: int) -> str:
    """1:03:36 -- a full recording runs up to three hours."""
    h, r = divmod(int(seconds), 3600)
    m, sec = divmod(r, 60)
    return f"{h}:{m:02d}:{sec:02d}"


# The step and phase units ask about "one phase" of the operation, and that opening
# line is wrong for a clip that spans several steps. Same instructions otherwise.
SEGMENT_USER_PROMPT = (
    "A question about one clip, between 5 and 20 minutes long, cut from a recorded "
    "laparoscopic gastric bypass operation. No frames are attached. All times are "
    "in the clip's own time: the clip starts at 0:00.\n\n"
    "What the annotation records for that clip. The question asks whether "
    "anything went wrong and deliberately withholds the answer, so this is yours "
    "to report:\n"
    "{facts}\n\n"
    "The question (copy it verbatim into the question field):\n{question}\n\n"
    "Answer it in the third person. The surgeon is being described, not addressed, "
    "so \"you\" and \"your\" must not appear. Where something was recorded, report "
    "the severity in words using the annotation's own meaning, never a number or a "
    "grade, and say nothing about whether it was controlled or repaired -- nothing "
    "records that. Where nothing was recorded, say so plainly and stop.\n\n"
    "{guidance}\n"
)

# How the answer opens, assigned per record rather than offered as a list
# (rule 4.1): the model answers one record at a time and cannot see that every other
# answer reached for the same phrasing, so a choice it cannot observe the
# consequences of is not a choice it can vary.
# NOTE the absence of "Open with \"The surgeon\"", which the JIGSAWS bank has and
# which was copied here at first. On JIGSAWS the trainee is the correct subject --
# "the trainee dropped the needle". Here the finding is blood loss, whose subject is
# the PATIENT, and making the surgeon the subject produces "The surgeon lost an
# intermediate amount of blood". 2 of the first 10 answers in job 31671 did exactly
# that. Since the prompt also forbids writing about the patient, the only correct
# subject is the event itself, so every opening below puts it there.
OPENINGS = (
    "Open with what kind of event it was.",
    "Open by naming the step, then say what happened and how serious it was.",
    # Was 'The bleeding', 'The injury'. Four answers in the full run (10/4) took the
    # example literally and wrote "The injury occurred, described as superficial
    # penetration of vital tissue" -- wording that fits a thermal injury as well as
    # a mechanical one, so the answer no longer said which it was.
    "Open with the event itself as the subject, named in full -- \"The bleeding "
    "event\", \"The mechanical injury\", \"The thermal injury\".",
    "Do not name the surgeon anywhere in the answer; make the event or the step the "
    "subject of every clause.",
)

# The SEVERE index, in the annotators' own words. Source: arXiv:2504.16749.
# Written out rather than summarised: this is the only place the grades acquire
# meaning, and a paraphrase here becomes the wording of every answer.
SEVERITY = {
    "Bleeding": {
        "1": "a very low amount of blood was lost",
        "2": "a low amount of blood was lost",
        "3": "an intermediate amount of blood was lost",
        "4": "a high amount of blood was lost",
        "5": "a very high amount of blood was lost",
    },
    "Mechanical injury": {
        "1": "superficial penetration of less vital tissue, at the level of a needle poke",
        "2": "a full-thickness injury",
        "3": "superficial penetration of vital tissue",
        "4": "deep penetration of vital tissue",
        "5": "a through-and-through injury to vital tissue",
    },
    # Thermal and ischemic wording, verbatim from Table 1 of the dataset authors'
    # own paper (Analyzing the impact of surgical technique on iAEs in LRYGB,
    # PMC11870895), which prints the SEVERE index (Jung et al., Ann Surg 2020).
    # Thermal file levels ARE SEVERE grades: the label columns run 1-5, and the
    # levels used (1, 3, 4) sit at the centres the paper's Table 2 puts them.
    "Thermal injury": {
        "1": "superficial penetration of less vital tissue",
        "2": "deep penetration of less vital tissue, or of an organ or tissue "
             "subjected to planned resection",
        "3": "superficial penetration of vital tissue",
        "4": "deep penetration of vital tissue, to the level of the muscularis or "
             "parenchyma",
        "5": "a through-and-through injury to a hollow organ, or a deeper "
             "parenchymal injury to a solid organ",
    },
    # Ischemic file levels are NOT SEVERE grades. SEVERE defines only grade 3
    # (indeterminate) and grade 5 (permanent); the label columns are levels 0-2 with
    # 0 never used. The mapping is from the paper's Table 2, which counts grade 3 as
    # Strasbourg 1 / Bern 4 and grade 5 as Bern 1 -- exactly the files' level 1 and
    # level 2 counts, per centre, once identical-span pairs are counted once.
    "Ischemic injury": {
        "1": "a sign of ischemia with indeterminate nature",
        "2": "a sign of permanent tissue ischemia",
    },
}

# File level -> published SEVERE grade, where they differ. Kept in the grounding so
# a downstream user of the records sees the scale's own number, not the file's.
SEVERE_GRADE = {"Ischemic injury": {"1": "3", "2": "5"}}

# The types the clip unit describes. Insufficient anastomosis closure is left out:
# SEVERE gives it one grade, "all insufficient closure of anastomosis", so there is
# no severity to report, and the answer template's severity clause would be empty.
SEGMENT_TYPES = ("Bleeding", "Mechanical injury", "Thermal injury", "Ischemic injury")

# Eponyms. Mechanical prettifying lowercases these, and "the surgeon was his angle
# dissection" does not just read badly -- it turns the angle of His, a named landmark
# at the gastro-oesophageal junction, into a possessive pronoun. Treitz and Petersen
# are the same kind of name. A reviewing surgeon would read the lowercase version as
# evidence nobody looked at the output.
EPONYMS = {"his": "His", "treitz": "Treitz", "petersen": "Petersen"}

# The dataset's placeholder for "no step is in progress". Not a step, so an event
# attributed to it has no answerable "what was the surgeon doing".
NULL_STEP = "null step"

# Phase and step labels are all NOUN PHRASES -- "gastric pouch creation", "crura
# dissection", "adhesiolysis". An earlier template read "the surgeon was {step}",
# which is ungrammatical for every one of the 46 and shipped questions saying "the
# surgeon was adhesiolysis". Rule 2.5 exists for exactly this, and check_templates()
# below now validates every template against every label.
#
# So {phase} always appears as the object of a preposition or after an article, never
# as a predicate complement. Differing in sentence type rather than by synonym
# (rule 2.4). None names the event type, the step or the grade, and none offers the
# severity scale as a menu -- listing the options would turn judgement into multiple
# choice and let the answer be picked rather than made.
# None of these presupposes that anything went wrong (rule 2.3). An earlier bank
# opened "Something went wrong during the {phase} phase", which is false for three
# quarters of the records and hands the model the answer on the rest.
# The step-occurrence unit addresses a stretch of the operation by the steps either
# side of it -- "the crura dissection between adhesiolysis and His angle dissection".
#
# That address is not a clock, an ordinal or a count (rule 2.2). It is how a person
# refers to a moment without timing it, and it is drawn from the annotation's own step
# sequence. It exists because the phase unit's vocabulary is 12 names, so 4 templates
# x 12 phases = 48 question strings was a hard ceiling and 38 records shared one
# question AND one answer. There are 806 observed (prev, step, next) addresses, so the
# ceiling becomes 3,224.
#
# A stretch is used only if its address occurs EXACTLY ONCE in that video, checked
# against every run including the short ones we do not ask about. Otherwise the
# question has more than one referent.
# Each asks for three things: what, WHEN, and how serious. The "when" was added at a
# reviewer's request, on the reasoning that "otherwise the model may guess the
# answer" -- severity has five possible values and is guessable; a time is not. It
# also makes each finding separable when one stretch holds several.
STEP_TEMPLATES = [
    "Go through the {step} that comes between {prev} and {next} in this gastric "
    "bypass. Did anything go wrong during it? If so, say what, over what interval "
    "of the recording, and how serious.",
    "In this gastric bypass the surgeon performed {step} between {prev} and "
    "{next}. Was any intraoperative adverse event recorded during it? Report what, "
    "the interval it covers, and how serious.",
    "Review the stretch of {step} between {prev} and {next} in this gastric bypass "
    "for intraoperative adverse events. Name any that occurred, the interval each "
    "covers, and its severity.",
    "During the {step} between {prev} and {next} in this gastric bypass, report "
    "anything that went wrong: what it was, the interval it spans, and to what "
    "extent.",
]

MIN_RUN_SECONDS = 30

# --- segment unit -----------------------------------------------------------------
# Gedas, 9/17: "format/process the videos such that we could still include a
# reasonably long ~5-20min video segment that contains only a single clue." Measured
# before building: 617 of the 658 describable events can be isolated in a clip of at
# least 5 minutes with no other event of ANY kind inside it; only 41 are lost to a
# neighbour within reach.
SEG_MIN_S = 300
SEG_MAX_S = 1200
# The event is kept this far from either edge of the clip when there is room. A clue
# in the first second of a clip is technically inside it and useless as a search task.
SEG_EDGE_S = 15

# Coaching-framed, per Yulu: paraphrase the QUESTION toward coaching rather than
# asking the answer for advice. Nothing in these labels records what should have been
# done differently, so an answer that coached would be inventing; a question that
# frames the clip as something reviewed with a trainee costs nothing in grounding.
#
# The question names the steps the CLIP covers, never the step the event is in.
# Naming the event's step would tell a video model where to look, which is the one
# thing a single-clue search task must not give away. The clip-level span is what
# keeps the question strings distinct across 600+ records; four bare templates would
# put us back at a ceiling of four questions.
SEG_TEMPLATES = [
    "You are going over this clip of a gastric bypass, {span}, "
    "with a surgical trainee. Is there a moment worth stopping on because an "
    "intraoperative adverse event occurred? If so, say when in the clip it happened "
    "and how serious it was.",
    "As the supervising surgeon reviewing this clip of a gastric bypass, {span}, "
    "with a trainee, point out any intraoperative adverse event: what it was, when "
    "in the clip it occurred, and how serious it was.",
    "In this clip of a gastric bypass, {span}, did anything go "
    "wrong that a trainee should learn from? Name the event, the time in the clip "
    "it spans, and how serious it was.",
    "Debriefing a trainee on this clip of a gastric bypass, {span}: was any "
    "intraoperative adverse event recorded? If so, give when in the clip it "
    "happened and how serious it was.",
]

TEMPLATES = [
    "Go through the {phase} phase of this gastric bypass. Did anything go wrong? "
    "If so, say what, during which step, and how serious.",
    "During the {phase} phase of this gastric bypass, was any intraoperative "
    "adverse event recorded? Report what, where in the phase, and how serious.",
    "Review the {phase} phase of this gastric bypass for intraoperative adverse "
    "events. Name any that occurred, the step each fell in, and its severity.",
    "In the {phase} phase of this gastric bypass, report anything that went "
    "wrong: what it was, which step, and to what extent.",
]

# What may immediately precede a label. The invariant is structural, so it is
# asserted rather than eyeballed.
LEGAL_BEFORE = (" during ", " in the ", " the ", " after ", " before ",
                # The step-occurrence templates address a stretch by its neighbours,
                # so a label can also follow "between", "and", "of" or "performed".
                # All four still put the label in a noun-phrase position; what the
                # check exists to forbid is a label used as a predicate complement,
                # as in "the surgeon was adhesiolysis".
                " between ", " and ", " of ", " performed ")

KIND_WORD = {"Bleeding": "bleeding event", "Mechanical injury": "mechanical injury",
             "Thermal injury": "thermal injury", "Ischemic injury": "ischemic injury"}


def a_kind(ty: str) -> str:
    """'a bleeding event', 'an ischemic injury'."""
    w = KIND_WORD[ty]
    return ("an " if w[0] in "aeiou" else "a ") + w

# How each type's severity wording attaches to the sentence. The SEVERE index phrases
# are not the same grammatical shape: bleeding grades are CLAUSES ("a low amount of
# blood was lost") and injury grades are NOUN PHRASES ("a full-thickness injury"). A
# single connector produced "A mechanical injury, where a full-thickness injury."
# Rule 2.5 says validate against every label, not one convenient example -- and it
# applies to the answer wording, not only to the question templates.
SEVERITY_JOIN = {"Bleeding": "where", "Mechanical injury": "described as",
                 "Thermal injury": "described as", "Ischemic injury": "described as"}

# Below this, a "phase" is a boundary artefact between two real ones rather than
# something the surgeon performed, and asking what went wrong during it is asking
# about nothing.
MIN_PHASE_SECONDS = 30


def clock(seconds: int | None) -> str:
    """Seconds from the start of the recording as m:ss.

    The frames are sampled at 1 fps, so Original_frame_id IS the second, and the
    conversion is exact rather than estimated. Added because a reviewer asked for
    temporal grounding on the explicit reasoning that "otherwise the model may guess
    the answer" -- a severity has five possible values and can be guessed; a time
    cannot. It also makes each finding in a multi-event stretch individually
    checkable, where before four bleeds in one stretch differed only by severity.
    """
    if seconds is None:
        return "an unrecorded time"
    return f"{seconds // 60}:{seconds % 60:02d}"


def interval(start: int | None, end: int | None) -> str:
    """The span an event occupies, as m:ss-m:ss.

    An INTERVAL rather than a start time, because the stated downstream goal is
    training models that explicitly output the interval where the relevant footage
    sits. A start alone cannot be scored against a predicted span; two endpoints can.
    Both come straight from the frame indices at 1 fps, so neither is estimated.
    """
    if start is None or end is None:
        return "an unrecorded interval"
    return f"{clock(start)}-{clock(end)}"


def step_phrase(raw: str) -> str:
    """Step label -> a noun phrase fit to follow a preposition, eponyms restored."""
    words = prettify(raw).split()
    return " ".join(EPONYMS.get(w.lower(), w) for w in words)


def check_templates(step_names: dict[int, str]) -> list[str]:
    """Every template against every label (rule 2.5). Returns problems, empty if fine."""
    bad: list[str] = []
    for i, tpl in enumerate(TEMPLATES):
        head = tpl.split("{phase}")[0]
        if not any(head.endswith(p) or head.lower().startswith(p.strip() + " ")
                   for p in LEGAL_BEFORE):
            bad.append(f"template {i}: {{step}} is not preceded by a preposition or "
                       f"article, so a noun-phrase label will not parse: ...{head[-24:]!r}")
    for sid, raw in step_names.items():
        ph = step_phrase(raw)
        if ph == NULL_STEP:
            continue
        for w in ph.split():
            if w.lower() in EPONYMS and w != EPONYMS[w.lower()]:
                bad.append(f"step {sid}: eponym not capitalised in {ph!r}")
    return bad


# Replies that parse as the right shape but carry no content. Job 31763 returned
# {"question": "...", "answer": "...", "rationale": "..."} on 2 of its first 8
# records -- the schema skeleton, echoed back -- and the runner marked both VALID,
# because it only checked that the JSON parsed into a dict with the expected keys.
# Nothing looked at what was in them. A batch can therefore be 25% empty and report
# zero rejections.
PLACEHOLDER = re.compile(r"^[\s.<>\[\]{}|_-]*$|^\.{2,}$|^<[^>]*>$")
MIN_ANSWER_CHARS = 25


def looks_real(qa: dict, expected_question: str) -> str | None:
    """Why this reply is not a usable record, or None if it is.

    Shape is not content. The three things checked here are the three ways a reply
    has actually failed: an echoed skeleton, an answer too short to contain a
    finding, and a question the model rewrote instead of copying -- which silently
    decouples the record from the question we designed.
    """
    q = str(qa.get("question") or "").strip()
    a = str(qa.get("answer") or "").strip()
    if PLACEHOLDER.match(a) or len(a) < MIN_ANSWER_CHARS:
        return f"answer is empty or a placeholder ({a[:30]!r})"
    if PLACEHOLDER.match(q):
        return f"question is empty or a placeholder ({q[:30]!r})"
    norm = lambda s: " ".join(s.lower().split())
    if norm(q) != norm(expected_question):
        return "question does not match the one it was asked to copy"
    return None


def pick(seed: str, n: int, salt: str) -> int:
    """Assign per record by hash rather than offering a list (rule 4.1).

    Distinct salts per choice, because with one mixing function the template and any
    other hashed pick move in lockstep and whole combinations never appear (rule 4.3).
    """
    h = hashlib.sha256((salt + "|" + seed).encode()).hexdigest()
    return int(h[:8], 16) % n


def usable(ev: dict, types: tuple[str, ...] = COMMON_TYPES) -> str | None:
    """Why this event cannot be described at all, or None if it can.

    This refuses far less than it used to, and the reason is that the earlier version
    was enforcing a TEMPLATE limitation as if it were a grounding rule. Measured over
    797 events, it refused 211 for spanning two steps, 92 for carrying two event
    types, and 4 for changing grade mid-event. Every one of those is fully described
    by the annotation: Step_gt names both steps in time order, a two-type episode
    carries a graded flag for each type, and build_events already resolves a shifting
    grade to its maximum and records that it shifted. Only the fact-writer could not
    say so, because it was hardcoded to "During {one step}: a {one kind}".

    That refusal compounded. classify_phase drops a whole phase when any event in it
    is unusable, so 221 phases died and took 170 gradeable siblings with them -- 303
    of 797 events reached a record where 473 were strictly usable.

    What is still refused is only what the annotation genuinely cannot say.
    """
    ts = [t for t in ev["types"] if t in types]
    if not ts:
        # Thermal, ischemic and anastomotic injuries appear in 10, 6 and 3 videos.
        # Excluding them is a deliberate policy about class balance, not a claim the
        # annotation is silent -- but a phase holding one still cannot be called clean.
        return ("only a rare event type recorded" if ev["types"]
                else "no event type recorded")
    if any(t not in ev.get("severity", {}) for t in ts):
        return "no severity grade recorded"
    if ev.get("step") is None:
        return "no step recorded"
    if ev.get("shares_frames"):
        # Two events on the same seconds. The type and grade flags are per-frame, so
        # neither event can be attributed its own. Refusing is the only honest move:
        # describing it produced two identical "bleeding event" lines for what the
        # annotation almost certainly records as one bleeding and one ischemic injury.
        return "overlaps another event, so the flags cannot be attributed"
    for t in ts:
        if ev["severity"][t] not in SEVERITY.get(t, {}):
            return f"grade {ev['severity'][t]} not in the published scale"
    return None


def describe(ev: dict, step_names: dict) -> str:
    """One fact line for one event, in whatever shape the annotation requires."""
    ts = [t for t in ev["types"] if t in COMMON_TYPES]
    steps = [step_phrase(step_names.get(s, f"step {s}"))
             for s, _n in ev["steps"].most_common()]
    steps = [s for s in steps if s != NULL_STEP] or ["an unnamed step"]
    where = (steps[0] if len(steps) == 1
             else " and then ".join([", ".join(steps[:-1]), steps[-1]])
             if len(steps) > 2 else " and then ".join(steps))
    bits = []
    for t in ts:
        grade = ev["severity"][t]
        means = SEVERITY[t][grade]
        join = SEVERITY_JOIN[t]
        if ev.get("severity_varied", {}).get(t):
            bits.append(f"a {KIND_WORD[t]}, which at its worst was {join} {means}"
                        if join == "described as"
                        else f"a {KIND_WORD[t]}, which at its worst reached the "
                             f"point where {means}")
        else:
            bits.append(f"a {KIND_WORD[t]}, {join} {means}")
    what = bits[0] if len(bits) == 1 else " At the same time, ".join(bits)
    crossed = (" The episode ran across more than one step."
               if len(steps) > 1 else "")
    return (f"- During {where}: {what}. It ran for about {ev['duration_s']} "
            f"seconds.{crossed}")


def classify_phase(evs: list[dict]) -> tuple[str, list[dict]]:
    """What kind of record a phase's events make: positive, negative, or dropped.

    The third case is the one that matters. A phase holding an event we cannot
    describe -- two event types at once, no grade, spanning several steps -- is not a
    clean phase. Something went wrong there and we lack the words for it. Calling it
    a negative would put "nothing went wrong" against a real complication, which is
    the single worst error this dataset could contain, and no checker downstream
    could ever detect it.
    """
    good, bad = [], 0
    for ev in evs:
        if usable(ev):
            bad += 1
        else:
            good.append(ev)
    if bad:
        return ("dropped", good)
    return ("positive", good) if good else ("negative", [])


def _runs(rows: list[dict]) -> list[tuple[int, list[dict]]]:
    """Contiguous runs of one Step_gt label, in order."""
    out, cur, buf = [], None, []
    for r in rows:
        lab = r.get("Step_gt")
        if lab != cur:
            if cur is not None:
                out.append((cur, buf))
            cur, buf = lab, []
        buf.append(r)
    if cur is not None:
        out.append((cur, buf))
    return [(l, b) for l, b in out if l is not None]


def build_steps(root: str = ROOT) -> tuple[list[dict], dict[str, int]]:
    """One record per uniquely-addressable stretch of a single step."""
    vids = load_iae(root)
    _phase_names, step_names = load_names(root)
    out: list[dict] = []
    refused: dict[str, int] = {}

    def refuse(why: str) -> None:
        refused[why] = refused.get(why, 0) + 1

    for vid, (centre, rows) in sorted(vids.items()):
        events = build_events(rows)
        runs = _runs(rows)
        # Address uniqueness is checked against EVERY run, including the short ones
        # that never become questions. A stretch whose address is shared with a run
        # we skipped is still ambiguous to a reader watching the video.
        addr_count: collections.Counter = collections.Counter()
        for i, (lab, _b) in enumerate(runs):
            prev = runs[i - 1][0] if i > 0 else None
            nxt = runs[i + 1][0] if i < len(runs) - 1 else None
            addr_count[(prev, lab, nxt)] += 1

        for i, (lab, buf) in enumerate(runs):
            if len(buf) < MIN_RUN_SECONDS:
                refuse(f"stretch shorter than {MIN_RUN_SECONDS}s")
                continue
            prev = runs[i - 1][0] if i > 0 else None
            nxt = runs[i + 1][0] if i < len(runs) - 1 else None
            if prev is None or nxt is None:
                refuse("stretch has no named step on both sides")
                continue
            if addr_count[(prev, lab, nxt)] != 1:
                refuse("address occurs more than once in the video")
                continue
            if prev == nxt:
                # "the gastrojejunal stapling between jejunum opening and jejunum
                # opening" is unique and unreadable. A reader cannot tell which side
                # is which, so the address fails at its one job.
                refuse("the two neighbouring steps are the same label")
                continue
            names = [step_phrase(step_names.get(x, f"step {x}"))
                     for x in (lab, prev, nxt)]
            if NULL_STEP in names:
                refuse("stretch or a neighbour is the dataset's null step")
                continue
            step, prev_n, next_n = names

            secs = {r.get("Original_frame_id") for r in buf}
            here = [ev for ev in events.values()
                    if secs & set(range(ev["start_s"] or 0, (ev["end_s"] or 0) + 1))]
            # Same rule as the phase unit: a stretch holding an episode we cannot
            # describe is dropped, never called clean. Labelling a real complication
            # "nothing went wrong" is the one error no downstream check could find.
            if any(usable(ev) for ev in here):
                refuse("stretch holds an episode we cannot describe")
                continue

            seed = f"{vid}|{lab}|{prev}|{nxt}"
            q = STEP_TEMPLATES[pick(seed, len(STEP_TEMPLATES), "template")].format(
                step=step, prev=prev_n, next=next_n)

            if here:
                lines, summary = [], []
                for ev in sorted(here, key=lambda e: e["start_s"] or 0):
                    inside = len(secs & set(range(ev["start_s"] or 0,
                                                  (ev["end_s"] or 0) + 1)))
                    partial = inside < ev["duration_s"]
                    # Which side it spills over, said precisely. An event running
                    # 37:50-39:07 against a stretch ending 38:05 has 16s inside and
                    # 62s after -- so the reported interval mostly lies outside the
                    # question's scope. The interval stays TRUE to the event rather
                    # than being clipped, because clipping would assert the bleeding
                    # stopped when the step did. The answer has to say so instead,
                    # or a grounding reward is scored against a span the question
                    # never covered.
                    lo, hi = min(secs), max(secs)
                    before = (ev["start_s"] or 0) < lo
                    after = (ev["end_s"] or 0) > hi
                    if before and after:
                        spill = (" This episode starts before this stretch and "
                                 "continues past it; the interval above is the whole "
                                 "episode.")
                    elif before:
                        spill = (" This episode starts before this stretch begins; "
                                 "the interval above is the whole episode.")
                    elif after:
                        spill = (" This episode continues past the end of this "
                                 "stretch; the interval above is the whole episode.")
                    else:
                        spill = ""
                    for ty in [x for x in ev["types"] if x in COMMON_TYPES]:
                        grade = ev["severity"][ty]
                        means = SEVERITY[ty][grade]
                        join = SEVERITY_JOIN[ty]
                        worst = (" at its worst"
                                 if ev.get("severity_varied", {}).get(ty) else "")
                        tail = spill
                        lines.append(
                            f"- A {KIND_WORD[ty]}, {join}{worst} {means}. It runs "
                            f"from {interval(ev['start_s'], ev['end_s'])} in the "
                            f"recording, about {ev['duration_s']} seconds, of which "
                            f"{inside} fall inside this stretch.{tail}")
                        summary.append({
                            "step": step, "step_id": lab,
                            "interval": interval(ev["start_s"], ev["end_s"]),
                            "started_at": clock(ev["start_s"]),
                            "event_type": ty, "severity": grade,
                            "severity_means": means,
                            "severity_varied": bool(
                                ev.get("severity_varied", {}).get(ty)),
                            "seconds_inside": inside, "partial": partial,
                            "extends_before": before, "extends_after": after,
                            "duration_s": ev["duration_s"],
                            "start_s": ev["start_s"], "end_s": ev["end_s"]})
                facts = "\n".join(lines)
                guidance = (
                    f"Report every one of the {len(summary)} finding"
                    f"{'s' if len(summary) != 1 else ''} above and nothing else. "
                    "For each, give what kind of event it was, THE INTERVAL it "
                    "occupies in the recording as start-end, and how serious it was "
                    "in the terms the annotation uses. Where the facts say an "
                    "episode starts before this stretch or continues past it, give "
                    "the whole interval and SAY that it extends beyond the stretch "
                    "-- otherwise the interval looks like it belongs entirely to "
                    "the step being asked about, and it does not. Use the severity "
                    "wording "
                    "precisely -- if it says less vital tissue, say less vital "
                    "tissue, because dropping that word loses the distinction "
                    "between one grade and another. Do not give a number or a "
                    "grade. Do not add an intensity word the annotation does not "
                    "use, such as severe or minimal. Do not say why it happened, "
                    "whether it was controlled, or what should have been done. "
                    + OPENINGS[pick(seed, len(OPENINGS), "opening")])
            else:
                summary = []
                facts = ("- No intraoperative adverse event is recorded anywhere "
                         "in this stretch.")
                guidance = (
                    "Nothing was recorded here. Say so in one sentence and stop. Do "
                    "not manufacture a fault. Do not manufacture a merit either: no "
                    "recorded event means nobody wrote down a problem, not that the "
                    "step was performed well or the stretch was uneventful in any "
                    "way you could see.")

            out.append({
                "video": vid, "centre": centre,
                "event_id": f"{vid}_step{lab}_{prev}_{nxt}",
                "kind": "step_review",
                "question": q, "facts": facts, "guidance": guidance,
                "grounding": {
                    "phase_name": step, "phase_id": lab,
                    "step_name": step, "prev_step": prev_n, "next_step": next_n,
                    "phase_seconds": len(buf),
                    "phase_start_s": min(x for x in secs if x is not None),
                    "phase_end_s": max(x for x in secs if x is not None),
                    "events": summary, "has_event": bool(summary),
                    "n_events": len(here), "n_findings": len(summary),
                    "source": "MultiBypass140 IAE labels",
                },
            })
    return out, refused


def _span_phrase(labels: list, step_names: dict) -> str | None:
    """How the question names what a clip covers, from its step labels in time order."""
    names: list[str] = []
    for lab in labels:
        n = step_phrase(step_names.get(lab, f"step {lab}"))
        if n != NULL_STEP and n not in names:
            names.append(n)
    if not names:
        return None
    if len(names) == 1:
        return f"covering {names[0]}"
    if len(names) == 2:
        return f"covering {names[0]} and {names[1]}"
    return f"covering {names[0]} through {names[-1]}"


def build_segments(root: str = ROOT) -> tuple[list[dict], dict[str, int]]:
    """Clips of 5-20 minutes laid end to end, each holding one clue or none.

    Rules, in the order they were set:

    - ONE CLUE (Gedas, 9/17). A clip holds one recorded moment or nothing. Isolation
      is checked against EVERY event in the video, including the rare types and the
      ones we cannot describe: a clip that also held an undescribed thermal injury
      would have a second, unreported clue, and no checker could see it.
    - NO SHARED FOOTAGE (Yulu, 9/23). No two questions may cover the same seconds.
      The first version padded each event independently, and 965 of its 1,202 clips
      overlapped another -- 145 pairs with the same error type -- so one stretch of
      video could sit in a training question and an eval question at once. Now the
      free footage between two neighbouring events is split down the middle, each
      clip takes up to 20 minutes of its own share, and clean clips are cut only
      from footage no event clip claimed.
    - DIFFERENT ERRORS MAY SHARE A MOMENT (Yulu, 9/23). A bleed and a mechanical
      injury annotated on identical seconds are one moment with two findings, and
      become one clip. Two events of the SAME type overlapping is an annotation
      problem, not a moment, and is refused and counted for him.

    Times are rebased to the clip: a model watching a 12-minute clip cannot be asked
    to report 46:58 in a recording it never sees. Taking each clip's whole share
    places the event wherever the neighbouring gaps put it, which measured flat by
    fifths ([106, 136, 140, 130, 108] over 620 clips) -- no position prior to learn.
    """
    vids = load_iae(root)
    _phase_names, step_names = load_names(root)
    out: list[dict] = []
    refused: dict[str, int] = {}

    def refuse(why: str) -> None:
        refused[why] = refused.get(why, 0) + 1

    def between(seed: str, lo: int, hi: int, salt: str) -> int:
        return lo + pick(seed, hi - lo + 1, salt) if hi > lo else lo

    for vid, (centre, rows) in sorted(vids.items()):
        step_at = {r.get("Original_frame_id"): r.get("Step_gt") for r in rows
                   if r.get("Original_frame_id") is not None}
        if not step_at:
            continue
        dur = max(step_at)
        evs = sorted((e for e in build_events(rows).values()
                      if e["start_s"] is not None), key=lambda e: e["start_s"])

        def labels(a: int, b: int) -> list:
            seq = []
            for t in range(a, b + 1):
                lab = step_at.get(t)
                if lab is not None and (not seq or seq[-1] != lab):
                    seq.append(lab)
            return seq

        def record(seed, ws, we, moment, facts, guidance, summary) -> bool:
            span = _span_phrase(labels(ws, we), step_names)
            if span is None:
                refuse("clip covers only the null step")
                return False
            L = we - ws + 1
            # No clip length in the question (Yulu, 9/23): "Just in this clip of xxx."
            q = SEG_TEMPLATES[pick(seed, len(SEG_TEMPLATES), "template")].format(
                span=span)
            out.append({
                "video": vid, "centre": centre,
                "event_id": f"{vid}_clip{ws}_{we}",
                "kind": "segment_review",
                "question": q, "facts": facts, "guidance": guidance,
                "grounding": {
                    "phase_name": span.replace("covering ", "", 1),
                    "phase_id": ws,
                    "clip_start_s": ws, "clip_end_s": we, "clip_seconds": L,
                    "phase_start_s": ws, "phase_end_s": we,
                    "events": summary, "has_event": bool(summary),
                    "n_events": 1 if summary else 0, "n_findings": len(summary),
                    "moment": ("both" if len(summary) > 1 else
                               "single" if summary else None),
                    # Midpoint, not start: a long event can only START early in a
                    # short clip, so start position leans early even when placement
                    # is fair. The midpoint is what a position prior would exploit.
                    "event_position": (round(((moment[0] + moment[1]) / 2 - ws) / L, 3)
                                       if moment else None),
                    "source": "MultiBypass140 IAE labels",
                },
            })
            return True

        # ---- blocks: every stretch of seconds covered by any event, merged
        blocks: list[list] = []
        for e in evs:
            if blocks and e["start_s"] <= blocks[-1][1]:
                blocks[-1][1] = max(blocks[-1][1], e["end_s"])
                blocks[-1][2].append(e)
            else:
                blocks.append([e["start_s"], e["end_s"], [e]])

        def classify(b) -> list[str] | None:
            """The finding types if the block can be a question, else None.

            One moment per clip: a single event, or two DIFFERENT types annotated on
            identical seconds (Yulu, 9/23). Every type flagged on the block must be
            one we can describe -- an event flagged bleeding and anastomotic leak is
            not a bleed with the leak left out.
            """
            m = b[2]
            if len(m) > 2:
                refuse("more than two events overlap")
                return None
            kinds = {t for e in m for t in e["types"]}
            if len(m) == 2:
                if len(kinds) == 1:
                    refuse("two events of the SAME type overlap (annotation issue)")
                    return None
                if len({(e["start_s"], e["end_s"]) for e in m}) != 1:
                    refuse("two different events only partly overlap")
                    return None
            else:
                why = usable(m[0], SEGMENT_TYPES)
                if why:
                    refuse(f"event not describable: "
                           f"{'overlaps another event' if why.startswith('overlaps') else why}")
                    return None
            if kinds - set(SEGMENT_TYPES):
                refuse("carries a type with no severity to report "
                       "(insufficient anastomosis closure)")
                return None
            # The flags are per frame, so both events of a pair carry both types'
            # grades; read each off by type name, where it is unambiguous.
            sev = m[0].get("severity", {})
            found = [t for t in SEGMENT_TYPES if t in kinds]
            if any(t not in sev or sev[t] not in SEVERITY[t] for t in found):
                refuse("a grade outside the published scale")
                return None
            return found

        found = [classify(b) for b in blocks]
        claimed: list[tuple[int, int]] = []

        def need(i: int) -> int:
            return max(SEG_MIN_S, blocks[i][1] - blocks[i][0] + 1 + 2 * SEG_EDGE_S)

        def room_after(i: int) -> int:
            nxt = blocks[i + 1][0] - 1 if i + 1 < len(blocks) else dur
            return nxt - blocks[i][1]

        # ---- one clip per question block, inside its own share of the footage.
        # The share used to end at the midpoint of the gap to the next question.
        # That cost clips: a bleed hemmed in on its left could need 4 of a gap's
        # 6 minutes and got 3. Now each share first covers what this clip needs to
        # reach 5 minutes, leaves the next clip what IT needs, and only then meets
        # in the middle. Where both cannot be met, the earlier one keeps its clip.
        free_from = 0
        for i, b in enumerate(blocks):
            if not found[i]:
                continue
            lo = max(free_from, blocks[i - 1][1] + 1 if i else 0)
            gap_end = b[1] + room_after(i)
            if gap_end - lo + 1 < need(i):
                refuse("no 5 minutes of footage without another event")
                continue
            hi_min = max(lo + need(i) - 1, b[1] + min(SEG_EDGE_S, room_after(i)))
            hi = gap_end
            j = i + 1
            if j < len(blocks) and found[j]:
                nb = blocks[j]
                fits = (nb[0] - b[1] - 1) + (nb[1] - nb[0] + 1) + room_after(j) >= need(j)
                if fits:
                    keep = max(0, need(j) - (nb[1] - nb[0] + 1) - room_after(j))
                    mid = (b[1] + nb[0]) // 2
                    hi = min(max(mid, hi_min), max(hi_min, nb[0] - 1 - keep))
            share, span_s = hi - lo + 1, b[1] - b[0] + 1
            free_from = hi + 1
            ev = b[2][0]
            seed = f"{vid}|{ev['event_id']}"
            L = min(share, SEG_MAX_S)
            a = max(lo, b[1] + SEG_EDGE_S - L + 1)
            z = min(b[0] - SEG_EDGE_S, hi - L + 1)
            if a > z:
                a, z = max(lo, b[1] - L + 1), min(b[0], hi - L + 1)
            ws = between(seed, a, z, "offset")
            we = ws + L - 1
            if not (lo <= ws and we <= hi and ws <= b[0] and b[1] <= we):
                refuse("placement would cut the event or leave its share")
                continue
            rs, re_ = b[0] - ws, b[1] - ws
            where = _span_phrase(labels(b[0], b[1]), step_names)
            where = where.replace("covering ", "during ", 1) if where else "in this clip"
            Where = where[0].upper() + where[1:]
            summary, parts = [], []
            for ty in found[i]:
                grade = ev["severity"][ty]
                means = SEVERITY[ty][grade]
                worst = " at its worst" if ev.get("severity_varied", {}).get(ty) else ""
                parts.append(f"{a_kind(ty)}, {SEVERITY_JOIN[ty]}{worst} {means}")
                summary.append({
                    "step": where.replace("during ", "", 1),
                    "interval": interval(rs, re_), "started_at": clock(rs),
                    "event_type": ty, "severity": grade,
                    "severe_grade": SEVERE_GRADE.get(ty, {}).get(grade, grade),
                    "severity_means": means,
                    "severity_varied": bool(ev.get("severity_varied", {}).get(ty)),
                    "seconds_inside": ev["duration_s"], "partial": False,
                    "extends_before": False, "extends_after": False,
                    "duration_s": ev["duration_s"], "start_s": rs, "end_s": re_,
                    "abs_start_s": b[0], "abs_end_s": b[1]})
            # No "No other adverse event is recorded in the clip" line: both pilots
            # echoed it back as "...during this phase", borrowing the system prompt's
            # word. The guidance already says to report this and nothing else.
            if len(parts) > 1:
                facts = (f"- {Where}: {parts[0]}, and at the same moment {parts[1]}. "
                         f"In this clip both run from {interval(rs, re_)}, about "
                         f"{ev['duration_s']} seconds.")
                lead = ("Report both findings above and nothing else. They are one "
                        "moment in the clip, recorded as two kinds of event: give "
                        "each kind and how serious it was, and THE INTERVAL they "
                        "share as start-end in the clip's own time, once. ")
            else:
                facts = (f"- {Where}: {parts[0]}. In this clip it runs from "
                         f"{interval(rs, re_)}, about {ev['duration_s']} seconds.")
                lead = ("Report the one finding above and nothing else. Give what "
                        "kind of event it was, THE INTERVAL it occupies as start-end "
                        "in the clip's own time, and how serious it was in the terms "
                        "the annotation uses. ")
            guidance = (
                lead + "Use the severity wording precisely -- if it says less vital "
                "tissue, say less vital tissue, because dropping that word loses the "
                "distinction between one grade and another. Keep every part of it, "
                "including anything after a comma: ', at the level of a needle poke' "
                "is part of the recorded grade, not decoration. Do not give a number or "
                "a grade. Do not add an intensity word the annotation does not use, "
                "such as severe or minimal. Do not say why it happened, whether it "
                "was controlled, or what should have been done. Name each kind of "
                "event in full -- mechanical injury, thermal injury -- never just "
                "'the injury': the severity wording alone can fit more than one "
                "kind. The steps named above are steps; do not call them phases. "
                + OPENINGS[pick(seed, len(OPENINGS), "opening")])
            if record(seed, ws, we, (b[0], b[1]), facts, guidance, summary):
                claimed.append((ws, we))

        # ---- clean clips: tiled end to end from footage nothing else uses
        taken = sorted([(b[0], b[1]) for b in blocks] + claimed)
        cursor = 0
        for s, e in taken + [(dur + 1, dur + 1)]:
            free = s - cursor
            if free >= SEG_MIN_S:
                k = max(1, -(-free // SEG_MAX_S))
                piece = free // k
                if piece < SEG_MIN_S:
                    k = free // SEG_MIN_S
                    piece = free // k
                for j in range(k):
                    ws = cursor + j * piece
                    record(f"{vid}|clean|{ws}", ws, ws + piece - 1, None,
                           "- No intraoperative adverse event is recorded anywhere "
                           "in this clip.",
                           "Nothing was recorded here. Say so in one sentence, "
                           "calling it this clip, and stop. Do not manufacture a "
                           "fault. Do not manufacture a merit either: no recorded "
                           "event means nobody wrote down a problem, not that the "
                           "clip shows good technique or went smoothly in any way "
                           "you could see.", [])
            cursor = max(cursor, e + 1)
    return out, refused


# Clip length the transition unit tiles towards. Steps change about every 3 minutes,
# so a clip this long holds several changes; the question names the one it is about.
TRANSITION_TILE_S = 720


def build_transitions(root: str = ROOT) -> tuple[list[dict], dict[str, int]]:
    """One question per clip: what follows a named step, and when it begins.

    The first version made each clip hold exactly one step change. Steps change about
    every 3 minutes, so that left 314 clips, median 5.9 minutes, and 71% of their
    answers guessable from the usual order of a bypass. Now the clips tile each video
    end to end -- about 12 minutes each, never sharing footage -- and the question
    names one step that happens INSIDE the clip and asks what follows it. A clip may
    hold several changes; only one follows the named step, so there is still exactly
    one answer, and a video model must first find that step to give it.

    An anchor change X -> Y is usable only if: both are named steps of at least
    MIN_RUN_SECONDS, Y begins the second X ends, X appears once in the clip (or
    "after X" would have two answers), and the clip shows at least MIN_RUN_SECONDS
    of each side of the change.
    """
    vids = load_iae(root)
    _phase_names, step_names = load_names(root)
    out: list[dict] = []
    refused: dict[str, int] = {}

    def refuse(why: str) -> None:
        refused[why] = refused.get(why, 0) + 1

    def name(lab) -> str:
        return step_phrase(step_names.get(lab, f"step {lab}"))

    clips = []
    for vid, (centre, rows) in sorted(vids.items()):
        secs = sorted((r["Original_frame_id"], r.get("Step_gt")) for r in rows
                      if r.get("Original_frame_id") is not None)
        if not secs:
            continue
        runs: list[list] = []
        for t, lab in secs:
            if runs and runs[-1][0] == lab and t == runs[-1][2] + 1:
                runs[-1][2] = t
            else:
                runs.append([lab, t, t])
        dur = secs[-1][0] + 1
        k = max(1, -(-dur // TRANSITION_TILE_S))
        size = dur // k
        for j in range(k):
            ws, we = j * size, (dur - 1 if j == k - 1 else (j + 1) * size - 1)
            if we - ws + 1 < SEG_MIN_S:
                refuse("tile under 5 minutes")
                continue
            inside = [r for r in runs if r[1] <= we and r[2] >= ws]
            anchors = []
            for i in range(len(runs) - 1):
                a, b = runs[i], runs[i + 1]
                t = b[1]
                if not (ws < t <= we) or a[0] == b[0]:
                    continue
                if NULL_STEP in (name(a[0]), name(b[0])):
                    continue
                if min(a[2] - a[1], b[2] - b[1]) + 1 < MIN_RUN_SECONDS or b[1] != a[2] + 1:
                    continue
                if t - max(ws, a[1]) < MIN_RUN_SECONDS or min(we, b[2]) - t + 1 < MIN_RUN_SECONDS:
                    continue
                if sum(1 for r in inside if r[0] == a[0]) != 1:
                    continue
                anchors.append((a[0], b[0], t))
            if not anchors:
                refuse("no usable step change inside the clip")
                continue
            clips.append((vid, centre, ws, we, anchors))

    # The usual next step for each step, from every usable change in the dataset.
    pair = collections.Counter((X, Y) for c in clips for X, Y, _t in c[4])
    first = collections.Counter(X for c in clips for X, _Y, _t in c[4])
    usual = {}
    for (X_, Y_), n in pair.items():
        if n > pair.get((X_, usual.get(X_)), 0):
            usual[X_] = Y_

    for vid, centre, ws, we, anchors in clips:
        seed = f"{vid}|tile|{ws}"
        # The clip's least predictable change, so the step name is as little a
        # matter of knowing the usual order as the clip allows; ties by hash.
        X, Y, t = min(anchors, key=lambda c: (pair[(c[0], c[1])] / first[c[0]],
                                              pick(f"{seed}|{c[2]}", 10**9, "anchor")))
        L, rel = we - ws + 1, t - ws
        x, y = name(X), name(Y)
        q = TRANSITION_TEMPLATES[pick(seed, len(TRANSITION_TEMPLATES), "template")] \
            .format(step=x)
        facts = (f"- In this clip the surgeon performs {x}. At {clock(rel)} in this "
                 f"clip, the surgeon moves on from it to {y}.")
        guidance = (
            f"Name the step that follows {x} as written above -- {y} -- and give "
            f"the time it begins, {clock(rel)}, in the clip's own time. Say what the "
            "surgeon did, never what the surgeon should do. Do not call the order "
            "correct, standard or typical, do not explain why the surgeon moved on, "
            "do not mention any other step in the clip, and do not judge how any "
            "step was performed. "
            + "Write one or two complete sentences, starting with a capital letter. "
            + TRANSITION_OPENINGS[pick(seed, len(TRANSITION_OPENINGS), "opening")]
            .format(x=x))
        out.append({
            "video": vid, "centre": centre,
            "event_id": f"{vid}_tile{ws}_{we}",
            "kind": "transition_review",
            "question": q, "facts": facts, "guidance": guidance,
            "grounding": {
                "phase_name": f"{x} -> {y}", "phase_id": ws,
                "clip_start_s": ws, "clip_end_s": we, "clip_seconds": L,
                "phase_start_s": ws, "phase_end_s": we,
                "step_before": x, "step_after": y,
                "change_at": clock(rel), "change_at_s": rel, "change_abs_s": t,
                "change_position": round(rel / L, 3),
                "changes_in_clip": len(anchors),
                "predictability": round(pair[(X, Y)] / first[X], 3),
                "usual_next": name(usual[X]), "next_is_usual": Y == usual[X],
                "events": [], "has_event": False, "n_events": 0, "n_findings": 0,
                "source": "MultiBypass140 step labels",
            },
        })
    return out, refused


def build_forecasts(root: str = ROOT) -> tuple[list[dict], dict[str, int]]:
    """One record per clip that stops just before a step change: what comes next?

    Walking each video in order, a clip ends FORECAST_GAP_S seconds before a usable
    step change and starts where the previous clip ended (at most SEG_MAX_S back), so
    no two clips share footage and none shows the step it asks about. A change is
    usable if both steps are named, both run at least MIN_RUN_SECONDS, the second
    begins the second the first ends, and at least 5 minutes have passed since the
    previous clip ended. The answer is the step that followed -- what this surgeon
    did, which is the usual next step in 61% of the dataset and not in the rest.
    """
    vids = load_iae(root)
    _phase_names, step_names = load_names(root)
    out: list[dict] = []
    refused: dict[str, int] = {}

    def refuse(why: str) -> None:
        refused[why] = refused.get(why, 0) + 1

    def name(lab) -> str:
        return step_phrase(step_names.get(lab, f"step {lab}"))

    picked, every = [], []
    for vid, (centre, rows) in sorted(vids.items()):
        secs = sorted((r["Original_frame_id"], r.get("Step_gt")) for r in rows
                      if r.get("Original_frame_id") is not None)
        runs: list[list] = []
        for t, lab in secs:
            if runs and runs[-1][0] == lab and t == runs[-1][2] + 1:
                runs[-1][2] = t
            else:
                runs.append([lab, t, t])
        cursor = 0
        for i in range(len(runs) - 1):
            a, b = runs[i], runs[i + 1]
            if a[0] == b[0]:
                continue
            if NULL_STEP in (name(a[0]), name(b[0])):
                refuse("one side is the dataset's null step")
                continue
            if min(a[2] - a[1], b[2] - b[1]) + 1 < MIN_RUN_SECONDS or b[1] != a[2] + 1:
                refuse(f"a step under {MIN_RUN_SECONDS}s, or unlabelled seconds between")
                continue
            every.append((a[0], b[0]))
            we = b[1] - 1 - FORECAST_GAP_S
            if we - cursor + 1 < SEG_MIN_S:
                refuse("under 5 minutes since the previous clip ended")
                continue
            ws = max(cursor, we - SEG_MAX_S + 1)
            picked.append((vid, centre, a[0], b[0], ws, we, b[1]))
            cursor = b[1]

    pair = collections.Counter(every)
    first = collections.Counter(X for X, _ in every)
    usual = {}
    for (X_, Y_), n in pair.items():
        if n > pair.get((X_, usual.get(X_)), 0):
            usual[X_] = Y_

    for vid, centre, X, Y, ws, we, t in picked:
        seed = f"{vid}|next|{t}"
        x, y = name(X), name(Y)
        q = FORECAST_TEMPLATES[pick(seed, len(FORECAST_TEMPLATES), "template")]
        # The step the clip ends on is kept in the grounding but not shown to the
        # model: told it, the model put it in the answer ("After finishing ...").
        facts = (f"- The step the surgeon performs next, which the clip does not "
                 f"show, is {y}.")
        guidance = (
            f"Name the step the surgeon performs next as written above -- {y} -- "
            "and nothing else: do not say what the surgeon was doing before. Say "
            "what the surgeon does next, never what the surgeon should do; do not "
            "call it the correct, usual or expected step, do not explain why, and "
            "give no time -- the next step is not in the clip. Write one or two "
            "complete sentences in the present tense, starting with a capital letter. "
            + FORECAST_OPENINGS[pick(seed, len(FORECAST_OPENINGS), "opening")])
        L = we - ws + 1
        out.append({
            "video": vid, "centre": centre,
            "event_id": f"{vid}_next{t}_clip{ws}_{we}",
            "kind": "forecast_review",
            "question": q, "facts": facts, "guidance": guidance,
            "grounding": {
                "phase_name": f"{x} -> {y}", "phase_id": ws,
                "clip_start_s": ws, "clip_end_s": we, "clip_seconds": L,
                "phase_start_s": ws, "phase_end_s": we,
                "step_before": x, "step_after": y,
                "next_begins_abs_s": t, "hidden_gap_s": FORECAST_GAP_S,
                "predictability": round(pair[(X, Y)] / first[X], 3),
                "usual_next": name(usual[X]), "next_is_usual": Y == usual[X],
                "events": [], "has_event": False, "n_events": 0, "n_findings": 0,
                "source": "MultiBypass140 step labels",
            },
        })
    return out, refused


def build_locates(root: str = ROOT) -> tuple[list[dict], dict[str, int]]:
    """Where in the whole recording: a step, a phase, or one adverse event.

    Every kind is restricted to targets with exactly one answer in their video:
    a step or phase that occurs as a single unbroken stretch (any second run of the
    same label, however short, makes "where" ambiguous); an adverse event that is
    the only one of its kind AND grade; the earliest bleed; and the bleed whose
    grade is uniquely the highest. Uniqueness is checked against every event,
    including the ones we cannot describe, and an event we cannot describe on its
    own (overlapping another, or a type without published grade wording) is never
    the target.
    """
    vids = load_iae(root)
    phase_names, step_names = load_names(root)
    out: list[dict] = []
    refused: dict[str, int] = {}

    def refuse(why: str) -> None:
        refused[why] = refused.get(why, 0) + 1

    def sname(lab) -> str:
        return step_phrase(step_names.get(lab, f"step {lab}"))

    def pname(lab) -> str:
        return step_phrase(phase_names.get(lab, f"phase {lab}"))

    def runs(rows, key):
        r_: list[list] = []
        for r in rows:
            v, t = r.get(key), r["Original_frame_id"]
            if r_ and r_[-1][0] == v and t == r_[-1][2] + 1:
                r_[-1][2] = t
            else:
                r_.append([v, t, t])
        return r_

    for vid, (centre, rows) in sorted(vids.items()):
        rows = sorted((r for r in rows if r.get("Original_frame_id") is not None),
                      key=lambda r: r["Original_frame_id"])
        if not rows:
            continue
        dur = rows[-1]["Original_frame_id"] + 1
        step_at = {r["Original_frame_id"]: r.get("Step_gt") for r in rows}

        def during(a, b) -> str:
            seq = []
            for t in range(a, b + 1):
                lab = step_at.get(t)
                if lab is not None and (not seq or seq[-1] != lab):
                    seq.append(lab)
            names = [n for n in dict.fromkeys(sname(x) for x in seq) if n != NULL_STEP]
            if not names:
                return "an unnamed step"
            return names[0] if len(names) == 1 else ", then ".join(names)

        def add(kind, target, a, b, facts, extra, summary_events, seed_tail):
            seed = f"{vid}|locate|{kind}|{seed_tail}"
            tpls = LOCATE_TEMPLATES[kind]
            q = tpls[pick(seed, len(tpls), "template")].format(target=target)
            guidance = (
                f"Give the time span exactly as written above -- from {hms(a)} to "
                f"{hms(b)} -- in the recording's own time. "
                + extra +
                "Do not say why anything happened, whether it was controlled, or "
                "what should have been done, and do not judge how anything was "
                "performed. Write one or two complete sentences in the present "
                "tense, starting with a capital letter.")
            out.append({
                "video": vid, "centre": centre,
                "event_id": f"{vid}_locate_{kind}_{a}_{b}",
                "kind": "locate_review",
                "question": q, "facts": facts, "guidance": guidance,
                "grounding": {
                    "locate_kind": kind, "target": target,
                    "phase_name": f"{kind}: {target}", "phase_id": a,
                    "clip_start_s": 0, "clip_end_s": dur - 1, "clip_seconds": dur,
                    "phase_start_s": a, "phase_end_s": b,
                    "span": f"{hms(a)}-{hms(b)}", "span_start": hms(a),
                    "span_end": hms(b), "span_seconds": b - a + 1,
                    "events": summary_events, "has_event": bool(summary_events),
                    "n_events": len(summary_events), "n_findings": len(summary_events),
                    "source": "MultiBypass140 phase, step and IAE labels",
                },
            })

        # 1. steps and 2. phases that happen once, as one unbroken stretch
        for key, kind, namer, floor in (("Step_gt", "step", sname, MIN_RUN_SECONDS),
                                        ("Phase_gt", "phase", pname, 60)):
            rr = runs(rows, key)
            count = collections.Counter(r[0] for r in rr)
            for lab, a, b in rr:
                n = namer(lab)
                if n == NULL_STEP or "null" in n.lower():
                    continue
                if count[lab] != 1:
                    refuse(f"{kind} occurs more than once in its video")
                    continue
                if b - a + 1 < floor:
                    refuse(f"{kind} shorter than {floor}s")
                    continue
                facts = (f"- {n[0].upper()}{n[1:]} is performed once in this "
                         f"operation, from {hms(a)} to {hms(b)}." if kind == "step" else
                         f"- The {n} phase of this operation runs from {hms(a)} to "
                         f"{hms(b)}.")
                extra = (f"Name the {'step' if kind == 'step' else 'phase'} exactly "
                         f"as written -- {n}. ")
                add(kind, n, a, b, facts, extra, [], f"{lab}")

        # 3-5. adverse events
        evs = sorted((e for e in build_events(rows).values() if e["start_s"] is not None),
                     key=lambda e: e["start_s"])
        def describable(e):
            return usable(e, SEGMENT_TYPES) is None and not e.get("shares_frames")
        def finding(e, ty):
            g = e["severity"][ty]
            return {"event_type": ty, "severity": g, "severity_means": SEVERITY[ty][g],
                    "step": during(e["start_s"], e["end_s"]),
                    "interval": f"{hms(e['start_s'])}-{hms(e['end_s'])}",
                    "start_s": e["start_s"], "end_s": e["end_s"],
                    "duration_s": e["duration_s"]}
        def desc(ty, g, article=True):
            kind = a_kind(ty) if article else KIND_WORD[ty]
            return f"{kind} {SEVERITY_JOIN[ty]} {SEVERITY[ty][g]}"
        def ev_facts(lead, e, ty, say_grade=True):
            g = e["severity"][ty]
            tail = f" It is {desc(ty, g)}." if say_grade else ""
            return (f"- {lead} runs from {hms(e['start_s'])} to {hms(e['end_s'])}, "
                    f"during {during(e['start_s'], e['end_s'])}.{tail}")
        sev_extra = ("Name the kind of event and the step during which it happens, and "
                     "say how serious it was in the annotation's own words, never as a "
                     "number or grade. ")

        kg = collections.Counter((t, e["severity"].get(t)) for e in evs for t in e["types"])
        for e in evs:
            tys = [t for t in e["types"] if t in SEGMENT_TYPES]
            if len(e["types"]) != 1 or not tys or not describable(e):
                continue
            ty = tys[0]
            if kg[(ty, e["severity"][ty])] != 1:
                continue
            add("event", desc(ty, e["severity"][ty]), e["start_s"], e["end_s"],
                ev_facts(f"The only {desc(ty, e['severity'][ty], article=False)} in "
                         f"this operation", e, ty, say_grade=False),
                sev_extra, [finding(e, ty)], e["event_id"])

        bleeds = [e for e in evs if "Bleeding" in e["types"]]
        if bleeds:
            b0 = bleeds[0]
            if len(bleeds) > 1 and bleeds[1]["start_s"] == b0["start_s"]:
                refuse("two bleeds start at the same second")
            elif not describable(b0):
                refuse("first bleed overlaps another event")
            else:
                add("first_bleed", "first bleed", b0["start_s"], b0["end_s"],
                    ev_facts("The first bleeding event in this operation", b0,
                             "Bleeding"), sev_extra, [finding(b0, "Bleeding")], "first")
            graded = [e for e in bleeds if "Bleeding" in e.get("severity", {})]
            if graded:
                top = max(int(e["severity"]["Bleeding"]) for e in graded)
                worst = [e for e in graded if int(e["severity"]["Bleeding"]) == top]
                if len(worst) != 1:
                    refuse("no single most serious bleed")
                elif not describable(worst[0]):
                    refuse("most serious bleed overlaps another event")
                else:
                    w = worst[0]
                    add("worst_bleed", "most serious bleed", w["start_s"], w["end_s"],
                        ev_facts("The most serious bleeding event in this operation",
                                 w, "Bleeding"), sev_extra, [finding(w, "Bleeding")],
                        "worst")
    return out, refused


def balance_locates(qs: list[dict]) -> list[dict]:
    """The balanced locate set (Yulu, 10/13): equal numbers per quarter of the video,
    and steps and phases held to 3x the most serious bleed.

    Each question goes in the quarter of its recording holding the midpoint of its
    answer. A type is capped by its thinnest quarter, so every quarter is equally
    likely to hold the answer and "look near the start" is no shortcut. Steps and
    phases are limited to three times the most-serious-bleed count per quarter, so
    they do not swamp the error questions -- uncapped they were 90% of the pool.
    Mechanical, thermal and ischemic injuries are too rare to split (40 in all) and
    are kept whole. First-bleed questions are dropped: 105 of 124 fall in the first
    quarter and none in the last, so they cannot be balanced and would teach the
    very prior this removes.
    """
    def quarter(q):
        g = q["grounding"]
        return min(3, int(4 * ((g["phase_start_s"] + g["phase_end_s"]) / 2)
                          / g["clip_seconds"]))

    def bkind(q):
        g = q["grounding"]
        k = g["locate_kind"]
        return k if k in ("step", "phase") else f"{k}:{g['events'][0]['event_type']}"

    cells = collections.defaultdict(list)
    for q in sorted(qs, key=lambda q: pick(q["event_id"], 10**9, "balance")):
        cells[(bkind(q), quarter(q))].append(q)
    thinnest = lambda k: min(len(cells[(k, i)]) for i in range(4))
    worst = thinnest("worst_bleed:Bleeding")
    cap = {"step": 3 * worst, "phase": 3 * worst,
           "event:Bleeding": thinnest("event:Bleeding"),
           "worst_bleed:Bleeding": worst}
    keep_all = ("event:Mechanical injury", "event:Thermal injury",
                "event:Ischemic injury")
    out = []
    for (k, i), items in sorted(cells.items()):
        if k in keep_all:
            out += items
        elif k in cap:
            # Distinct videos first, so one long recording cannot fill a cell.
            seen, first, rest = set(), [], []
            for q in items:
                (rest if q["video"] in seen else first).append(q)
                seen.add(q["video"])
            out += (first + rest)[:cap[k]]
    out.sort(key=lambda q: (q["video"], q["grounding"]["phase_start_s"]))
    return out


def build(root: str = ROOT) -> tuple[list[dict], dict[str, int]]:
    """One record per (video, phase): what went wrong there, or nothing."""
    vids = load_iae(root)
    phase_names, step_names = load_names(root)
    out: list[dict] = []
    refused: dict[str, int] = {}

    def refuse(why: str) -> None:
        refused[why] = refused.get(why, 0) + 1

    for vid, (centre, rows) in sorted(vids.items()):
        # Phases the video actually contains. A handful of frames is a boundary
        # artefact rather than a phase the surgeon performed, so short ones are not
        # made into questions.
        frames_per_phase: collections.Counter = collections.Counter(
            r.get("Phase_gt") for r in rows)
        # The phase's own extent. Every record has one, including the clean phases
        # that carry no events at all -- which is why the span cannot be taken from
        # an event, as an earlier version did. Job 31711 died on its first record
        # for exactly that: the first phase sampled was clean.
        phase_span: dict[int, list[int]] = {}
        for r in rows:
            ph, fr = r.get("Phase_gt"), r.get("Original_frame_id")
            if ph is None or fr is None:
                continue
            cur = phase_span.setdefault(ph, [fr, fr])
            cur[0] = min(cur[0], fr)
            cur[1] = max(cur[1], fr)
        events = build_events(rows)
        # An event is attached to EVERY phase its frames touch, not to the phase
        # holding most of them.
        #
        # Assigning by majority was a real defect, measured: 36 events straddle a
        # phase boundary, and 26 of 817 negatives in job 31712 therefore said "no
        # adverse event is recorded anywhere in this phase" while containing flagged
        # frames -- one of them 182 seconds of recorded bleeding. This module's own
        # docstring calls that the single worst error the dataset could contain and
        # notes no downstream checker could catch it. The generator refused 211
        # events for step-boundary ambiguity and then committed the identical error
        # at the phase boundary, silently, into the class it calls most valuable.
        by_phase: dict[int, list[dict]] = collections.defaultdict(list)
        for _eid, ev in sorted(events.items()):
            for ph in (ev.get("phases") or {}):
                if ph is not None:
                    by_phase[ph].append(ev)

        for phase_id, nframes in sorted(frames_per_phase.items()):
            if phase_id is None:
                continue
            if nframes < MIN_PHASE_SECONDS:
                refuse(f"phase shorter than {MIN_PHASE_SECONDS}s")
                continue
            phase = step_phrase(phase_names.get(phase_id, f"phase {phase_id}"))
            if phase == NULL_STEP:
                refuse("frames outside any named phase")
                continue

            kind, evs = classify_phase(by_phase.get(phase_id, []))
            if kind == "dropped":
                refuse("phase holds an event we cannot describe")
                continue

            seed = f"{vid}|{phase_id}"
            q = TEMPLATES[pick(seed, len(TEMPLATES), "template")].format(phase=phase)

            if kind == "positive":
                lines, summary = [], []
                for ev in sorted(evs, key=lambda e: e["start_s"] or 0):
                    lines.append(describe(ev, step_names))
                    steps = [step_phrase(step_names.get(s, f"step {s}"))
                             for s, _n in ev["steps"].most_common()]
                    for ty in [x for x in ev["types"] if x in COMMON_TYPES]:
                        summary.append({
                            "step": steps[0] if steps else None,
                            "steps": steps,
                            "step_id": ev["step"],
                            "event_type": ty,
                            "severity": ev["severity"][ty],
                            "severity_means": SEVERITY[ty][ev["severity"][ty]],
                            "severity_varied": bool(
                                ev.get("severity_varied", {}).get(ty)),
                            "spans_steps": len(steps) > 1,
                            "duration_s": ev["duration_s"],
                            "start_s": ev["start_s"], "end_s": ev["end_s"]})
                facts = "\n".join(lines)
                guidance = (
                    f"Report every one of the {len(evs)} episode"
                    f"{'s' if len(evs) != 1 else ''} above and nothing else. For "
                    "each, give what kind it was, the step or steps it happened "
                    "during, and how serious it was in the terms the annotation "
                    "uses. Where an episode ran across more than one step, name "
                    "them in the order given. Where an episode carried two kinds of "
                    "event, report both. Use the annotation's severity wording "
                    "precisely -- if it says less vital tissue, say less vital "
                    "tissue, because dropping that word loses the distinction "
                    "between one grade and another. Do not give a number or a "
                    "grade. Do not add an intensity word the annotation does not "
                    "use, such as severe or minimal. Do not say why it happened, "
                    "whether it was controlled, or what should have been done. "
                    + OPENINGS[pick(seed, len(OPENINGS), "opening")])
            else:
                facts = ("- No intraoperative adverse event is recorded anywhere in "
                         "this phase.")
                guidance = (
                    "Nothing was recorded here. Say so in one sentence and stop. Do "
                    "not manufacture a fault. Do not manufacture a merit either: no "
                    "recorded event means nobody wrote down a problem, not that the "
                    "dissection was clean, the technique good or the phase "
                    "uneventful in any way you could see.")

            out.append({
                "video": vid, "centre": centre,
                "event_id": f"{vid}_phase{phase_id}",
                "kind": "phase_review",
                "question": q, "facts": facts, "guidance": guidance,
                "grounding": {
                    "phase_name": phase, "phase_id": phase_id,
                    "phase_seconds": nframes,
                    "phase_start_s": phase_span.get(phase_id, [None, None])[0],
                    "phase_end_s": phase_span.get(phase_id, [None, None])[1],
                    "events": summary if kind == "positive" else [],
                    "has_event": kind == "positive",
                    "n_events": len(evs),
                    "n_findings": len(summary) if kind == "positive" else 0,
                    "source": "MultiBypass140 IAE labels",
                },
            })
    return out, refused


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--unit", choices=["step", "phase", "segment", "transition", "forecast", "locate"], default="step",
                    help="step: one record per uniquely-addressable stretch of a "
                         "single step -- 805 positives and 806 distinct addresses. "
                         "phase: the older unit, 446 positives and only 12 "
                         "addresses, so 48 possible question strings.")
    ap.add_argument("--neg-per-pos", type=float, default=1.5, metavar="R",
                    help="keep R negatives per positive (step unit only). 3,114 "
                         "negatives exist against 805 positives; taking all of them "
                         "would put the guessing baseline at 79%%. Default 1.5 "
                         "gives ~2,000 records at 40%% positive.")
    ap.add_argument("--questions-only", action="store_true",
                    help="build and print the questions and facts; call no model")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--videos", default="", metavar="ID,ID,...",
                    help="keep EVERY record from these videos, in video and time "
                         "order, instead of a spread sample -- to show how whole "
                         "recordings are cut. Not combinable with --limit.")
    ap.add_argument("--balanced", action="store_true",
                    help="locate unit: the balanced set -- equal per quarter of the "
                         "video, steps and phases at 3x the most serious bleed")
    ap.add_argument("--ids", default="", metavar="QA_ID,...",
                    help="keep only these records (qa_id as written in qa_records.jsonl), "
                         "to regenerate a handful without rerunning a batch")
    ap.add_argument("--shard", default="", metavar="i/n",
                    help="run only shard i of n of the selected batch, so one "
                         "batch can be split across several short jobs. The "
                         "selection is identical in every shard; only the slice "
                         "differs, so the shards reassemble into one batch.")
    ap.add_argument("--multi-only", action="store_true",
                    help="keep only records with more than one recorded event "
                         "(plus the clean ones, so the invention test survives). "
                         "78 records of 636 have two or more, so a normal sample "
                         "of 12 contains one or two and proves nothing about how "
                         "several events are written up.")
    ap.add_argument("--balance", type=float, default=0, metavar="RATIO",
                    help="keep at most RATIO negatives per positive. Unbalanced, "
                         "negatives are ~79%% of the batch and a model scores that "
                         "by always answering 'nothing went wrong'. --balance 1 "
                         "gives an even split; the alternative is to keep "
                         "everything and report the two classes separately.")
    ap.add_argument("-o", "--output", default=None,
                    help="write the questions as JSONL")
    ap.add_argument("--generate", action="store_true",
                    help="call the model for answers. Without it, questions only.")
    ap.add_argument("--system-prompt",
                    default="Prompts_And_Pipeline/system-prompt-multibypass.md")
    ap.add_argument("--backend", choices=["ollama", "transformers"],
                    default="transformers")
    ap.add_argument("--model-id", default="Qwen/Qwen3.6-35B-A3B")
    ap.add_argument("--ollama-host", default="http://localhost:11434")
    ap.add_argument("--ollama-model", default="qwen3.6-35b-a3b-iq4xs")
    ap.add_argument("--ollama-num-ctx", type=int, default=12288)
    ap.add_argument("--device-map", default="auto")
    ap.add_argument("--max-new-tokens", type=int, default=9000)
    ap.add_argument("--temperature", type=float, default=0.7)
    ap.add_argument("--max-retries", type=int, default=3)
    ap.add_argument("--output-dir", default="outputs/multibypass_qa")
    args = ap.parse_args()

    _p, step_names = load_names(args.root)
    problems = check_templates(step_names)
    for i, tpl in enumerate(STEP_TEMPLATES):
        for slot in ("{step}", "{prev}", "{next}"):
            head = tpl.split(slot)[0]
            if not any(head.endswith(x) for x in LEGAL_BEFORE):
                problems.append(f"step template {i}: {slot} is not preceded by a "
                                f"preposition or article")
    if problems:
        print("TEMPLATE VALIDATION FAILED (rule 2.5):")
        for b in problems:
            print(f"  {b}")
        return 1
    print(f"templates validated against all {len(step_names)} step labels\n")

    if args.unit == "step":
        qs, refused = build_steps(args.root)
        # Negatives outnumber positives four to one. That ratio is true of surgery
        # and it is also what would let a model score 79% by always answering
        # "nothing went wrong", so it is sampled rather than taken whole. Positives
        # are never dropped -- they are the scarce half.
        if args.neg_per_pos > 0:
            p_all = [q for q in qs if q["grounding"]["has_event"]]
            n_all = [q for q in qs if not q["grounding"]["has_event"]]
            keep = min(len(n_all), int(len(p_all) * args.neg_per_pos))
            stride = max(1, len(n_all) // max(keep, 1))
            qs = p_all + n_all[::stride][:keep]
            qs.sort(key=lambda q: (q["video"], q["grounding"]["phase_start_s"]))
            print(f"negatives sampled at {args.neg_per_pos} per positive: "
                  f"{keep} kept of {len(n_all)}")
        print(f"{len(qs)} step-review questions built\n")
    elif args.unit == "locate":
        qs, refused = build_locates(args.root)
        kinds = collections.Counter(q["grounding"]["locate_kind"] for q in qs)
        print(f"{len(qs)} find-it-in-the-recording questions built: {dict(kinds)}")
        print("  refused:", dict(sorted(refused.items(), key=lambda kv: -kv[1])))
        for k in kinds:
            sp = sorted(q["grounding"]["span_seconds"] for q in qs
                        if q["grounding"]["locate_kind"] == k)
            print(f"  {k:<12s} answer span median {sp[len(sp) // 2] / 60:.1f} min")
        print(f"  distinct questions: {len({q['question'] for q in qs})} of {len(qs)}\n")
    elif args.unit in ("transition", "forecast"):
        qs, refused = (build_transitions if args.unit == "transition"
                       else build_forecasts)(args.root)
        print(f"{len(qs)} {'next-step' if args.unit == 'transition' else 'what-comes-next'}"
              f" questions built")
        print("  refused:", dict(sorted(refused.items(), key=lambda kv: -kv[1])))
        if args.unit == "transition":
            fifths = collections.Counter(min(4, int(q["grounding"]["change_position"] * 5))
                                         for q in qs)
            print("  change position in clip, by fifth:", [fifths.get(k, 0) for k in range(5)])
        secs = sorted(q["grounding"]["clip_seconds"] for q in qs)
        if secs:
            print(f"  clip length: average {sum(secs) / len(secs) / 60:.1f}, median "
                  f"{secs[len(secs) // 2] / 60:.1f}, range {secs[0] / 60:.1f}-"
                  f"{secs[-1] / 60:.1f} min")
            ps = [q["grounding"]["predictability"] for q in qs]
            usual_ = sum(q["grounding"]["next_is_usual"] for q in qs)
            print(f"  GUESSING BASELINE for the step name: {100 * usual_ / len(qs):.0f}% "
                  f"(always naming the usual next step for the step the clip is on)")
            print(f"  clips where the next step is NOT the usual one: "
                  f"{len(qs) - usual_}")
            print(f"  centres: {dict(collections.Counter(q['centre'] for q in qs))}")
            print(f"  distinct questions: {len({q['question'] for q in qs})} of {len(qs)}\n")
    elif args.unit == "segment":
        qs, refused = build_segments(args.root)
        pos_ = [q for q in qs if q["grounding"]["has_event"]]
        print(f"{len(qs)} clip-review questions built: {len(pos_)} with one event, "
              f"{len(qs) - len(pos_)} clean")
        print("  refused:", dict(sorted(refused.items(), key=lambda kv: -kv[1])))
        # Where the event sits in its clip, in fifths. A flat row is the point: a
        # bunched one would mean a model can find the clue without looking.
        fifths = collections.Counter(min(4, int(q["grounding"]["event_position"] * 5))
                                     for q in pos_)
        print("  event position in clip, by fifth:",
              [fifths.get(k, 0) for k in range(5)])
        both = sum(1 for q in pos_ if q["grounding"].get("moment") == "both")
        print(f"  clips with two findings at the same moment: {both}")
        # Yulu asked for these by name (9/23): average, median and range.
        for label, grp in (("with an event", pos_),
                           ("clean", [q for q in qs if not q["grounding"]["has_event"]])):
            secs = sorted(q["grounding"]["clip_seconds"] for q in grp)
            if secs:
                print(f"  clip length, {label:<13s} mean {sum(secs) / len(secs) / 60:4.1f}"
                      f"  median {secs[len(secs) // 2] / 60:4.1f}"
                      f"  range {secs[0] / 60:.1f}-{secs[-1] / 60:.1f} min")
        # Overlap is the rule this unit exists to enforce, so prove it on every build.
        spans = collections.defaultdict(list)
        for q in qs:
            spans[q["video"]].append((q["grounding"]["clip_start_s"],
                                      q["grounding"]["clip_end_s"]))
        clash = sum(1 for v in spans.values() for (a, b), (c, d)
                    in zip(sorted(v), sorted(v)[1:]) if c <= b)
        print(f"  clips sharing footage with another clip: {clash}\n")
        if clash:
            print("OVERLAP FOUND -- refusing to continue.")
            return 1
    else:
        qs, refused = build(args.root)
        print(f"{len(qs)} phase-review questions built\n")
    if args.videos:
        if args.limit:
            print("--videos keeps every record of the named videos; drop --limit.")
            return 1
        want = [v.strip() for v in args.videos.split(",") if v.strip()]
        missing = [v for v in want if v not in {q["video"] for q in qs}]
        if missing:
            print(f"--videos: no records for {', '.join(missing)}")
            return 1
        qs = [q for q in qs if q["video"] in want]
        qs.sort(key=lambda q: (want.index(q["video"]),
                               q["grounding"].get("clip_start_s",
                                                  q["grounding"].get("phase_start_s", 0))))
        print(f"--videos: every record from {len(want)} video(s), {len(qs)} in all\n")
    if args.balanced:
        if args.unit != "locate":
            print("--balanced applies to --unit locate only")
            return 1
        qs = balance_locates(qs)
        tab = collections.Counter()
        for q in qs:
            g = q["grounding"]; k = g["locate_kind"]
            k = k if k in ("step", "phase") else f"{k}:{g['events'][0]['event_type']}"
            mid = (g["phase_start_s"] + g["phase_end_s"]) / 2
            tab[(k, min(3, int(4 * mid / g["clip_seconds"])))] += 1
        print(f"--balanced: {len(qs)} questions")
        for k in sorted({k for k, _ in tab}):
            row = [tab[(k, i)] for i in range(4)]
            print(f"  {k:<32s} {row}  = {sum(row)}")
        print()
    if args.ids:
        want = {x.strip() for x in args.ids.split(",") if x.strip()}
        have = {f"mb140_{q['video']}_{q['event_id']}": q for q in qs}
        missing = sorted(want - set(have))
        if missing:
            print(f"--ids: not in the pool: {', '.join(missing)}")
            return 1
        qs = [q for k, q in have.items() if k in want]
        print(f"--ids: {len(qs)} record(s) selected\n")
    if args.balance:
        # Negatives outnumber positives roughly four to one, because most phases of
        # most operations pass without a recorded event. That ratio is a true
        # property of surgery and it is also what lets a model score 79% by always
        # answering "nothing went wrong". Capping trades realism for a defensible
        # headline number; the alternative is to keep everything and report the two
        # classes separately, which is what I would do.
        p_all = [q for q in qs if q["grounding"]["has_event"]]
        n_all = [q for q in qs if not q["grounding"]["has_event"]]
        keep_n = min(len(n_all), int(len(p_all) * args.balance))
        step = max(1, len(n_all) // max(keep_n, 1))
        qs = p_all + n_all[::step][:keep_n]
        qs.sort(key=lambda q: (q["video"], q["grounding"]["phase_id"]))
        print(f"--balance {args.balance}: {len(p_all)} positives, {keep_n} negatives "
              f"of {len(n_all)} -> {len(qs)} records\n")

    if args.multi_only:
        before = sum(1 for q in qs if q["grounding"]["has_event"])
        qs = [q for q in qs
              if q["grounding"]["n_events"] > 1 or not q["grounding"]["has_event"]]
        after = sum(1 for q in qs if q["grounding"]["has_event"])
        print(f"--multi-only: {after} of {before} positives kept "
              f"(clean records untouched)\n")

    if args.unit not in ("transition", "forecast", "locate"):
        pos = [q for q in qs if q["grounding"]["has_event"]]
        neg = [q for q in qs if not q["grounding"]["has_event"]]
        print(f"\npositives (something recorded)  {len(pos):5d}  "
              f"({100 * len(pos) / max(len(qs), 1):.0f}%)")
        print(f"negatives (nothing recorded)    {len(neg):5d}  "
              f"({100 * len(neg) / max(len(qs), 1):.0f}%)   <- the invention test")
        print(f"events covered                  {sum(q['grounding']['n_events'] for q in qs):5d}")
        per = collections.Counter(q["grounding"]["n_events"] for q in pos)
        print(f"events per positive record: {dict(sorted(per.items()))}")

        print("\nby event type:")
        for k, v in collections.Counter(
                e["event_type"] for q in qs for e in q["grounding"]["events"]).items():
            print(f"  {k:<22s} {v}")
        print("\nby grade:")
        g = collections.Counter((e["event_type"], e["severity"])
                                for q in qs for e in q["grounding"]["events"])
        for (ty, lv), n in sorted(g.items()):
            print(f"  {ty:<22s} grade {lv}   {n:4d}")

        print(f"\ndistinct question strings: {len({q['question'] for q in qs})} of {len(qs)}")
        print(f"videos covered: {len({q['video'] for q in qs})}")

        # The number that decides whether the batch is worth generating. With negatives
        # in the mix the blind strategy is to answer "nothing went wrong" every time.
        if qs:
            blind = max(len(pos), len(neg)) / len(qs)
            which = "nothing went wrong" if len(neg) >= len(pos) else "something went wrong"
            print(f"\nGUESSING BASELINE: {100 * blind:.0f}%  -- always answering "
                  f"{which!r}")
            if blind > 0.8:
                print("  Too high. A model that looks at nothing beats most real systems")
                print("  on this batch. Balance it before generating.")
            else:
                print("  Detecting whether anything happened is the first half of the")
                print("  task; naming the step, type and grade is the second, and no")
                print("  blind strategy touches that at all.")

    if args.questions_only:
        print("\n" + "=" * 78)
        for q in qs[:args.limit or 6]:
            g = q["grounding"]
            tag = (", ".join(f"{e['event_type']} g{e['severity']}"
                             for e in g["events"]) or "nothing recorded")
            print(f"\n{q['video']}  {g['phase_name']}  [{tag}]")
            print(f"  Q: {q['question']}")
            print("  facts:")
            for line in q["facts"].splitlines():
                print(f"    {line}")
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            for q in qs:
                fh.write(json.dumps(q, ensure_ascii=False) + "\n")
        print(f"\nwrote {args.output}")

    if not args.generate:
        print("\n(no model called -- pass --generate for answers)")
        return 0

    if args.limit:
        # Spread across strata, not off the top. Taking the first N gives one video
        # and no negatives, which hides both halves of what a reviewer must check:
        # whether the model reports what happened, and whether it invents something
        # when nothing did. A third of the sample is negatives by construction.
        want_neg = max(1, args.limit // 3)
        bucket: dict[tuple, list] = collections.defaultdict(list)
        for q in qs:
            if q["grounding"]["has_event"]:
                if q["grounding"].get("moment") == "both":
                    bucket[("two findings at once", "")].append(q)
                    continue
                for e in q["grounding"]["events"][:1]:
                    bucket[(e["event_type"], e["severity"])].append(q)
        if args.unit == "locate":
            # An equal share of each kind, each from a different video, hashed order.
            order = sorted(qs, key=lambda q: pick(q["event_id"], 10**9, "sample"))
            kinds = ["step", "phase", "event", "first_bleed", "worst_bleed"]
            per = max(1, args.limit // len(kinds))
            picked = []
            for k in kinds:
                seen = set()
                for q in order:
                    if len(seen) == per:
                        break
                    if q["grounding"]["locate_kind"] == k and q["video"] not in seen:
                        picked.append(q); seen.add(q["video"])
            want_neg, bucket = 0, {}
        elif args.unit in ("transition", "forecast"):
            # Half where the next step is the usual one and half where it is not --
            # the unusual half is where the step name cannot be guessed from the
            # procedure -- at most one clip per video, in hashed order.
            order = sorted(qs, key=lambda q: pick(q["event_id"], 10**9, "sample"))
            seen, picked = set(), []
            for want_usual, n in ((False, args.limit // 2),
                                  (True, args.limit - args.limit // 2)):
                k = 0
                for q in order:
                    if k == n:
                        break
                    if q["video"] in seen or q["grounding"]["next_is_usual"] != want_usual:
                        continue
                    picked.append(q); seen.add(q["video"]); k += 1
            want_neg, bucket = 0, {}
        elif args.unit == "segment":
            # Round-robin across type/grade buckets until the quota is full, in a
            # hashed order inside each bucket. The fixed per-bucket cut used for the
            # other units under-fills (12 asked, 10 positives) and, since the pool is
            # sorted by video, took every pilot clip from Bern.
            for k in bucket:
                bucket[k].sort(key=lambda q: pick(q["event_id"], 10**9, "sample"))
            quota, picked, rnd = args.limit - want_neg, [], 0
            while len(picked) < quota and any(len(b) > rnd for b in bucket.values()):
                for k in sorted(bucket):
                    if len(bucket[k]) > rnd and len(picked) < quota:
                        picked.append(bucket[k][rnd])
                rnd += 1
        else:
            per = max(1, (args.limit - want_neg) // max(len(bucket), 1))
            picked = [x for b in bucket.values() for x in b[:per]]
        negs = [] if args.unit in ("transition", "forecast", "locate") else \
            [q for q in qs if not q["grounding"]["has_event"]]
        step = max(1, len(negs) // want_neg) if want_neg else 1
        qs = (picked + negs[::step][:want_neg])[:args.limit]
        qs.sort(key=lambda q: (q["video"], q["grounding"]["phase_id"]))
        n_neg = sum(1 for q in qs if not q["grounding"]["has_event"])
        print(f"\nsample of {len(qs)}: {len(qs) - n_neg} with a recorded event, "
              f"{n_neg} with none, across {len({q['video'] for q in qs})} videos")

    if args.shard:
        # Splits the SELECTION, never the pool. Every shard runs the same --limit
        # sampling first and then takes every nth record of it, so the shards
        # reassemble into exactly the batch a single job would have produced --
        # no gaps, no duplicates. Sharding the pool instead would give each job
        # its own stratified draw and the union would be four overlapping samples.
        #
        # Striding rather than slicing because the selection is sorted by video:
        # a contiguous slice hands one shard every Bern case and another every
        # Strasbourg one, so a shard that fails takes a whole centre with it.
        i, n = (int(x) for x in args.shard.split("/"))
        if not 1 <= i <= n:
            print(f"--shard {args.shard}: i must be between 1 and n")
            return 1
        whole = len(qs)
        qs = qs[i - 1::n]
        n_neg = sum(1 for q in qs if not q["grounding"]["has_event"])
        print(f"--shard {i}/{n}: {len(qs)} of {whole} records "
              f"({len(qs) - n_neg} with an event, {n_neg} clean), "
              f"{len({q['video'] for q in qs})} videos")

    system_prompt = extract_system_prompt(Path(args.system_prompt))
    print(f"\nsystem prompt: {args.system_prompt} ({len(system_prompt)} chars)")
    processor = model = None
    if args.backend == "transformers":
        processor, model = load_text_model(args.model_id, args.device_map)

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    label = args.ollama_model if args.backend == "ollama" else args.model_id
    sink = (out_dir / "qa_records.jsonl").open("w", encoding="utf-8")
    for i, q in enumerate(qs, 1):
        qa, raw, attempts, errs = None, "", 0, []
        while attempts <= args.max_retries:
            attempts += 1
            tpl = {"segment_review": SEGMENT_USER_PROMPT,
                   "transition_review": TRANSITION_USER_PROMPT,
                   "forecast_review": FORECAST_USER_PROMPT,
                   "locate_review": LOCATE_USER_PROMPT}.get(q["kind"], USER_PROMPT)
            user = tpl.format(question=q["question"], facts=q["facts"],
                              guidance=q["guidance"])
            if args.backend == "ollama":
                raw = generate_ollama(args.ollama_host, args.ollama_model,
                                      system_prompt, q["question"], q["facts"],
                                      q["guidance"], args.ollama_num_ctx,
                                      args.max_new_tokens, args.temperature)
            else:
                raw = run_generation(processor, model, system_prompt, user,
                                     args.max_new_tokens, args.temperature)
            try:
                parsed = parse_json_payload(raw)
                if isinstance(parsed, dict):
                    parsed = [parsed]
                if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                    why = looks_real(parsed[0], q["question"])
                    if why is None:
                        qa = parsed[0]
                        break
                    errs.append(f"content_check: {why}")
                    continue
                errs.append(f"schema_mismatch: {type(parsed).__name__}")
            except Exception as exc:  # noqa: BLE001
                errs.append(f"{type(exc).__name__}: {exc}")
        status = "valid" if qa else "rejected"
        g = q["grounding"]
        tag = (", ".join(f"{e['event_type'][:4]}/g{e['severity']}"
                         for e in g["events"]) or "clean")
        print(f"  [{i}/{len(qs)}] {q['video']} {g['phase_name'][:22]:22s} "
              f"{tag:20s} {status}")
        rec = {
            "qa_id": f"mb140_{q['video']}_{q['event_id']}",
            "dataset": "MultiBypass140", "video": q["video"],
            "trial_id": q["video"], "centre": q["centre"],
            "task": "LRYGB", "question_kind": q["kind"],
            "span": f"{g.get('phase_start_s')}-{g.get('phase_end_s')}s",
            "generation_mode": {"segment_review": "annotation_only_segment_review",
                                "transition_review": "annotation_only_transition_review",
                                "forecast_review": "annotation_only_forecast_review",
                                "locate_review": "annotation_only_locate_review"}
                               .get(q["kind"], "annotation_only_phase_review"),
            "answer_schema": "split", "grounding": q["grounding"],
            "facts_shown_to_model": q["facts"], "answer_guidance": q["guidance"],
            "qa": [qa] if qa else None, "validation_status": status,
            "validation_error": errs[-1] if errs and not qa else None,
            "model": {"model_id": label, "backend": args.backend,
                      "attempts": attempts, "raw_output": raw if not qa else None,
                      "system_prompt_path": args.system_prompt},
        }
        sink.write(json.dumps(rec, ensure_ascii=False) + "\n")
        sink.flush()
    sink.close()
    print(f"\nwrote {out_dir / 'qa_records.jsonl'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
