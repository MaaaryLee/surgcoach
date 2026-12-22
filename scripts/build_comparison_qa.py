#!/usr/bin/env python3
"""Comparison questions over two videos of the same task (Yulu, December 2026).

  CMP1  Which of these two trainees shows better [skill area], and why?    JIGSAWS, AIxSuture
  CMP2  Which of these two executions demonstrates better technique, and why?   JIGSAWS, AIxSuture
  CMP3  Which of these two trainees made fewer mistakes?    JIGSAWS Suturing

Which video is better comes from the labels, never from the model:

  CMP1  the area's ratings are both described levels (1, 3 or 5) and differ by 2 or more.
  CMP2  one video is rated equal or higher on every skill area and overall performance (JIGSAWS
        also quality of final product) and clearly higher in total
        (JIGSAWS GRS total by 6+, AIxSuture technique total by 5+), so the scores never
        conflict; the answer describes the one area with the clearest described gap.
  CMP3  mistakes are counted by moment (one gesture with an error is one mistake, even when
        it carries two error types), using only the clear UVA-DSA types: needle orientation
        (the needle held at the wrong angle), multiple attempts and needle drop. "Out of
        view" happens in every trial, and the curvature labels are marked DRAFT by their
        authors, so neither is counted. Counts must differ by 2 or more.

Every pair is two different trainees (JIGSAWS surgeon letter, AIxSuture student) on the same
task. Which video is shown first is fixed by a hash, so "the first" is the better one about
half the time. JIGSAWS's better-rated trial is the shorter one 74% of the time (12-14), so
pairs are drawn alternately from better-is-shorter and better-is-longer; AIxSuture videos are
all 301-320 s and need no balancing. Each video is used at most twice per question type.

The model sees only which trainee is better and the rubric's words for each level (or, for
CMP3, the two counts). Scores, rater lists and mistake times go in the rationale, written
here from the labels (Yulu, 12-15).

Dry run, no model (writes the pairs, prompts and rationales):
  python3 scripts/build_comparison_qa.py --per-cell 6 --questions-only --output-dir out/ \\
      --jigsaws-root <JIGSAWS> --aix-root <AIxSuture> --label-root <Error_Labels> \\
      [--jigsaws-lengths FILE --aix-lengths FILE]     # "id seconds" lines, else read
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from aixsuture_reference import GRS_RUBRIC as AIX_RUBRIC  # noqa: E402
from error_labels import load_all  # noqa: E402
from jigsaws_paper_reference import FPS, GESTURES, rubric_for  # noqa: E402
from run_aixsuture_coaching_d import read_xlsx_rows  # noqa: E402

SHARED = "/data/shared/datasets/surgical_skill"
TASKS = ("Suturing", "Knot_Tying", "Needle_Passing")
TASK_WORDS = {"Suturing": "suturing", "Knot_Tying": "knot tying", "Needle_Passing": "needle passing",
              "AIxSuture": "open suturing"}

# Order of the six scores after the GRS total in meta_file_<task>.txt (JIGSAWS readme).
JIG_ITEMS = ["respect_for_tissue", "suture_needle_handling", "time_and_motion",
             "flow_of_operation", "overall_performance", "quality_of_final_product"]
JIG_AREAS = JIG_ITEMS[:4]
AIX_AREAS = ["respect_for_tissue", "instrument_handling", "suture_technique",
             "time_and_motion", "flow_of_operation"]
AIX_ITEMS = [*AIX_AREAS, "overall_performance"]
AREA_NAMES = {"respect_for_tissue": "tissue handling", "suture_needle_handling": "needle and suture handling",
              "instrument_handling": "instrument handling", "suture_technique": "suture technique",
              "time_and_motion": "time and motion", "flow_of_operation": "flow of operation"}
DESCRIBED = {1, 3, 5}
REUSE_CAP = 2

QUESTIONS = {
    "CMP1": "Which of these two trainees shows better {area}, and why?",
    "CMP2": "Which of these two executions demonstrates better technique, and why?",
    "CMP3": "Which of these two trainees made fewer mistakes?",
}
CLEAR_ERRORS = {"Needle Orientation": "held the needle at the wrong angle",
                "Multiple Attempts": "needed more than one attempt",
                "Needle Drop": "dropped the needle"}
# How the rationale names each gesture (Table 2's names, with articles added).
GESTURE_PHRASES = {
    "G1": "reaching for the needle with the right hand", "G2": "positioning the needle",
    "G3": "pushing the needle through the tissue", "G4": "passing the needle from the left hand to the right",
    "G5": "moving to the centre with the needle", "G6": "pulling the suture with the left hand",
    "G7": "pulling the suture with the right hand", "G8": "orienting the needle",
    "G9": "using the right hand to help tighten the suture", "G10": "loosening more suture",
    "G11": "dropping the suture and moving to the end points", "G12": "reaching for the needle with the left hand",
}
NUMBER_WORDS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
                "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen"]


def h(text: str) -> int:
    return int(hashlib.sha1(text.encode()).hexdigest(), 16)


def mmss(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 60}:{s % 60:02d}"


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

def read_lengths(path: str | None) -> dict[str, float]:
    if not path:
        return {}
    out = {}
    for line in open(path):
        parts = line.split()
        if len(parts) == 2:
            out[parts[0]] = float(parts[1])
    return out


def load_jigsaws(root: Path, lengths_file: str | None) -> dict[str, dict[str, Any]]:
    """Each trial's six GRS items, its surgeon, task, video path and length in seconds."""
    given = read_lengths(lengths_file)
    trials = {}
    for task in TASKS:
        for line in open(root / task / f"meta_file_{task}.txt"):
            parts = line.split()
            if len(parts) < 9:
                continue
            trial = parts[0]
            scores = dict(zip(JIG_ITEMS, map(int, parts[3:9])))
            if trial in given:
                frames = given[trial]
            else:
                kin = root / task / "kinematics" / "AllGestures" / f"{trial}.txt"
                frames = sum(1 for _ in open(kin)) if kin.exists() else None
            if frames is None:
                continue
            trials[trial] = {
                "id": trial, "task": task, "subject": trial.rsplit("_", 1)[1][0],
                "skill_level": parts[1], "grs": int(parts[2]), "scores": scores,
                "seconds": frames / FPS,
                "path": f"{SHARED}/JIGSAWS/{task}/video/{trial}_capture1.avi",
            }
    return trials


def load_aix(root: Path, lengths_file: str | None) -> dict[str, dict[str, Any]]:
    """Each video's three raters and the median of each item (as in run_aixsuture_coaching_d)."""
    given = read_lengths(lengths_file)
    rows = defaultdict(list)
    for r in read_xlsx_rows(root / "OSATS.xlsx"):
        if r.get("VIDEO"):
            rows[r["VIDEO"]].append(r)
    videos = {}
    for vid, rs in sorted(rows.items()):
        if len(rs) != 3:
            raise SystemExit(f"{vid}: {len(rs)} rater rows, not 3")
        rs.sort(key=lambda r: r["INVESTIGATOR"])
        raters = {i: [int(float(r[AIX_RUBRIC[i]["column"]])) for r in rs] for i in AIX_ITEMS}
        if vid in given:
            seconds = given[vid]
        else:
            from run_aixsuture_coaching_d import video_seconds
            seconds = video_seconds(root / "videos" / f"{vid}.mp4")
        videos[vid] = {
            "id": vid, "task": "AIxSuture", "subject": rs[0]["STUDENT"], "time": rs[0]["TIME"],
            "investigators": [r["INVESTIGATOR"] for r in rs], "rater_scores": raters,
            "scores": {i: int(statistics.median(v)) for i, v in raters.items()},
            "seconds": seconds, "path": f"{SHARED}/AIxSuture/videos/{vid}.mp4",
        }
    return videos


def load_mistakes(label_root: Path) -> dict[str, dict[str, Any]]:
    """Per trial: the labelled gestures, and each moment with a clear mistake and its types."""
    labelled: dict[str, set] = defaultdict(set)
    moments: dict[str, dict] = defaultdict(dict)
    for row in load_all(label_root):
        key = (row["gesture"], row["start_frame"], row["end_frame"])
        if row["error_type"] == "Any error":
            labelled[row["trial_id"]].add(key)
        elif row["is_error"] and row["error_type"] in CLEAR_ERRORS:
            moments[row["trial_id"]].setdefault(key, set()).add(row["error_type"])
    return {t: {"gestures": len(labelled[t]), "moments": moments.get(t, {})} for t in labelled}


# ---------------------------------------------------------------------------
# Pairs
# ---------------------------------------------------------------------------

# Two AIxSuture anchors are printed ungrammatically in Peters et al. 2023, Table 1, and the
# first pilot (job 38625) copied them into answers. The model is shown these grammar-only
# fixes; the meaning and key words are unchanged, and the rationale cites Table 1.
AIX_GRAMMAR = {
    "Carefully handling of tissue but occasionally caused inadvertent damage":
        "Careful handling of tissue but occasionally caused inadvertent damage",
    "Competent use of instruments, although occasionally appeared stiff or awkward":
        "Competent use of instruments, although occasionally stiff or awkward",
}


def rubric_text(dataset: str, area: str, task: str, level: int) -> str:
    if dataset == "JIGSAWS":
        return rubric_for(area, task)[level]
    text = AIX_RUBRIC[area][level]
    return AIX_GRAMMAR.get(text, text)


def candidates(videos: dict, dataset: str) -> dict[str, list[dict[str, Any]]]:
    """Every qualifying pair for each question; a = better, b = worse."""
    areas = JIG_AREAS if dataset == "JIGSAWS" else AIX_AREAS
    items = JIG_ITEMS if dataset == "JIGSAWS" else AIX_ITEMS
    out: dict[str, list] = defaultdict(list)
    ids = sorted(videos)
    for i, x in enumerate(ids):
        for y in ids[i + 1:]:
            vx, vy = videos[x], videos[y]
            if vx["task"] != vy["task"] or vx["subject"] == vy["subject"]:
                continue
            sx, sy = vx["scores"], vy["scores"]
            for area in areas:
                if {sx[area], sy[area]} <= DESCRIBED and abs(sx[area] - sy[area]) >= 2:
                    a, b = (x, y) if sx[area] > sy[area] else (y, x)
                    out["CMP1"].append({"a": a, "b": b, "area": area})
            if dataset == "JIGSAWS":
                total_x, total_y, gap = vx["grs"], vy["grs"], 6
            else:
                total_x, total_y, gap = (sum(sx[k] for k in AIX_AREAS), sum(sy[k] for k in AIX_AREAS), 5)
            dominant = (all(sx[k] >= sy[k] for k in items) or all(sy[k] >= sx[k] for k in items))
            if dominant and abs(total_x - total_y) >= gap:
                a, b = (x, y) if total_x > total_y else (y, x)
                sa, sb = videos[a]["scores"], videos[b]["scores"]
                clear = sorted((k for k in areas if {sa[k], sb[k]} <= DESCRIBED and sa[k] - sb[k] >= 2),
                               key=lambda k: (sb[k] - sa[k], areas.index(k)))[:1]
                if clear:
                    out["CMP2"].append({"a": a, "b": b, "areas": clear})
    return out


def mistake_candidates(trials: dict, mistakes: dict) -> list[dict[str, Any]]:
    # Suturing only: Needle Passing has no multiple-attempts labels, so its counts leave out
    # a whole kind of mistake (4 of the 6 Needle Passing pairs in pilot 38625 had a 0).
    ids = sorted(t for t in mistakes if t in trials and trials[t]["task"] == "Suturing"
                 and mistakes[t]["gestures"] >= 5)
    out = []
    for i, x in enumerate(ids):
        for y in ids[i + 1:]:
            if trials[x]["task"] != trials[y]["task"] or trials[x]["subject"] == trials[y]["subject"]:
                continue
            nx, ny = len(mistakes[x]["moments"]), len(mistakes[y]["moments"])
            if abs(nx - ny) >= 2:
                a, b = (x, y) if nx < ny else (y, x)
                out.append({"a": a, "b": b})
    return out


def select(pool: list[dict], videos: dict, qtype: str, limit: int, balance_length: bool) -> list[dict]:
    """Hash order; each video at most REUSE_CAP times; picks rotate over areas (CMP1) and
    tasks, and on JIGSAWS over better-is-shorter and better-is-longer."""
    order = sorted(pool, key=lambda p: h(f"{qtype}|{p['a']}|{p['b']}|{p.get('area', '')}"))
    used: Counter = Counter()
    chosen: list[dict] = []
    buckets: dict = defaultdict(list)
    for p in order:
        longer = videos[p["a"]]["seconds"] > videos[p["b"]]["seconds"]
        key = (p.get("area", ""), videos[p["a"]]["task"], longer if balance_length else None)
        buckets[key].append(p)
    keys = sorted(buckets, key=lambda k: tuple(map(str, k)))
    cursor = {k: 0 for k in keys}
    while len(chosen) < limit:
        progressed = False
        for k in keys:
            while cursor[k] < len(buckets[k]):
                p = buckets[k][cursor[k]]
                cursor[k] += 1
                if used[p["a"]] < REUSE_CAP and used[p["b"]] < REUSE_CAP:
                    used[p["a"]] += 1
                    used[p["b"]] += 1
                    chosen.append(p)
                    progressed = True
                    break
            if len(chosen) >= limit:
                break
        if not progressed:
            break
    if balance_length:
        # Keep equal numbers of better-is-longer and better-is-shorter, in selection order.
        longer = [p for p in chosen if videos[p["a"]]["seconds"] > videos[p["b"]]["seconds"]]
        shorter = [p for p in chosen if videos[p["a"]]["seconds"] <= videos[p["b"]]["seconds"]]
        keep = {id(p) for p in longer[:len(shorter)] + shorter[:len(longer)]}
        chosen = [p for p in chosen if id(p) in keep]
    return chosen


# ---------------------------------------------------------------------------
# Units: question, facts for the model, rationale, checks
# ---------------------------------------------------------------------------

def build_unit(qtype: str, dataset: str, p: dict, videos: dict, mistakes: dict | None) -> dict[str, Any]:
    a, b = videos[p["a"]], videos[p["b"]]
    first, second = (a, b) if h(f"order|{a['id']}|{b['id']}|{qtype}") % 2 else (b, a)
    better = "first" if first is a else "second"
    noun = "execution" if qtype == "CMP2" else "trainee"
    task = a["task"]
    ordinal = {a["id"]: better, b["id"]: "second" if better == "first" else "first"}
    raters = ("one expert surgeon rated the whole trial (JIGSAWS GRS, Gao et al. 2014, Table 3)"
              if dataset == "JIGSAWS" else
              "the middle of three raters' ratings (Peters et al. 2023, Table 1)")

    def scores_of(v: dict, k: str) -> str:
        if dataset == "AIxSuture":
            return f"{v['scores'][k]} ({', '.join(map(str, v['rater_scores'][k]))})"
        return str(v["scores"][k])

    facts, anchors, described = [], [], []
    if qtype in ("CMP1", "CMP2"):
        areas = [p["area"]] if qtype == "CMP1" else p["areas"]
        question = QUESTIONS[qtype].format(area=AREA_NAMES.get(p.get("area", ""), ""))
        facts.append(f"The {better} {noun} did better.")
        for k in areas:
            for v in (first, second):
                text = rubric_text(dataset, k, task, v["scores"][k])
                facts.append(f"{AREA_NAMES[k].capitalize()}, {ordinal[v['id']]} {noun}: \"{text}\"")
                anchors.append(text)
            described.append((rubric_text(dataset, k, task, a["scores"][k]),
                              rubric_text(dataset, k, task, b["scores"][k])))
        if qtype == "CMP1":
            k = p["area"]
            rationale = (f"{AREA_NAMES[k].capitalize()} rated {scores_of(a, k)} for the {ordinal[a['id']]} "
                         f"trainee and {scores_of(b, k)} for the {ordinal[b['id']]}; {raters}. The answer "
                         "uses the rubric's description of each level.")
        else:
            items = JIG_ITEMS if dataset == "JIGSAWS" else AIX_ITEMS
            names = {**AREA_NAMES, "overall_performance": "overall performance",
                     "quality_of_final_product": "quality of final product"}
            listed = ", ".join(f"{names[k]} {a['scores'][k]} vs {b['scores'][k]}" for k in items)
            total = (f"GRS total {a['grs']} vs {b['grs']}" if dataset == "JIGSAWS" else
                     f"technique total {sum(a['scores'][k] for k in AIX_AREAS)} vs "
                     f"{sum(b['scores'][k] for k in AIX_AREAS)}")
            rationale = (f"The {better} execution was rated equal or higher in each of these "
                         f"({listed}; {total}); {raters}. The answer describes the clearest "
                         f"differences: {', '.join(AREA_NAMES[k] for k in areas)}, using the rubric's "
                         "description of each level.")
    else:
        assert mistakes is not None
        question = QUESTIONS[qtype]
        na, nb = len(mistakes[a["id"]]["moments"]), len(mistakes[b["id"]]["moments"])
        facts.append(f"The {better} trainee made fewer mistakes: {na}, against {nb} for the other trainee.")

        def describe(v: dict) -> str:
            ms = sorted(mistakes[v["id"]]["moments"].items(), key=lambda kv: kv[0][1])
            if not ms:
                return f"The {ordinal[v['id']]} trainee made no mistakes"
            parts = []
            for (gesture, start, _), types in ms:
                kinds = sorted(types, key=list(CLEAR_ERRORS).index)
                what = CLEAR_ERRORS[kinds[0]] + "".join(f" (which also {CLEAR_ERRORS[k]})" for k in kinds[1:])
                phrase = GESTURE_PHRASES.get(gesture, GESTURES[gesture].lower())
                parts.append(f"{what} while {phrase} ({mmss(start / FPS)})")
            count = len(ms)
            return (f"The {ordinal[v['id']]} trainee made {count} mistake{'s' if count != 1 else ''}: "
                    + "; ".join(parts))
        rationale = (f"{describe(first)}. {describe(second)}. Mistakes are counted by moment, using the "
                     "UVA-DSA error labels for needle orientation, multiple attempts and needle drop; "
                     "'out of view' and the draft curvature labels are not counted.")
        anchors = [str(na), str(nb)]
    return {
        "qtype": qtype, "dataset": dataset, "task": task, "question": question,
        "better": better, "noun": noun, "facts": facts, "anchors": anchors, "described": described, "rationale": rationale,
        "videos": [{"id": v["id"], "path": v["path"], "seconds": round(v["seconds"], 1)} for v in (first, second)],
        "pair": p,
        "length_note": ("better is longer" if a["seconds"] > b["seconds"] else "better is shorter"),
    }


def user_prompt(u: dict[str, Any]) -> str:
    return "\n".join([
        f"TASK: two trainees each doing {TASK_WORDS[u['task']]} on a bench model",
        "", "QUESTION", u["question"], "", "FACTS", *[f"- {f}" for f in u["facts"]],
        "", 'Return {"answer": "..."} only.',
    ])


def grams(text: str) -> set[str]:
    words = re.findall(r"[a-z]+", text.lower())
    return {" ".join(words[i:i + 3]) for i in range(len(words) - 2)} or {" ".join(words)}


BANNED = re.compile(r"\b(rated|rating|score|rubric|level|points?|annotat\w*|label\w*|raters?)\b|\d+:\d\d", re.I)


# Qualifiers the full run (12-21) showed can be dropped while the rest of a description is
# kept: 10 of 138 answers turned "careful ... but occasionally caused inadvertent damage"
# into "careful handling", which reads as better than it was. Each must survive.
QUALIFIERS = {"inadvertent damage": r"inadvertent", "some unnecessary moves": r"unnecessary",
              "stiff or awkward": r"stiff|awkward", "repeated entanglement": r"entangle",
              "maintain tension": r"tension"}


def qa_id(u: dict[str, Any]) -> str:
    area = u["pair"].get("area", "")
    return (f"cmp_{u['qtype'].lower()}_{u['videos'][0]['id']}_vs_{u['videos'][1]['id']}"
            + (f"_{area}" if area else ""))


def check_answer(answer: str, u: dict[str, Any]) -> list[str]:
    problems = []
    opener = re.match(r"\s*the (first|second) (trainee|execution)\b", answer, re.I)
    banned = BANNED.search(answer)
    if not opener:
        problems.append(f'must start with "The first {u["noun"]}" or "The second {u["noun"]}"')
    elif opener.group(1).lower() != u["better"]:
        problems.append(f"names the wrong {u['noun']}: the {u['better']} one is better")
    if banned:
        problems.append(f'uses "{banned.group(0)}": no scores, ratings, labels or times')
    other_noun = "trainee" if u["noun"] == "execution" else "execution"
    if re.search(rf"\b{other_noun}s?\b", answer, re.I):
        problems.append(f'says "{other_noun}": call both "{u["noun"]}" throughout')
    if u["qtype"] == "CMP3":
        found = []
        for n in u["anchors"]:
            words = [n] + ([NUMBER_WORDS[int(n)]] if int(n) < len(NUMBER_WORDS) else []) + (["no", "none"] if n == "0" else [])
            m = re.search(rf"\b({'|'.join(words)})\b", answer, re.I)
            if not m:
                problems.append(f"must give the count {n}")
            found.append(m.start() if m else -1)
        if min(found) >= 0 and found[0] > found[1]:
            problems.append(f"gives the counts the wrong way round: the {u['better']} trainee made "
                            f"{u['anchors'][0]}, the other {u['anchors'][1]}")
    else:
        if re.search(r"\d", answer):
            problems.append("no numbers in a skill comparison")
        # Each area: both descriptions in their own words, the better trainee's first (the
        # answer opens with the better trainee), so a description cannot sit on the wrong one.
        low = answer.lower()
        for good, poor in u["described"]:
            g_good, g_poor = grams(good), grams(poor)
            g_good, g_poor = g_good - g_poor, g_poor - g_good
            at_good = min((low.find(g) for g in g_good if g in low), default=-1)
            at_poor = min((low.find(g) for g in g_poor if g in low), default=-1)
            if at_good < 0:
                problems.append(f'does not use the rubric\'s words for the better {u["noun"]}: "{good}"')
            if at_poor < 0:
                problems.append(f'does not use the rubric\'s words for the other {u["noun"]}: "{poor}"')
            for text in (good, poor):
                for phrase, need in QUALIFIERS.items():
                    if phrase in text.lower() and not re.search(need, low):
                        problems.append(f'drops "{phrase}" from "{text}": keep every part of it')
            if at_good >= 0 and at_poor >= 0 and at_poor < at_good:
                problems.append(f'puts "{poor}" before "{good}": describe the better {u["noun"]} first, '
                                "then the other")
    if len(re.findall(r"[.!?](\s|$)", answer)) > 2 or len(answer.split()) > 70:
        problems.append("keep it to one or two short sentences")
    return problems


def parse_answer(text: str) -> str:
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in the reply")
    payload = json.loads(cleaned[start:end + 1])
    if not isinstance(payload, dict) or not isinstance(payload.get("answer"), str):
        raise ValueError('reply must be a JSON object with an "answer" string')
    return payload["answer"].strip()


# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=SHARED, help="the shared datasets folder (the job script passes it)")
    ap.add_argument("--jigsaws-root", help="default: <root>/JIGSAWS")
    ap.add_argument("--aix-root", help="default: <root>/AIxSuture")
    ap.add_argument("--label-root", help="default: <root>/ExecProc_Error/Error_Labels")
    ap.add_argument("--jigsaws-lengths", help="'trial frames' lines (kinematics row counts), else counted")
    ap.add_argument("--aix-lengths", help="'video seconds' lines, else read from the video")
    ap.add_argument("--per-cell", "--limit", type=int, default=6,
                    help="pairs per question type per dataset; 0 = all")
    ap.add_argument("--questions-only", action="store_true", help="dry run: no model")
    ap.add_argument("--generate", action="store_true", help="accepted for the job script; generating is the default")
    ap.add_argument("--backend", choices=["transformers"], default="transformers")
    ap.add_argument("--check-paths", action="store_true", help="fail if a video file is missing")
    ap.add_argument("--ids", default="", help="only these qa_ids, comma-separated (to redo a few)")
    ap.add_argument("--shard", default="", metavar="i/n", help="only every n-th question, starting at the i-th")
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--system-prompt", default="Prompts_And_Pipeline/system-prompt-comparison.md")
    ap.add_argument("--model-id", default="Qwen/Qwen3.6-35B-A3B")
    ap.add_argument("--device-map", default="auto")
    ap.add_argument("--temperature", type=float, default=0.7)
    ap.add_argument("--max-new-tokens", type=int, default=9000)
    ap.add_argument("--max-retries", type=int, default=3)
    args = ap.parse_args()
    args.jigsaws_root = args.jigsaws_root or f"{args.root}/JIGSAWS"
    args.aix_root = args.aix_root or f"{args.root}/AIxSuture"
    args.label_root = args.label_root or f"{args.root}/ExecProc_Error/Error_Labels"

    jig = load_jigsaws(Path(args.jigsaws_root), args.jigsaws_lengths)
    aix = load_aix(Path(args.aix_root), args.aix_lengths)
    mistakes = load_mistakes(Path(args.label_root))
    pools = {("JIGSAWS", q): v for q, v in candidates(jig, "JIGSAWS").items()}
    pools.update({("AIxSuture", q): v for q, v in candidates(aix, "AIxSuture").items()})
    pools[("JIGSAWS", "CMP3")] = mistake_candidates(jig, mistakes)
    videos = {"JIGSAWS": jig, "AIxSuture": aix}

    units, report = [], []
    for (dataset, qtype) in sorted(pools, key=lambda k: (k[1], k[0])):
        pool = pools[(dataset, qtype)]
        full = select(pool, videos[dataset], qtype, 10**9, dataset == "JIGSAWS")
        picked = full[:args.per_cell] if args.per_cell else full
        lengths = Counter(("longer" if videos[dataset][p["a"]]["seconds"] > videos[dataset][p["b"]]["seconds"]
                           else "shorter") for p in full)
        report.append(f"{qtype} {dataset:9s} qualifying pairs {len(pool):6d} | usable with each video at most "
                      f"{REUSE_CAP}x {len(full):4d} (better is longer {lengths['longer']}, shorter "
                      f"{lengths['shorter']}) | this batch {len(picked)}")
        units += [build_unit(qtype, dataset, p, videos[dataset], mistakes) for p in picked]
    if args.ids:
        want = {x.strip() for x in args.ids.split(",") if x.strip()}
        units = [u for u in units if qa_id(u) in want]
        missing = want - {qa_id(u) for u in units}
        if missing:
            raise SystemExit(f"--ids: {len(missing)} not found, e.g. {sorted(missing)[:3]}")
        report.append(f"--ids: {len(units)} questions")
    if args.shard:
        i, n = (int(x) for x in args.shard.split("/"))
        if not 1 <= i <= n:
            raise SystemExit(f"--shard {args.shard}: i must be 1..n")
        whole = len(units)
        units = units[i - 1::n]
        report.append(f"--shard {i}/{n}: {len(units)} of {whole} questions")
    print("\n".join(report))

    if args.check_paths:
        missing = sorted({v["path"] for u in units for v in u["videos"] if not Path(v["path"]).exists()})
        if missing:
            raise SystemExit(f"{len(missing)} video files missing, e.g. {missing[:3]}")

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "pair_counts.txt").write_text("\n".join(report) + "\n", encoding="utf-8")

    if args.questions_only:
        text = "\n\n".join(
            f"===== {u['qtype']} {u['dataset']} {u['videos'][0]['id']} vs {u['videos'][1]['id']} "
            f"({u['videos'][0]['seconds']} s vs {u['videos'][1]['seconds']} s; {u['length_note']}) =====\n"
            f"{user_prompt(u)}\n\n--- rationale ---\n{u['rationale']}" for u in units)
        (out_dir / "prompts_dry_run.txt").write_text(text + "\n", encoding="utf-8")
        print(f"wrote {out_dir / 'prompts_dry_run.txt'} ({len(units)} questions)")
        return 0

    from run_aixsuture_coaching_d import extract_prompt, make_generator
    system_prompt = extract_prompt(Path(args.system_prompt))
    generate = make_generator(args)
    valid = 0
    with (out_dir / "qa_records.jsonl").open("w", encoding="utf-8") as fh:
        for i, u in enumerate(units, 1):
            base = user_prompt(u)
            prompt, answer, raw, error, rejected, attempt = base, None, "", None, [], 0
            started = time.time()
            for attempt in range(1, args.max_retries + 2):
                try:
                    raw, _ = generate(system_prompt, prompt, args.temperature, args.max_new_tokens)
                    candidate = parse_answer(raw)
                    problems = check_answer(candidate, u)
                    if not problems:
                        answer = candidate
                        break
                    error = "; ".join(problems)
                    prompt = (f"{base}\n\nYOUR PREVIOUS ANSWER WAS REJECTED\n\"{candidate}\"\n"
                              f"Problems: {error}.\nRewrite it to fix these problems.")
                except (ValueError, KeyError, json.JSONDecodeError) as exc:
                    error = f"{type(exc).__name__}: {exc}"
                rejected.append(error)
            valid += answer is not None
            area = u["pair"].get("area", "")
            record = {
                "qa_id": qa_id(u),
                "dataset": u["dataset"], "task": u["task"], "template_id": u["qtype"],
                "videos": u["videos"], "question": u["question"], "better": u["better"],
                "facts_shown_to_model": u["facts"],
                "qa": [{"question": u["question"], "answer": answer, "rationale": u["rationale"]}] if answer else [],
                "validation_status": "valid" if answer else "rejected",
                "validation_error": None if answer else error,
                "model": {"model_id": args.model_id, "temperature": args.temperature, "attempts": attempt,
                          "rejected_attempts_reasons": rejected,
                          "elapsed_seconds": round(time.time() - started, 1), "raw_output": raw},
            }
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()
            print(f"[{i}/{len(units)}] {record['qa_id']}: {record['validation_status']} after {attempt}", flush=True)
    print(f"{valid}/{len(units)} valid")
    return 0 if valid == len(units) else 1


if __name__ == "__main__":
    raise SystemExit(main())
