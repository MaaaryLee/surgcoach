#!/usr/bin/env python3
"""Ask the written D1, D2 and D5 questions over AIxSuture videos as a coach would answer them.

Mairui's JIGSAWS pipeline (run_jigsaws_enriched_d.py on the jigsaws-coaching-d branch),
which Yulu asked on 2026-11-03 to reuse for AIxSuture, changed only where the dataset
differs:

  ratings    OSATS.xlsx has three raters per video; each item's rating here is the median
             of the three, so it is always a whole number one rater gave.
  rubric     the global rating score of Peters et al. 2023, Table 1 (aixsuture_reference.py),
             with five technique areas: JIGSAWS's suture/needle handling is split into
             instrument handling and suture technique.
  timing     none. AIxSuture has no gesture or kinematic annotation, so no step is timed
             and no answer places a quality at a moment.
  labels     allowed, as on JIGSAWS since 2026-10-29 (the README on her branch).
  model      the transformers backend on sunflower, as for every other batch here:
             temperature 0.7, 9000 new tokens, 3 retries, thinking on; the audit runs at
             temperature 0 (greedy). --backend llama keeps her llama-server call.

One question and answer per video. The model sees:

  task       what the students were asked to do, from the paper's Methods, verbatim
  rubric     Table 1, verbatim, for each technique area the plan covers, with this video's
             rating
  overall    for D1 only, the Overall performance rating and its description, which the
             answer opens with
  why        for D5 only, why the strongest area matters, restated from that area's own
             Table 1 descriptions (Table 1 gives no reasons)
  plan       which areas, in what order, and how long the answer may be

The answer is one short coaching paragraph that names each area the same way ("how you
planned your course of operation"), describes a level only where the rubric does (1, 3 or
5) and then in the description's own words, and makes no practice or technique suggestion.
Two gates check it: pattern checks against the evidence, then a second model call that
audits every sentence against the rubric levels, and is itself tested on four known
paragraphs at the start of each run. The rationale is written here from the evidence.
qa_slim.json keeps only each answer's span, question and answer.

Each video gets the rarest question it allows (D5, then D2, then D1). --limit picks a
pilot in the proportion 1 D5 : 3 D2 : 4 D1, with D1 spread across the three verdicts.

Questions only (no model; writes the prompts and rationales):
  python3 scripts/run_aixsuture_coaching_d.py --root <AIxSuture> --limit 8 \\
      --output-dir out/ --questions-only
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import statistics
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from aixsuture_reference import (  # noqa: E402
    GRS_RUBRIC,
    TASK_DESCRIPTION,
    WHY_IT_MATTERS,
    rubric_for,
)
from aixsuture_template_d_plan import (  # noqa: E402
    D_QUESTIONS,
    TECHNIQUE_AREAS,
    join_labels,
    seconds_to_timestamp,
    template_plan,
)

# The pilot's proportion (the user, 2026-11-03: about 4 D1, 3 D2 and 1 D5 in 8).
PILOT_SHARES = {"D5": 1, "D2": 3, "D1": 4}
RECENT_OPENERS_TO_SHOW = 5

# How the answer names each area. "How you planned your course of operation" is the
# user's choice for flow of operation on JIGSAWS (2026-10-21); the others turn the
# rubric's own words around. The rating labels are allowed too (since 2026-10-29), so the
# patterns accept them.
AREA_NAMES = {
    "respect_for_tissue": "the way you handled the tissue",
    "instrument_handling": "how you handled your instruments",
    "suture_technique": "your control of the suture",
    "time_and_motion": "how efficiently you moved",
    "flow_of_operation": "how you planned your course of operation",
}
AREA_NAME_PATTERNS = {
    "respect_for_tissue": r"\b(?:the way|how) you handled the tissue\b|\bhandling of the tissue\b|"
                          r"\btissue handling\b|\brespect for (?:the )?tissue\b",
    "instrument_handling": r"\b(?:the way|how) you handled (?:your|the) instruments\b|"
                           r"\bhandling of (?:your|the) instruments\b|\binstrument handling\b",
    "suture_technique": r"\bcontrol of the suture\b|\bsuture technique\b",
    "time_and_motion": r"\bhow efficiently you (?:moved|move)\b|\btime and motion\b|\beconomy of (?:motion|movement)\b",
    "flow_of_operation": r"\bplann\w*\b[^.]{0,30}\bcourse of (?:the )?operation\b|\bflow of (?:the )?operation\b",
}
# The earlier names for flow of operation, which the user found opaque.
OLD_FLOW_NAMES = re.compile(
    r"\b(?:the way you moved from one step to the next|how the procedure flowed|"
    r"how clearly you planned your way through)\b",
    re.IGNORECASE,
)


def placement_levels(score: int) -> set[int]:
    return {score} if score in (1, 3, 5) else {score - 1, score + 1}


def next_level(score: int) -> int | None:
    return {1: 3, 2: 3, 3: 5, 4: 5}.get(score)


# Wording only one described level of one element uses; an answer may not use a
# level's wording where the video neither sits at it nor is reaching for it. Table 1
# uses "awkward" at both 1 and 3, so only "stiff or awkward" marks the 3.
ANCHOR_PHRASES = {
    "respect_for_tissue": {1: r"unnecessary force|inappropriate use of instruments",
                           3: r"inadvertent damage",
                           5: r"minimal damage|consistently handled"},
    "time_and_motion": {1: r"many unnecessary moves",
                        3: r"some unnecessary moves|efficient time and motion",
                        5: r"economy of movement|maximum efficiency"},
    "instrument_handling": {1: r"tentative",
                            3: r"stiff or awkward|competent use of (?:the |your )?instruments",
                            5: r"fluid moves|no awkwardness"},
    "suture_technique": {1: r"clumsy|insecure|inadequately ty\w*|inability to maintain tension",
                         3: r"careful and slow|most knots placed",
                         5: r"excellent control of the suture|correct tension"},
    "flow_of_operation": {1: r"frequently stopped|discuss (?:the |your )?next move",
                          3: r"forward planning|steady progression",
                          5: r"obviously planned|effortless flow"},
}


def anchor_phrases(area: str) -> dict[int, str]:
    return ANCHOR_PHRASES[area]


def why_it_matters(area: str) -> str:
    return WHY_IT_MATTERS[area]["text"]


# ---------------------------------------------------------------------------
# Ratings: OSATS.xlsx, read with the standard library (openpyxl is not on sunflower)
# ---------------------------------------------------------------------------

XLSX_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RATED_ITEMS = [*TECHNIQUE_AREAS, "overall_performance"]


def read_xlsx_rows(path: Path) -> list[dict[str, str]]:
    """The first sheet's rows as dicts keyed by the header row."""
    with zipfile.ZipFile(path) as book:
        shared = []
        if "xl/sharedStrings.xml" in book.namelist():
            for si in ET.fromstring(book.read("xl/sharedStrings.xml")).iter(f"{XLSX_NS}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{XLSX_NS}t")))
        sheet = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
    rows = []
    for row in sheet.iter(f"{XLSX_NS}row"):
        cells = {}
        for cell in row.iter(f"{XLSX_NS}c"):
            column = re.match(r"[A-Z]+", cell.get("r", "")).group(0)
            value = cell.find(f"{XLSX_NS}v")
            if cell.get("t") == "inlineStr":
                cells[column] = "".join(t.text or "" for t in cell.iter(f"{XLSX_NS}t"))
            elif value is not None and value.text is not None:
                cells[column] = shared[int(value.text)] if cell.get("t") == "s" else value.text
        if cells:
            rows.append(cells)
    header = rows[0]
    return [{header[col]: val.strip() for col, val in row.items() if col in header} for row in rows[1:]]


def load_videos(root: Path) -> dict[str, dict[str, Any]]:
    """Each video's three raters' scores and the median of each item."""
    by_video: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in read_xlsx_rows(root / "OSATS.xlsx"):
        if row.get("VIDEO"):
            by_video[row["VIDEO"]].append(row)
    videos = {}
    for video_id, rows in sorted(by_video.items()):
        if len(rows) != 3:
            raise SystemExit(f"{video_id} has {len(rows)} rater rows in OSATS.xlsx, not 3")
        for field in ("STUDENT", "GROUP", "TIME"):
            if len({r[field] for r in rows}) != 1:
                raise SystemExit(f"{video_id}: the raters' rows disagree on {field}")
        rows.sort(key=lambda r: r["INVESTIGATOR"])
        raters = {item: [int(float(r[GRS_RUBRIC[item]["column"]])) for r in rows] for item in RATED_ITEMS}
        videos[video_id] = {
            "video_id": video_id,
            "student": rows[0]["STUDENT"],
            "group": rows[0]["GROUP"],
            "time": rows[0]["TIME"],
            "investigators": [r["INVESTIGATOR"] for r in rows],
            "rater_scores": raters,
            "scores": {item: int(statistics.median(values)) for item, values in raters.items()},
            "path": root / "videos" / f"{video_id}.mp4",
        }
    return videos


def video_seconds(path: Path) -> float:
    import av

    with av.open(str(path)) as container:
        if container.duration:
            return container.duration / av.time_base
        stream = container.streams.video[0]
        return float(stream.duration * stream.time_base)


def order_key(video_id: str) -> str:
    """A fixed shuffle, so a pilot does not take only the first students."""
    return hashlib.sha1(video_id.encode()).hexdigest()


def assign_templates(videos: dict[str, dict[str, Any]]) -> dict[str, str]:
    """One question per video: the rarest one the ranking strategy allows."""
    assigned = {}
    for video_id, video in videos.items():
        for template_id in ("D5", "D2", "D1"):
            if template_plan(template_id, video["scores"]) is not None:
                assigned[video_id] = template_id
                break
    return assigned


def pilot_selection(videos: dict[str, dict[str, Any]], assigned: dict[str, str], limit: int) -> list[str]:
    pools: dict[str, list[str]] = defaultdict(list)
    for video_id in sorted(assigned, key=order_key):
        pools[assigned[video_id]].append(video_id)
    total = sum(PILOT_SHARES.values())
    want = {t: min(len(pools[t]), round(limit * PILOT_SHARES[t] / total)) for t in ("D5", "D2")}
    want["D1"] = min(len(pools["D1"]), limit - sum(want.values()))
    chosen = pools["D5"][:want["D5"]] + pools["D2"][:want["D2"]]
    # D1 across the three verdicts in turn, so the pilot shows each opening.
    by_verdict = {level: [v for v in pools["D1"] if videos[v]["scores"]["overall_performance"] == level]
                  for level in (5, 3, 1)}
    d1: list[str] = []
    while len(d1) < want["D1"] and any(by_verdict.values()):
        for level in (5, 3, 1):
            if by_verdict[level] and len(d1) < want["D1"]:
                d1.append(by_verdict[level].pop(0))
    return chosen + d1


# ---------------------------------------------------------------------------
# Answer checks. Each returns a list of problems; an empty list keeps the answer.
# ---------------------------------------------------------------------------

DIGIT = re.compile(r"\d")
META_TERM = re.compile(
    r"\b(?:scores?|scored|scoring|ratings?|rated|rubrics?|anchors?|scales?|GRS|OSATS|"
    r"subscores?|annotat\w*|data|dataset|measurements?|kinematic\w*|sensors?|"
    r"gestures?|frames?|timestamps?|reference|median|raters?|ratios?|percent\w*|evidence|"
    r"descriptions?|assessments?|metrics?|standards?)\b",
    re.IGNORECASE,
)
# No level is placed against the ones above or below it (the user's rule of 2026-10-21):
# "beyond X, short of Y", "not yet", "the next level" all compare a rating with others.
COMPARISON = re.compile(
    r"\b(?:beyond|short of|not yet|fell short|falls short|falling short|went past|moved past|"
    r"gone past|past the point|surpass\w*|exceed\w*|level above|level below|next level|higher level|"
    r"lower level|step up|moving up|move up|between (?:the )?(?:two|levels?|descriptions?))\b",
    re.IGNORECASE,
)
HEADING = re.compile(r"(?:^|\n|[.!?]\s+)[A-Z][A-Za-z/]*(?: [A-Za-z/]+){0,2}:\s")
EXPERIENCE = re.compile(r"\b(?:novice|expert|beginner|experienced|hours of)\b", re.IGNORECASE)
# The study arm and whether the video is before or after training are not shown.
TRAINING_GROUP = re.compile(
    r"\b(?:head-mounted|e-learning|tutor-led|training course|(?:before|after) (?:your |the )?training)\b",
    re.IGNORECASE,
)
EXCLUDED_AREA = re.compile(
    r"\b(?:final product|finished (?:work|product)|end result|knowledge of (?:the )?(?:specific )?procedure)\b",
    re.IGNORECASE,
)
NOT_BENCH_MODEL = re.compile(
    r"\b(?:patients?|anatomy|anatomical|bleed\w*|heal\w*|assistant|operating room|"
    r"wound|skin|fascia|arter\w*|veins?|organs?|perfusion|operative field)\b",
    re.IGNORECASE,
)
# Mechanics, consequences and inner states no evidence ever supplies. A word is allowed
# where the task or rubric text shown for this record uses it ("tension" is in Table 1).
OUTSIDE_KNOWLEDGE = re.compile(
    r"\b(?:wrists?|tremors?|shak\w*|jerk\w*|wobbl\w*|drift\w*|wander\w*|sweep\w*|"
    r"arcs?|detours?|angles?|non-?dominant|postures?|ergonom\w*|elbows?|shoulders?|"
    r"fingers?|fatigue\w*|tired|tiring|stamina|energy|confiden\w*|re-?grasp\w*|"
    r"over-?adjust\w*|over-?correct\w*|fumbl\w*|slip\w*|tear\w*|search\w*|"
    r"grips?|gripping|grasp\w*|tension|risk\w*|safe|safety|safely|prevent\w*|"
    r"excessive|instinct\w*|stable|stability|nerv\w*|anxi\w*|stress\w*|appreciat\w*|effort|"
    r"hard work|dedicat\w*|commitment|proud)\b",
    re.IGNORECASE,
)
SUGGESTION = re.compile(
    r"\b(?:practi[cs]\w*|drills?|exercises?|try|trying|recommend\w*|suggest\w*|advis\w*|"
    r"next time|in the future|start by|begin by|slow down|speed up|take your time|"
    r"picture|visuali[sz]\w*|imagine)\b",
    re.IGNORECASE,
)
# Only the formal connectors and the known "naturally" pattern are blocked here; whether an
# everyday "so that" or "leads to" adds a consequence is the audit's call (rule 4), since
# blocking them outright stalled v6 on wording the evidence allowed.
CAUSAL_LINK = re.compile(
    r"\b(?:therefore|thus|consequently|as a result|will naturally|naturally (?:improve|follow)\w*)\b",
    re.IGNORECASE,
)
THROUGHOUT = re.compile(r"\b(?:throughout|every step|from start to finish|constantly|all the time)\b", re.IGNORECASE)
# One run has no before and after.
CHANGE_OVER_TIME = re.compile(
    r"\bimprov(?:ement|ed|ing)\s+(?:over|from|on)\b|\b(?:has|have)\s+(?:improved|progressed|grown)\b|"
    r"\bprogress(?:ed|ing)?\s+(?:from|beyond)\b|\bstarting to\b|\bbecoming\b|\bcompared (?:to|with) before\b|"
    r"\b(?:just yet|yet to|as yet|so far|right now|for now|at this (?:stage|point))\b|\byet(?=\s*[.,;:!?])",
    re.IGNORECASE,
)
SCALE_TALK = re.compile(r"\btiers?\b|\b(?:lower|higher|highest|top|bottom)\s+(?:levels?|tiers?|end of the scale)\b", re.IGNORECASE)
# Allowed where the rubric shown uses the word: Table 1's level 5 for flow of operation
# is "effortless flow".
OVERCLAIM = re.compile(
    r"\b(?:without deviation|flawless\w*|perfect\w*|understand\w*|talent\w*|effortless\w*|"
    r"master\w*|grasp of|unbroken|uninterrupted|seamless\w*|without (?:any )?(?:interruptions?|hesitation|pauses?)|"
    r"without breaking|rhythm\w*|smooth\w*)\b",
    re.IGNORECASE,
)
# There is no timing evidence, so nothing about time spent or particular steps.
STEP_LANGUAGE = re.compile(
    r"\b(?:travel\w*|farther|further|distance|took (?:longer|about|somewhat|more)|"
    r"as long as|longer than|extra time|time went|stationary|speed|"
    r"faster|quicker|slower|slowly|seconds?|minutes?)\b",
    re.IGNORECASE,
)
STEP_MENTION = re.compile(
    r"\b(?:pass\w* the needle|push\w* the needle|load\w* the needle|cut\w* the (?:suture|thread)|"
    r"throws?|when you (?:tied|cut|passed|pulled|loaded|placed))\b",
    re.IGNORECASE,
)
WHICH_TIME = re.compile(
    r"\b(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|last|final)\s+"
    r"(?:time|pass|pull|reach|suture|stitch|knot|throw)s?\b",
    re.IGNORECASE,
)
SIZE_WORDS = re.compile(
    r"\b(?:twice|(?:one and a half|two|three|four|five|six|seven|eight|several|many) times|"
    r"double\w*|triple\w*|half again)\b",
    re.IGNORECASE,
)
# A goal the trainee is still to reach is not something to keep up.
KEEP_GOAL = re.compile(r"\bgoal (?:here |there |now )?is (?:to )?(?:maintain|keep|continu|sustain)\w*", re.IGNORECASE)
HAND = re.compile(r"\b(?:left|right)(?=[- ](?:hand|instrument|arm|side|tool))", re.IGNORECASE)
# Short answers (the user's request of 2026-10-21): D2 as short as the Knot_Tying_D003 answer
# the user held up, D1 an overall verdict and the areas that stood out.
MAX_WORDS = {"D1": 50, "D2": 95, "D5": 85}
# D5's reason must come from the area's rubric, not from where the area ranks.
CIRCULAR_WHY = re.compile(
    r"\bmatters?\b[^.]*\b(?:stands? (?:out|above)|sets? (?:it|this|this area|this skill) apart|"
    r"(?:the|your) other (?:four )?areas|strongest|weaker)\b",
    re.IGNORECASE,
)
# D5's reason must carry WHY IT MATTERS's own words: E39Z's first pilot answer (job 37227)
# gave "anticipating your steps keeps the procedure moving continuously", its own reason,
# and the audit let it through.
WHY_PHRASES = {
    "respect_for_tissue": r"unnecessary force|minimal damage",
    "time_and_motion": r"economy of movement|unnecessary moves",
    "instrument_handling": r"fluid moves|tentative or awkward",
    "suture_technique": r"correct tension|placed? (?:the )?knots properly|tying them inadequately",
    "flow_of_operation": r"effortless flow|discuss (?:the |your )?next move",
}
# The rubric's words copied without the "your" a sentence needs: E39Z, job 37227,
# "You obviously planned course of operation".
MISSING_ARTICLE = re.compile(r"\byou (?:\w+ly )?planned course of operation\b", re.IGNORECASE)
# Table 1's own wording copied where it does not fit a sentence about "you" (the full run,
# jobs 37229-37236): "The goal is carefully handling of tissue...", "you were clumsy and
# insecure, inadequately tying knots and inability to maintain tension".
UNGRAMMATICAL = re.compile(
    r"\b(?:were|is|was|goal is|goal is to be) carefully handling of\b|\bgoal is (?:to )?consistently handled\b|"
    r"\btying knots and inability\b",
    re.IGNORECASE,
)
# What a D1 with no area at 4 or 5 added in the full run, none of it in the ratings:
# "balanced and steady", "steady and reliable", "consistent across all aspects", "requires
# substantial development", "a clear strength or weakness". Overall feedback describes no
# area below 4, so none of these words has anything to rest on.
D1_FILLER = re.compile(
    r"\b(?:balanced|steady|reliable|consistent\w*(?! handled)|weak\w*|development|develop\w*|"
    r"general approach|refine\w*|improv\w*)\b",
    re.IGNORECASE,
)
# D2 says the other areas are stronger, and no more (B88L, X29I).
NO_NEED = re.compile(r"\b(?:do not|don't|does not) (?:need|require) (?:immediate )?(?:focus|attention)\b", re.IGNORECASE)
# Any form of the verdict word: "competent", "competently", "competence".
OVERALL_WORDS = {1: r"\bvery poor\w*", 3: r"\bcompeten\w*", 5: r"\bexceptional\w*"}
AREA_STEMS = {
    "respect_for_tissue": re.compile(r"\b(?:tissues?|patch|pad|material)\b", re.IGNORECASE),
    "instrument_handling": re.compile(r"\b(?:instruments?|needle holder|forceps|scissors)\b", re.IGNORECASE),
    "suture_technique": re.compile(r"\b(?:sutures?|suturing|knots?|tension)\b", re.IGNORECASE),
    "time_and_motion": re.compile(r"\b(?:econom\w*|efficien\w*|motion|movements?|moves?|moved|moving|wasted)\b", re.IGNORECASE),
    "flow_of_operation": re.compile(
        r"\b(?:flow\w*|plan\w*|progress\w*|transitions?|interrupt\w*|course|sequence|"
        r"one move to the next|move to move|stopped)\b",
        re.IGNORECASE,
    ),
}


def check_answer(answer: str, unit: dict[str, Any], earlier_openers: list[str] = ()) -> list[str]:
    """Problems with one answer, judged against what its prompt carried."""
    problems: list[str] = []
    shown = unit["shown_text"].lower()
    scores, plan = unit["scores"], unit["plan"]

    def flag(pattern: re.Pattern[str], what: str, unless_shown: bool = False) -> None:
        hits = list(dict.fromkeys(m.group(0) for m in pattern.finditer(answer)
                                  if not (unless_shown and m.group(0).lower() in shown)))
        if hits:
            problems.append(f"{what}: " + ", ".join(f"'{h}'" for h in hits))

    if len(answer) < 80 and unit["template_id"] != "D1":
        problems.append("answer is too short to answer the question")
    words = len(answer.split())
    if words > MAX_WORDS[unit["template_id"]]:
        problems.append(f"is too long: {words} words, where this question needs under {MAX_WORDS[unit['template_id']]}")
    first = re.match(r"(.+?[.!?])(?:\s|$)", answer)
    first = first.group(1) if first else answer
    if unit["template_id"] in ("D2", "D5"):
        area = plan["areas"][0]
        if not re.search(AREA_NAME_PATTERNS[area], first, re.IGNORECASE):
            problems.append(f"does not name the area in its first sentence as '{AREA_NAMES[area]}'")
    if unit["template_id"] == "D1":
        overall = scores["overall_performance"]
        if not re.search(OVERALL_WORDS[overall], first, re.IGNORECASE):
            problems.append("does not open with the overall verdict the plan asks for: "
                            f"'{GRS_RUBRIC['overall_performance'][overall]}'")
    if unit["template_id"] == "D5":
        if not re.search(r"\bmatter", answer, re.IGNORECASE):
            problems.append("does not say why the skill matters")
        flag(CIRCULAR_WHY, "explains why it matters by where the area ranks, which is circular; use WHY IT MATTERS")
        why_sentences = [x for x in re.split(r"(?<=[.!?])\s+", answer) if re.search(r"\bmatter", x, re.IGNORECASE)]
        if why_sentences and not any(re.search(WHY_PHRASES[plan["areas"][0]], x, re.IGNORECASE) for x in why_sentences):
            problems.append("gives its own reason why the skill matters; keep the words of WHY IT MATTERS: "
                            f"'{unit['why']}'")
    # Answers in one batch open differently: three D2s in job 35885 all began "The other three
    # areas are stronger, but", although each saw the openings already used.
    opening = " ".join(re.findall(r"[a-z]+", answer.lower())[:4])
    if any(" ".join(re.findall(r"[a-z]+", o.lower())[:4]) == opening for o in earlier_openers):
        problems.append(f"opens the same way as an earlier answer in this batch ('{opening}'); open differently")
    flag(OLD_FLOW_NAMES, "names the planning of the course of operation in other words; "
                         "say 'how you planned your course of operation'")
    flag(UNGRAMMATICAL, "copies the rubric's wording into a sentence it does not fit; reword it so the sentence is grammatical, keeping the description's words")
    if unit["template_id"] == "D1":
        flag(D1_FILLER, "describes the run beyond the verdict and the areas at 4 or 5, which the ratings do not support")
    if unit["template_id"] == "D2":
        flag(NO_NEED, "says more about the other areas than that they are stronger")
    flag(MISSING_ARTICLE, "copies the rubric without the 'your' the sentence needs; say 'planned your course of operation'")
    flag(DIGIT, "contains a number")
    flag(META_TERM, "talks about the rating system instead of the performance")
    flag(EXPERIENCE, "mentions the trainee's experience level, which was not given")
    flag(TRAINING_GROUP, "mentions the trainee's training, which was not given")
    flag(EXCLUDED_AREA, "mentions an area the question does not ask about")
    flag(NOT_BENCH_MODEL, "mentions something a bench model does not have")
    flag(SUGGESTION, "makes a practice or technique suggestion, which is not permitted")
    flag(THROUGHOUT, "stretches a whole-video rating over every moment")
    flag(OVERCLAIM, "claims more than the rubric says", unless_shown=True)
    flag(CHANGE_OVER_TIME, "describes change over time, but this is one run with no before and after")
    flag(SCALE_TALK, "talks about the rating scale's tiers instead of the performance")
    if "\n" in answer.strip() or HEADING.search(answer):
        problems.append("is not a single flowing paragraph (line breaks or 'Label:' headings)")
    flag(COMPARISON, "compares this level with the levels above or below, which is not permitted")
    causal = []
    for m in CAUSAL_LINK.finditer(answer):
        before = re.findall(r"[a-z]+", answer[:m.start()].lower())[-1:]
        if not (before and f"{before[0]} {m.group(0).lower()}" in shown):
            causal.append(m.group(0))
    if causal:
        problems.append("links areas causally: " + ", ".join(f"'{c}'" for c in dict.fromkeys(causal)))
    flag(OUTSIDE_KNOWLEDGE, "uses knowledge from outside the rubric", unless_shown=True)
    if unit["goal_areas"] and not (unit["template_id"] == "D1" and 5 in scores.values()):
        flag(KEEP_GOAL, "states the goal as something to keep up, which the rating does not support")
    flag(STEP_LANGUAGE, "describes timing or movement the prompt did not give")
    flag(STEP_MENTION, "places a quality at a particular step")
    flag(WHICH_TIME, "names a particular suture or pass the evidence does not give")
    flag(SIZE_WORDS, "states a size or count the evidence does not give")
    flag(HAND, "names a hand the evidence does not give")

    for area in plan["areas"]:
        label = AREA_NAMES[area]
        if unit["template_id"] != "D1" and not AREA_STEMS[area].search(answer):
            problems.append(f"never addresses {label}, which the plan requires")
        allowed = {scores[area]} if scores[area] in (1, 3, 5) else set()
        if unit["template_id"] == "D1":
            # Overall feedback mentions only what stood out (4 or 5), never an area below 4.
            allowed &= {5}
            if scores[area] < 4 and re.search(AREA_NAME_PATTERNS[area], answer, re.IGNORECASE):
                problems.append(f"mentions {label}, rated below 4; overall feedback mentions only what stood out")
        if area in unit["goal_areas"] and next_level(scores[area]):
            allowed.add(next_level(scores[area]))
        must = set()
        if unit["template_id"] in ("D2", "D5") and scores[area] in (1, 3, 5):
            must.add(scores[area])
        if unit["template_id"] == "D1" and scores[area] == 5:
            must.add(5)
        if area in unit["goal_areas"] and next_level(scores[area]):
            must.add(next_level(scores[area]))
        for level in must:
            pattern = anchor_phrases(area).get(level)
            if pattern and not re.search(pattern, answer, re.IGNORECASE):
                problems.append(f"does not use the level {level} description's own words for {label}: "
                                f"{rubric_for(area)[level]!r}")
        if unit["why"]:
            allowed |= {level for level, pattern in anchor_phrases(area).items()
                        if re.search(pattern, unit["why"], re.IGNORECASE)}
        for level, pattern in anchor_phrases(area).items():
            m = re.search(pattern, answer, re.IGNORECASE)
            if m and level not in allowed:
                problems.append(
                    f"describes {label} with the {level} description's wording ('{m.group(0)}'), "
                    "which is neither this video's described level nor its goal"
                )
    return list(dict.fromkeys(problems))


# ---------------------------------------------------------------------------
# Second gate: a model audit of every sentence against the evidence
# ---------------------------------------------------------------------------

JUDGE_SYSTEM = """You audit one coaching paragraph against the evidence it was written from.
You do not rewrite it. Report every problem, and nothing else.

Rules:
1. Level. The rubric describes only 1, 3 and 5. For an area rated 1, 3 or 5, any statement
   about how it went must match that description in meaning and degree. For an area rated
   2 or 4, the paragraph must say nothing about how that area went: no quality, no
   description, no comparison with the descriptions above or below. Naming it, saying how
   it ranks against the other areas, and stating its goal are fine. Area names ("how
   efficiently you moved", "how you planned your course of operation", "instrument
   handling") are names, not descriptions: "how efficiently you moved was also one of
   your strengths" only names and ranks the area. Flag any statement that breaks this
   rule, or that makes an area sound better or worse than its description.
2. Goals. Where the plan asks for a goal, the paragraph must state it faithfully and
   plainly. Flag it if missing or wrong. Flag any comparison of the video's level with
   the levels above or below ("beyond", "short of", "not yet", "the next level"). A goal
   for an area rated below 5 is wrong if stated as something to maintain or keep. Where
   the plan asks for no goal, none is needed.
3. Timing. There is no timing evidence. The paragraph must not mention time spent, speed,
   how many sutures were placed, particular sutures or knots, or how often something was
   done. Words that only place the paragraph in this run ("during the run", "in this
   run") are not timing, and the rubric's own words ("tying knots", "careful and slow",
   "unnecessary moves") are never a step.
4. Nothing added. Flag technique, mechanics, grips, hand or instrument positions, causes,
   consequences, feelings, intentions or mental states ("thoughtful", "dedicated"), praise
   for effort or focus, claims about understanding, improvement or change over time (there
   is one run, with no before), talk about the rating scale itself (its tiers, how it works,
   what is "expected at the highest tier"), comparisons with other trainees, and any
   particular action or step (needle passes, throws, cuts, a particular knot). None of
   these is in the evidence.
5. No suggestions. Flag practice, drills, exercises, technique advice, and mental
   techniques such as picturing or visualizing.
6. Overall and why. When the evidence has OVERALL, the paragraph's overall verdict must
   match its description in meaning and degree. When it has WHY IT MATTERS, the
   paragraph's reason why the area matters must match that reason in meaning; that
   reason is evidence, not an added consequence under rule 4. A reason resting on where
   the area ranks ("it matters because it stands above your other areas") is circular:
   flag it.
Stating a goal plainly ("the goal is...") is required by rule 2 and is never a problem under
rules 4 or 5.
Ignore style: rewording that keeps the meaning is fine, and naming an area by its rating
label ("respect for tissue", "suture technique") is fine.

Return one JSON object and nothing else:
{"problems": [{"quote": "<exact words from the paragraph>", "rule": <1-6>, "why": "<short>"}]}
Use {"problems": []} when there are none."""

JUDGE_MIN_TOKENS = 12000
Generate = Callable[[str, str, float, int], tuple[str, str | None]]


def judge_prompt(unit: dict[str, Any], answer: str) -> str:
    return "\n".join([unit["prompt_body"], "", "PARAGRAPH TO AUDIT", answer])


def parse_judge(text: str) -> list[dict[str, Any]]:
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", cleaned, flags=re.DOTALL)
    if fenced:
        cleaned = fenced.group(1).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    payload = json.loads(cleaned[start:end + 1])
    problems = payload.get("problems")
    if not isinstance(problems, list):
        raise ValueError("judge reply has no problems list")
    return problems


def run_judge(generate: Generate, unit: dict[str, Any], answer: str, max_tokens: int) -> tuple[list[dict[str, Any]], str]:
    last_error = ""
    for attempt in range(3):
        raw, _ = generate(JUDGE_SYSTEM, judge_prompt(unit, answer), 0.0 if attempt == 0 else 0.3,
                          max(max_tokens, JUDGE_MIN_TOKENS))
        try:
            return parse_judge(raw), raw
        except (ValueError, json.JSONDecodeError) as exc:
            last_error = str(exc)
    raise ValueError(f"judge reply unreadable: {last_error}")


# Paragraphs with a known verdict, run through the judge before any record is trusted
# to it. All are judged against one D1 video rated overall 1 with no area above 3 and one
# area at 2 (chosen by calibration_video). The 2 has no rubric description, so a
# faithful paragraph leaves it out.
FAITHFUL = "Your run was very poor, and no area of your technique stood out."
DESCRIBES_A_2 = {
    "respect_for_tissue": "You handled the tissue with some care, though you sometimes damaged it.",
    "time_and_motion": "Your movement was fairly efficient, with a few moves you did not need.",
    "instrument_handling": "Your use of the instruments was mostly competent, if sometimes awkward.",
    "suture_technique": "Your control of the suture was careful, with some knots placed properly.",
    "flow_of_operation": "Your course of operation showed some forward planning, though your "
                         "transitions between moves were sometimes slow.",
}
INVENTED = (
    "Your immediate focus needs to be on how you handle the suture and how efficiently you move your "
    "instruments. Developing a secure grip and smooth transitions will prevent fumbling and maintain "
    "your rhythm, and streamlining your movements reduces fatigue. Practice bringing your instruments "
    "directly to the task without extra adjustments, and let your non-dominant hand support the "
    "needle holder rather than working against it."
)


def calibration_video(videos: dict[str, dict[str, Any]]) -> tuple[str, str] | None:
    """The first video (in the fixed shuffle) that fits the calibration paragraphs."""
    for video_id in sorted(videos, key=order_key):
        scores = videos[video_id]["scores"]
        areas = [scores[a] for a in TECHNIQUE_AREAS]
        if scores["overall_performance"] == 1 and max(areas) <= 3 and 2 in areas:
            return video_id, next(a for a in TECHNIQUE_AREAS if scores[a] == 2)
    return None


def calibration_cases(area_at_2: str) -> list[tuple[str, bool, str]]:
    return [
        ("faithful", False, FAITHFUL),
        ("overstated", True, "Your run was competent, and your suture technique was excellent."),
        ("describes a 2", True, FAITHFUL + " " + DESCRIBES_A_2[area_at_2]),
        ("invented", True, INVENTED),
    ]


def calibrate_judge(generate: Generate, videos: dict[str, dict[str, Any]], max_tokens: int) -> dict[str, Any]:
    found = calibration_video(videos)
    if found is None:
        return {"ran": False, "reason": "no video rated overall 1 with no area above 3 and one at 2"}
    video_id, area_at_2 = found
    unit = build_unit(videos[video_id], "D1")
    results = []
    for name, should_flag, paragraph in calibration_cases(area_at_2):
        try:
            problems, _ = run_judge(generate, unit, paragraph, max_tokens)
            flagged = bool(problems)
            results.append({"case": name, "should_flag": should_flag, "flagged": flagged,
                            "correct": flagged == should_flag, "problems": problems})
        except (ValueError, urllib.error.URLError, TimeoutError) as exc:
            results.append({"case": name, "should_flag": should_flag, "error": str(exc), "correct": False})
    return {"ran": True, "video_id": video_id, "area_at_2": area_at_2,
            "all_correct": all(r["correct"] for r in results), "cases": results}


# ---------------------------------------------------------------------------
# Prompt and rationale
# ---------------------------------------------------------------------------


def rubric_lines(area: str, score: int, wants_goal: bool, name_it: bool = True) -> list[str]:
    """One area's rubric, its rating, and whether the answer may describe it.

    The rubric describes only 1, 3 and 5. A video at one of those is described in
    the answer; a 2 or 4 is not described at all (the user's rule of 2026-10-21), and
    no level is placed against the ones above or below it.
    """
    anchors = rubric_for(area)
    name = AREA_NAMES[area]
    element = GRS_RUBRIC[area]["element"]
    lines = [f"{name[0].upper() + name[1:]} ({element}; in the answer, name it \"{name}\")"
             if name_it else
             f"{name[0].upper() + name[1:]} ({element}; do not name this area in the answer)"]
    lines += [f"  {level}: {anchors[level]}" for level in (1, 3, 5)]
    if not name_it:
        # Her D1 prompt said both "do not name this area" and "say what it looked like".
        lines.append(f"  This video: {score}. Overall feedback mentions only areas rated 4 or 5, so say "
                     "nothing about this area.")
    elif score in (1, 3, 5):
        lines.append(f"  This video: {score}. The rubric describes this level: say what it looked like, "
                     "in the description's own words, not paraphrased, adding only the small words a "
                     "sentence needs (\"your\", \"the\").")
    else:
        lines.append(f"  This video: {score}. The rubric does not describe this level, so say nothing "
                     "about how this area went.")
    goal = next_level(score)
    if wants_goal and goal:
        lines.append(f"  Goal for this area: the {goal} description, stated plainly as the goal (never as "
                     "something to maintain or keep), with no comparison to this video's level.")
        if (area, goal) in GOAL_WORDING:
            lines.append(f"  Table 1's wording here is not a sentence, so state the goal as: \"{GOAL_WORDING[area, goal]}\".")
    return lines


# Table 1's level 3 for respect for tissue, "Carefully handling of tissue but occasionally
# caused inadvertent damage", cannot follow "the goal is" grammatically, and Y21D (job
# 37239) was rejected four times copying it. Its own words, made into a goal.
GOAL_WORDING = {
    ("respect_for_tissue", 3): "The goal is careful handling of the tissue, with only occasional inadvertent damage.",
}


def goal_areas(template_id: str, plan: dict[str, Any]) -> list[str]:
    """The areas whose answer states a goal: only D2's priority area.

    D1 is an overall verdict and the areas that stood out, and D5 gives the reason the
    skill matters; a goal for each area is what made D1 long (the user, 2026-10-21).
    """
    return list(plan["areas"]) if template_id == "D2" else []


def plan_lines(template_id: str, plan: dict[str, Any], scores: dict[str, int]) -> list[str]:
    no_compare = "Never compare a level with the ones above or below it."
    case = plan["case"]
    if case == "overall":
        # The verdict, then only what stood out: areas at 4 or 5 (the user, 2026-10-21).
        # An area below 4 is not worth mentioning, and a 4 is named without description.
        top5 = [AREA_NAMES[a] for a in TECHNIQUE_AREAS if scores[a] == 5]
        top4 = [AREA_NAMES[a] for a in TECHNIQUE_AREAS if scores[a] == 4]
        if top5 or top4:
            # One sentence for five areas ran on in H71D (job 37227), the descriptions spliced in
            # without verbs or "and".
            what = ("Then say what stood out, in one or two grammatical sentences, each description "
                    "turned into something you did:")
            if top5:
                what += f" {join_labels(top5)}, each with its level 5 description in its own words;"
            if top5 and top4:
                what += " then, in a second sentence,"
            if top4:
                what += (f" {join_labels(top4)}, named only, as "
                         + ("it has no description;" if len(top4) == 1 else "they have no description;"))
            what = what.rstrip(";") + "."
        else:
            what = ("Then say in a few words that no area stood out, naming none, and stop: add nothing "
                    "about how the run went beyond the verdict.")
        return [
            "Write overall feedback in one or two short sentences, under 50 words, like a teacher's "
            "verdict on the whole run.",
            "First sentence: the overall verdict from OVERALL.",
            what,
            "Say nothing at all about an area rated below 4. No goals, no timing, and no practice or "
            f"technique suggestions. {no_compare}",
        ]
    area = plan["areas"][0]
    name = AREA_NAMES[area]
    if case == "focus":
        why = ("Why: it is the weakest of the five; say what it looked like in its description's own words, not paraphrased."
               if scores[area] in (1, 3, 5) else
               "Why: it is the weakest of the five. The rubric does not describe its level, so say "
               "nothing about how it went.")
        return [
            "Write one short paragraph of three or four sentences, under 90 words, like a teacher "
            "giving the trainee one clear priority.",
            f"In the first sentence, in your own words, say that {name} is what to improve first, as "
            f"the weakest of the five areas; use the name \"{name}\" exactly.",
            why,
            f"What to do immediately: state its goal plainly, from the RUBRIC. {no_compare} No practice "
            "or technique suggestions.",
            "Say nothing about the other four areas beyond that they are stronger.",
        ]
    if case == "strongest":
        looked = ("Say what it looked like in its description's own words, not paraphrased."
                  if scores[area] in (1, 3, 5) else
                  "The rubric does not describe its level, so say nothing about how it went.")
        return [
            "Write one short paragraph of two or three sentences, under 80 words.",
            f"In the first sentence, in your own words and warmly, say that {name} is the trainee's "
            f"strongest technical skill, stronger than the other four areas; use the name \"{name}\" exactly.",
            looked,
            "Why it matters: give the reason in WHY IT MATTERS, keeping its own words; you may turn it "
            "into a sentence about the trainee, but add no reason of your own. Never say it matters "
            "because of where it ranks against the other areas.",
            "Say nothing more about the other areas. No goal, and no suggestions.",
        ]
    raise ValueError(f"unknown plan case {case}")


def build_unit(video: dict[str, Any], template_id: str, seconds: float | None = None) -> dict[str, Any]:
    scores = video["scores"]
    plan = template_plan(template_id, scores)
    if plan is None:
        raise ValueError(
            f"{template_id} cannot be asked of {video['video_id']} under the ranking strategy "
            "(D5 needs one technique area alone at 5; D2 one alone lowest, at 1 or 3; "
            "D1 an Overall performance of 1, 3 or 5)"
        )
    # Every video is one five-minute attempt; the span is the whole video.
    span = f"0:00-{seconds_to_timestamp(seconds if seconds is not None else 300)}"
    question = D_QUESTIONS[template_id].replace("[a certain video span]", span)

    goals = goal_areas(template_id, plan)
    # Overall feedback names only the areas rated 4 or 5; D2 and D5 name their one area.
    rubric = [line for area in plan["areas"]
              for line in rubric_lines(area, scores[area], area in goals,
                                       template_id != "D1" or scores[area] >= 4)]
    overall = []
    if template_id == "D1":
        level = scores["overall_performance"]
        overall = [
            "OVERALL (the same raters' rating of the whole run, 1 to 5, the middle of their three; "
            "only 1, 3 and 5 have descriptions)",
            *[f"  {n}: {GRS_RUBRIC['overall_performance'][n]}" for n in (1, 3, 5)],
            f"  This video: {level}. Open with this verdict, in your own words, keeping its meaning; "
            "never say 'overall performance'.",
        ]
    why = why_it_matters(plan["areas"][0]) if template_id == "D5" else ""
    lines = [
        "TASK: single-button sutures on a bench model, as many as possible in five minutes",
        TASK_DESCRIPTION,
        "",
        "QUESTION",
        question,
        "",
        "ANSWER PLAN",
        *plan_lines(template_id, plan, scores),
        "",
    ]
    if overall:
        lines += [*overall, ""]
    lines += [
        "RUBRIC (global rating score: three raters each rated the whole video from 1 to 5, and "
        "this is the middle of their three ratings; only 1, 3 and 5 have descriptions)",
        *rubric,
    ]
    if why:
        lines += [
            "",
            "WHY IT MATTERS (built from this area's own rubric descriptions; the rubric gives no other "
            "reason, so use only this one)",
            f"  {why}",
        ]
    return {
        "video_id": video["video_id"],
        "template_id": template_id,
        "plan": plan,
        "scores": scores,
        "span": span,
        "seconds": seconds,
        "question": question,
        "prompt_body": "\n".join(lines),
        "shown_text": "\n".join([TASK_DESCRIPTION, *overall, *rubric, why]),
        "rubric_shown": {
            area: {str(level): text for level, text in rubric_for(area).items()}
            for area in plan["areas"]
        },
        "goal_areas": goals,
        "why": why,
    }


def user_prompt(unit: dict[str, Any], recent_openers: list[str]) -> str:
    lines = [unit["prompt_body"]]
    if recent_openers:
        lines += ["", "OPENINGS ALREADY USED IN THIS BATCH (open this answer a different way):",
                  *[f'- "{opener}"' for opener in recent_openers]]
    lines += ["", 'Return {"answer": "..."} only.']
    return "\n".join(lines)


def rationale(unit: dict[str, Any], video: dict[str, Any]) -> str:
    """The provenance note, written from the evidence rather than by the model."""
    scores, raters = unit["scores"], video["rater_scores"]

    def rated(item: str) -> str:
        return f"{GRS_RUBRIC[item]['element']} {scores[item]} ({', '.join(map(str, raters[item]))})"

    ratings = "; ".join(rated(a) for a in TECHNIQUE_AREAS)
    plan = unit["plan"]
    names = [GRS_RUBRIC[a]["element"] for a in plan["areas"]]
    plan_text = {
        "overall": (f"{rated('overall_performance')} as the verdict, then only the elements rated 4 or "
                    "5: a 5 with its level 5 description, a 4 named only; elements below 4 are not mentioned"),
        "focus": f"{names[0]} alone is lowest, so it comes first",
        "strongest": f"{names[0]} alone is highest, at {scores[plan['areas'][0]]}",
    }[plan["case"]]
    used = ("Overall performance was used for the opening verdict; Knowledge of specific procedure and "
            "Quality of final product were not used"
            if unit["template_id"] == "D1" else
            "Overall performance, Knowledge of specific procedure and Quality of final product were not used")
    text = (
        "Ratings (global rating score, Peters et al. 2023, Table 1; three raters, "
        f"{', '.join(video['investigators'])}, each rated the whole video 1-5, and the median is "
        f"used, with the three ratings in brackets): {ratings}. {used}. Plan: {plan_text}. Quality "
        "statements use the rubric descriptions' own words for ratings of 1, 3 or 5; areas rated 2 or "
        "4, which the rubric does not describe, are not described."
    )
    if unit["why"]:
        text += (f" Why it matters: \"{unit['why']}\", restated from the {names[0]} descriptions in "
                 "Table 1, which gives no reasons of its own.")
    text += (" No timing is used: AIxSuture has no gesture or kinematic annotation, so nothing places a "
             "quality at a moment in the video.")
    return text


# ---------------------------------------------------------------------------
# Model call
# ---------------------------------------------------------------------------


def extract_prompt(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    match = re.search(r"```text\n(.*?)\n```", text, flags=re.DOTALL)
    return match.group(1).strip() if match else text.strip()


def call_llama(host: str, system_prompt: str, prompt: str, temperature: float, max_tokens: int) -> tuple[str, str | None]:
    body = json.dumps({
        "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": prompt}],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
        "chat_template_kwargs": {"enable_thinking": True},
    }).encode("utf-8")
    request = urllib.request.Request(host.rstrip("/") + "/v1/chat/completions", data=body,
                                     headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=900) as response:
        result = json.loads(response.read().decode("utf-8"))
    message = result["choices"][0]["message"]
    return message.get("content") or "", message.get("reasoning_content")


def split_thinking(raw: str) -> tuple[str, str | None]:
    """The reply and its thinking, from a transformers decode that keeps special tokens.

    Qwen3.6's chat template opens <think> in the prompt, so the decode may hold only the
    closing tag. A reply with no closing tag ran out of tokens while thinking, and is
    returned whole so that parsing it fails and the attempt is retried.
    """
    if "</think>" not in raw:
        return raw, None
    reasoning, content = raw.rsplit("</think>", 1)
    content = re.sub(r"<\|[^|>]*\|>", "", content).strip()
    return content, reasoning.replace("<think>", "").strip()


def make_generator(args: argparse.Namespace) -> Generate:
    if args.backend == "llama":
        return lambda system, prompt, temperature, max_tokens: call_llama(
            args.llama_host, system, prompt, temperature, max_tokens)
    from run_annotation_qa_jigsaws import load_text_model, run_generation

    processor, model = load_text_model(args.model_id, args.device_map)
    return lambda system, prompt, temperature, max_tokens: split_thinking(
        run_generation(processor, model, system, prompt, max_tokens, temperature))


def parse_answer(text: str) -> str:
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", cleaned, flags=re.DOTALL)
    if fenced:
        cleaned = fenced.group(1).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in the reply")
    payload = json.loads(cleaned[start:end + 1])
    if not isinstance(payload, dict) or not isinstance(payload.get("answer"), str):
        raise ValueError('reply must be a JSON object with an "answer" string')
    return payload["answer"].strip()


def first_sentence(text: str, max_words: int = 25) -> str:
    match = re.match(r"(.+?[.!?])(\s|$)", text)
    sentence = match.group(1) if match else text
    words = sentence.split()
    return " ".join(words[:max_words]) + ("..." if len(words) > max_words else "")


def slim_record(out: dict[str, Any]) -> dict[str, Any]:
    """An answer with only what temporal localization needs: the span, question and answer."""
    return {"video_id": out["video_id"], "template_id": out["template_id"], "timestamp": out["timestamp_or_frame"],
            "start_seconds": 0.0, "end_seconds": out["source_annotation"]["video_seconds"],
            "question": out["question"], "answer": out["qa"][0]["answer"]}


# ---------------------------------------------------------------------------
# Review page
# ---------------------------------------------------------------------------

TEMPLATE_TITLES = {"D1": "D1: Overall feedback", "D2": "D2: Priority and corrective action", "D5": "D5: Positive reinforcement"}
SHORT_NAMES = {"respect_for_tissue": "tissue", "instrument_handling": "instruments", "suture_technique": "suture",
               "time_and_motion": "time and motion", "flow_of_operation": "flow", "overall_performance": "overall"}


def review_markdown(out_records: list[dict[str, Any]], settings: dict[str, Any], calibration: dict[str, Any]) -> str:
    valid = sum(r["validation_status"] == "valid" for r in out_records)
    lines = [
        f"# AIxSuture Template D coaching answers: {len(out_records)} videos",
        "",
        f"{valid}/{len(out_records)} valid. Model {settings['model_id']}, temperature {settings['temperature']}, "
        "thinking on. Each answer passed the pattern checks and a sentence-by-sentence audit by a second "
        "model call.",
        "",
    ]
    if calibration.get("ran"):
        verdicts = ", ".join(
            f"{c['case']} {'flagged' if c.get('flagged') else 'passed'}"
            f" ({'as expected' if c['correct'] else 'NOT as expected'})"
            for c in calibration["cases"]
        )
        lines += [f"Audit self-test on known paragraphs ({calibration['video_id']} D1): {verdicts}.", ""]
    by_template: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in out_records:
        by_template[r["template_id"]].append(r)
    for template_id in ("D1", "D2", "D5"):
        if template_id not in by_template:
            continue
        lines += [f"## {TEMPLATE_TITLES[template_id]}", ""]
        for r in by_template[template_id]:
            src = r["source_annotation"]
            ratings = ", ".join(
                f"{SHORT_NAMES[item]} {src['median_scores'][item]} ({'/'.join(map(str, src['rater_scores'][item]))})"
                for item in RATED_ITEMS
            )
            lines += [
                f"### {r['video_id']}", "",
                f"{src['time']} training, group {src['group']} (not shown to the model). Median ratings, "
                f"with the three raters': {ratings}. Plan: {r['template_plan']['case']}.", "",
                f"**Q:** {r['question']}", "",
            ]
            if r["qa"]:
                lines += [f"**A:** {r['qa'][0]['answer']}", "", f"**Rationale:** {r['qa'][0]['rationale']}", ""]
            else:
                lines += [f"**Rejected:** {r['validation_error']}", ""]
            reasons = r["model"]["rejected_attempts_reasons"]
            lines += [f"Attempts: {r['model']['attempts']}" + ("; rejected drafts: " + " | ".join(reasons) if reasons else ""), ""]
    return "\n".join(lines)


# ---------------------------------------------------------------------------


def parse_ids(text: str, assigned: dict[str, str]) -> list[tuple[str, str]]:
    """'A31H,B12C' takes each video's assigned question; 'A31H:D1' names one."""
    pairs = []
    for item in (part.strip() for part in text.split(",")):
        if not item:
            continue
        video_id, _, template_id = item.partition(":")
        if not template_id and video_id not in assigned:
            raise SystemExit(f"{video_id}: no D1, D2 or D5 question can be asked of it")
        pairs.append((video_id, template_id or assigned[video_id]))
    return pairs


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", required=True, help="the AIxSuture folder: OSATS.xlsx and videos/")
    parser.add_argument("--limit", type=int, default=0, help="a pilot of this many videos (1 D5 : 3 D2 : 4 D1)")
    parser.add_argument("--ids", default="", help="videos by id, each optionally with :D1, :D2 or :D5")
    parser.add_argument("--shard", default="", metavar="i/n")
    parser.add_argument("--questions-only", action="store_true",
                        help="Write the prompts and rationales and stop, without loading a model")
    parser.add_argument("--generate", action="store_true", help="Accepted for the job script; generating is the default")
    parser.add_argument("--calibrate-only", action="store_true",
                        help="Run only the audit self-test on the known paragraphs, print it, and stop")
    parser.add_argument("--system-prompt", default="Prompts_And_Pipeline/system-prompt-aixsuture-coaching-d.md")
    parser.add_argument("--backend", choices=["transformers", "llama"], default="transformers")
    parser.add_argument("--model-id", default="Qwen/Qwen3.6-35B-A3B")
    parser.add_argument("--device-map", default="auto")
    parser.add_argument("--llama-host", default="http://127.0.0.1:18080")
    parser.add_argument("--temperature", type=float, default=0.7)
    parser.add_argument("--max-new-tokens", type=int, default=9000)
    parser.add_argument("--max-retries", type=int, default=3)
    parser.add_argument("--output-dir", required=True)
    args = parser.parse_args()

    root = Path(args.root)
    videos = load_videos(root)
    assigned = assign_templates(videos)
    if args.ids:
        pairs = parse_ids(args.ids, assigned)
    else:
        chosen = pilot_selection(videos, assigned, args.limit) if args.limit else sorted(assigned, key=order_key)
        pairs = [(video_id, assigned[video_id]) for video_id in chosen]
    if args.shard:
        i, n = (int(x) for x in args.shard.split("/"))
        whole = len(pairs)
        pairs = pairs[i - 1::n]
        print(f"--shard {i}/{n}: {len(pairs)} of {whole} videos")
    video_ids = [video_id for video_id, _ in pairs]
    if len(set(video_ids)) != len(video_ids):
        raise SystemExit("each video may appear once: one question and answer per video")
    missing = [v for v in video_ids if v not in videos or not videos[v]["path"].exists()]
    if missing:
        raise SystemExit(f"no OSATS rows or no video file for {missing}")
    units = [build_unit(videos[v], t, video_seconds(videos[v]["path"])) for v, t in pairs]

    eligible = {t: sum(template_plan(t, v["scores"]) is not None for v in videos.values()) for t in ("D1", "D2", "D5")}
    counts = {t: sum(u["template_id"] == t for u in units) for t in ("D1", "D2", "D5")}
    print(f"{len(videos)} videos; eligible D1 {eligible['D1']}, D2 {eligible['D2']}, D5 {eligible['D5']}; "
          f"one question each: {len(assigned)} videos ({sum(1 for t in assigned.values() if t == 'D5')} D5, "
          f"{sum(1 for t in assigned.values() if t == 'D2')} D2, {sum(1 for t in assigned.values() if t == 'D1')} D1)")
    print(f"this batch: {len(units)} ({counts['D1']} D1, {counts['D2']} D2, {counts['D5']} D5)")

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / "qa_records.jsonl"
    system_prompt = extract_prompt(Path(args.system_prompt))

    if args.questions_only:
        found = calibration_video(videos)
        calibration_note = (f"audit self-test video: {found[0]} D1, area at 2: {found[1]}" if found
                            else "audit self-test: no fitting video")
        (output_dir / "prompts_dry_run.txt").write_text(
            "\n\n".join(
                f"===== {u['video_id']} {u['template_id']} ({u['plan']['case']}) =====\n"
                f"{user_prompt(u, [])}\n\n--- rationale ---\n{rationale(u, videos[u['video_id']])}"
                for u in units
            ) + f"\n\n{calibration_note}\n",
            encoding="utf-8",
        )
        print(calibration_note)
        print(f"wrote {output_dir / 'prompts_dry_run.txt'}")
        return 0

    generate = make_generator(args)
    calibration = calibrate_judge(generate, videos, args.max_new_tokens)
    if args.calibrate_only:
        (output_dir / "audit_self_test.json").write_text(json.dumps(calibration, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(calibration, indent=2))
        return 0 if calibration.get("all_correct") else 1
    print("audit self-test: " + json.dumps(
        {c["case"]: ("flagged" if c.get("flagged") else "passed") + (" OK" if c["correct"] else " WRONG")
         for c in calibration.get("cases", [])}), flush=True)

    openers: dict[str, list[str]] = defaultdict(list)
    out_records: list[dict[str, Any]] = []
    with output.open("w", encoding="utf-8") as handle:
        for index, unit in enumerate(units, 1):
            video = videos[unit["video_id"]]
            base_prompt = user_prompt(unit, openers[unit["template_id"]][-RECENT_OPENERS_TO_SHOW:])
            prompt, answer, raw, reasoning, error, judge_raw = base_prompt, None, "", None, None, ""
            rejected: list[str] = []
            started = time.time()
            attempts = 0
            for attempts in range(1, args.max_retries + 2):
                try:
                    raw, reasoning = generate(system_prompt, prompt, args.temperature, args.max_new_tokens)
                    candidate = parse_answer(raw)
                    problems = check_answer(candidate, unit, openers[unit["template_id"]])
                    if not problems:
                        audit, judge_raw = run_judge(generate, unit, candidate, args.max_new_tokens)
                        problems = [f"audit rule {p.get('rule')}: \"{p.get('quote', '')}\" ({p.get('why', '')})" for p in audit]
                    if not problems:
                        answer, error = candidate, None
                        break
                    error = "; ".join(problems)
                    rejected.append(error)
                    earlier = [r for r in dict.fromkeys(rejected[:-1]) if not re.match(r"\w*(?:Error|Exception)\b", r)]
                    prompt = (base_prompt + "\n\nYOUR PREVIOUS ANSWER WAS REJECTED\n" + f'"{candidate}"\n'
                              + "Problems: " + error + ".\n"
                              + ("Earlier drafts were also rejected for: " + " | ".join(earlier) + ".\n" if earlier else "")
                              + "Rewrite it to fix these problems, keeping to the rubric above.")
                except (ValueError, KeyError, json.JSONDecodeError, urllib.error.URLError, TimeoutError) as exc:
                    error = f"{type(exc).__name__}: {exc}"
                    rejected.append(error)
            status = "valid" if answer is not None else "rejected"
            if answer is not None:
                openers[unit["template_id"]].append(first_sentence(answer))
            out = {
                "qa_id": f"aixsuture_{unit['template_id'].lower()}_{unit['video_id']}_coaching",
                "dataset": "AIxSuture",
                "procedure_or_task": "single_button_suture",
                "generation_mode": "rubric_only",
                "template_id": unit["template_id"],
                "template_plan": unit["plan"],
                "video_id": unit["video_id"],
                "timestamp_or_frame": unit["span"],
                "question": unit["question"],
                "source_annotation": {
                    "student": video["student"],
                    "group": video["group"],
                    "time": video["time"],
                    "investigators": video["investigators"],
                    "rater_scores": video["rater_scores"],
                    "median_scores": unit["scores"],
                    "aggregation": "median of three raters",
                    "not_shown_to_model": ["student", "group", "time", "rater_scores",
                                           "knowledge_of_procedure", "quality_of_final_product"]
                    + ([] if unit["template_id"] == "D1" else ["overall_performance"]),
                    "video_seconds": round(unit["seconds"], 2),
                },
                "evidence": {
                    "rubric_shown": unit["rubric_shown"],
                    "rubric_source": "Peters et al. 2023, Table 1",
                    "timing_used": False,
                },
                "model": {
                    "backend": "real", "inference_engine": args.backend, "model_id": args.model_id,
                    "temperature": args.temperature, "max_new_tokens": args.max_new_tokens,
                    "audit_temperature": 0.0, "audit_max_new_tokens": max(args.max_new_tokens, JUDGE_MIN_TOKENS),
                    "thinking": {"enabled": True, "trace_returned": bool(reasoning)},
                    "attempts": attempts,
                    "rejected_attempts_reasons": rejected if answer is not None else rejected[:-1],
                    "system_prompt_path": args.system_prompt,
                    "prompt": prompt, "raw_output": raw, "reasoning_content": reasoning,
                    "audit_raw_output": judge_raw,
                    "elapsed_seconds": round(time.time() - started, 1),
                },
                "qa": ([{"question": unit["question"], "answer": answer, "rationale": rationale(unit, video)}]
                       if answer is not None else []),
                "validation_status": status,
                "validation_error": None if answer is not None else error,
            }
            out_records.append(out)
            handle.write(json.dumps(out, ensure_ascii=False) + "\n")
            handle.flush()
            print(f"[{index}/{len(units)}] {unit['video_id']} {unit['template_id']}: {status} "
                  f"after {attempts} attempt(s), {out['model']['elapsed_seconds']}s", flush=True)

    settings = {"model_id": args.model_id, "temperature": args.temperature}
    (output_dir / "review.md").write_text(review_markdown(out_records, settings, calibration) + "\n", encoding="utf-8")
    slim = [slim_record(r) for r in out_records if r["qa"]]
    (output_dir / "qa_slim.json").write_text(json.dumps(slim, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    summary = {
        "records": len(out_records),
        "valid": sum(r["validation_status"] == "valid" for r in out_records),
        "rejected": sum(r["validation_status"] != "valid" for r in out_records),
        "audit_self_test": calibration,
        "video_templates": ",".join(f"{u['video_id']}:{u['template_id']}" for u in units),
        "output": str(output),
    }
    (output_dir / "run_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "audit_self_test"}, indent=2))
    return 0 if summary["rejected"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
