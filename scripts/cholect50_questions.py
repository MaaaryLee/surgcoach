#!/usr/bin/env python3
"""Find-it-in-the-recording questions from CholecT50 (laparoscopic cholecystectomy).

CholecT50 labels every second of 50 operations with instrument-action-target
triplets ("clipper, clip, cystic artery"). A VTS-shaped question asks when one action
happens in the whole recording, and has exactly one answer only if that action occurs
as a single stretch. Measured: the four critical moments -- clipping and cutting the
cystic duct and artery -- are single stretches in 39-49 of the videos they occur in,
once clip applications a few seconds apart are counted as one episode.

Yulu, 10/20: keep the full video even though the critical moments cannot be balanced
by quarter (they sit mid-operation), and add the coaching wording to the plain one.

    python3 scripts/cholect50_questions.py --preview 30 -o preview.txt
    python3 scripts/cholect50_questions.py --limit 30 --questions-only
    python3 scripts/cholect50_questions.py --limit 30 --generate --backend transformers \\
        --system-prompt Prompts_And_Pipeline/system-prompt-cholect50-locate.md
"""
from __future__ import annotations

import argparse
import collections
import glob
import hashlib
import json
import os
import sys
import textwrap
from pathlib import Path

ROOT = "/data/shared/datasets/surgical_skill/cholet50/CholecT50/labels"
# Clip applications 2-3 at a time, seconds apart, are one clipping episode; counting
# each clip separately made "clips the cystic duct" single in only 28 of 50 videos.
GAP_CRITICAL_S = 15
GAP_OTHER_S = 5
MIN_STRETCH_S = 3
CRITICAL = {("clipper", "clip", "cystic_duct"), ("clipper", "clip", "cystic_artery"),
            ("scissors", "cut", "cystic_duct"), ("scissors", "cut", "cystic_artery")}
VERB_3S = {"grasp": "grasps", "retract": "retracts", "dissect": "dissects",
           "coagulate": "coagulates", "clip": "clips", "cut": "cuts",
           "aspirate": "aspirates", "irrigate": "irrigates", "pack": "packs"}
VERB_PP = {"clip": "clipped", "cut": "cut"}  # the critical verbs only
TARGET = {"gallbladder": "the gallbladder", "cystic_plate": "the cystic plate",
          "cystic_duct": "the cystic duct", "cystic_artery": "the cystic artery",
          "cystic_pedicle": "the cystic pedicle", "blood_vessel": "a blood vessel",
          "fluid": "fluid", "abdominal_wall_cavity": "the abdominal wall",
          "liver": "the liver", "adhesion": "an adhesion", "omentum": "the omentum",
          "peritoneum": "the peritoneum", "gut": "the gut",
          "specimen_bag": "the specimen bag"}
# The plain wording first, then the coaching wording Yulu approved on 10/20. The
# coaching ones frame the moment for a trainee; the answer is still only the span.
TEMPLATES = {
    "critical": [
        "Show the trainee when the surgeon {v3} {t} in this operation.",
        "When in this operation does the surgeon {v} {t}? Give the time span.",
        "A trainee wants to see how {t} is {pp}. Show them when the surgeon does it "
        "in this operation.",
        "Before a trainee's first cholecystectomy, show them the moment the surgeon "
        "{v3} {t}.",
    ],
    "other": [
        "Show the trainee when the surgeon uses the {i} to {v} {t} in this operation.",
        "When in this operation does the surgeon {v} {t} with the {i}? Give the time span.",
        "A trainee is learning to use the {i}. Show them when the surgeon uses {it} to "
        "{v} {t} in this operation.",
    ],
}

USER_PROMPT = (
    "A question about one whole recorded laparoscopic cholecystectomy (gallbladder "
    "removal). No frames are attached. All times are hours:minutes:seconds from the "
    "start of the recording.\n\n"
    "What the annotation records:\n{facts}\n\n"
    "The question (copy it verbatim into the question field):\n{question}\n\n"
    "{guidance}\n"
)


def pick(seed: str, n: int, salt: str) -> int:
    return int(hashlib.sha256((salt + "|" + seed).encode()).hexdigest()[:8], 16) % n


def hms(s: int) -> str:
    h, r = divmod(int(s), 3600)
    m, sec = divmod(r, 60)
    return f"{h}:{m:02d}:{sec:02d}"


def runs(secs: list[int], gap: int) -> list[list[int]]:
    out: list[list[int]] = []
    for t in secs:
        if out and t - out[-1][1] <= gap + 1:
            out[-1][1] = t
        else:
            out.append([t, t])
    return out


def build(root: str = ROOT) -> tuple[list[dict], collections.Counter]:
    files = sorted(glob.glob(f"{root}/*.json"))
    trip = {int(k): tuple(v.split(","))
            for k, v in json.load(open(files[0]))["categories"]["triplet"].items()}
    out, refused = [], collections.Counter()
    for f in files:
        d = json.load(open(f))
        if d.get("fps") != 1:
            raise SystemExit(f"{f}: fps {d.get('fps')}, but every time here assumes 1")
        vid, n = os.path.basename(f)[:-5], int(d["num_frames"])
        pres = collections.defaultdict(set)
        for fr, vecs in d["annotations"].items():
            for v in vecs:
                if v[0] is not None and v[0] >= 0:
                    pres[v[0]].add(int(fr))
        for k, secs in pres.items():
            i, v, t = trip[k]
            if "null" in v or "null" in t or v not in VERB_3S or t not in TARGET:
                continue
            crit = (i, v, t) in CRITICAL
            # For the critical actions the question omits the instrument (a clipper
            # clips, scissors cut), so uniqueness is checked on action + target across
            # every instrument; otherwise on the full triplet the question names.
            if crit:
                secs = set().union(*(s for kk, s in pres.items()
                                     if trip[kk][1:] == (v, t)))
            r = runs(sorted(secs), GAP_CRITICAL_S if crit else GAP_OTHER_S)
            if len(r) != 1:
                refused["happens in more than one stretch"] += 1
                continue
            a, b = r[0]
            if b - a + 1 < MIN_STRETCH_S:
                refused[f"shorter than {MIN_STRETCH_S}s"] += 1
                continue
            kind = "critical" if crit else "other"
            seed = f"{vid}|{i}|{v}|{t}"
            ti = pick(seed, len(TEMPLATES[kind]), "template")
            q = TEMPLATES[kind][ti].format(v3=VERB_3S[v], v=v, t=TARGET[t], i=i,
                                           pp=VERB_PP.get(v, ""),
                                           it="them" if i == "scissors" else "it")
            # "In one stretch", not "once": a clipping episode is often two or three
            # clips seconds apart, so "clips it once" would be false.
            facts = (f"- The surgeon {VERB_3S[v]} {TARGET[t]}"
                     + ("" if crit else f" with the {i}")
                     + f" in one stretch of this operation, from {hms(a)} to {hms(b)}.")
            guidance = (
                f"Give the time span exactly as written above -- from {hms(a)} to "
                f"{hms(b)}. Name the action and what it is done to"
                + ("" if crit else ", and the instrument,")
                + " as the annotation does. If the question asks to show how "
                "something is done, still answer only when it happens: do not "
                "describe the technique, say why it is done, judge how it was "
                "performed, or advise the trainee. Write one or two complete "
                "sentences in the present tense, starting with a capital letter.")
            out.append({
                "video": vid, "kind": kind, "triplet": f"{i}, {v}, {TARGET[t]}",
                "instrument": i, "verb": v, "target": TARGET[t], "template": ti,
                "question": q, "start_s": a, "end_s": b, "video_s": n,
                "span": f"{hms(a)}-{hms(b)}", "facts": facts, "guidance": guidance,
                "quarter": min(3, int(4 * (a + b) / 2 / n)),
            })
    return out, refused


def sample(qs: list[dict], n: int) -> list[dict]:
    """About half critical (an equal share of each of the four), the rest other
    actions; every pick from a different video, every other action different, and
    the wordings spread evenly inside each group, in hashed order. No quarter cap:
    Yulu (10/20) accepted that the critical moments sit mid-video."""
    order = sorted(qs, key=lambda q: pick(q["video"] + q["triplet"], 10**9, "preview"))
    per_crit = -(-(n // 2) // len(CRITICAL))
    want = {c: per_crit for c in sorted(CRITICAL)}
    want["other"] = n - per_crit * len(CRITICAL)
    picked, used, seen_trip = [], set(), set()
    for key in want:
        kind = "other" if key == "other" else "critical"
        cap = -(-want[key] // len(TEMPLATES[kind]))
        got, by_tpl = 0, collections.Counter()
        # First pass holds each wording to its even share; the second fills any gap.
        for capped in (True, False):
            for q in order:
                if got == want[key]:
                    break
                if q["video"] in used or q["kind"] != kind:
                    continue
                if key == "other":
                    if q["triplet"] in seen_trip:
                        continue
                elif (q["instrument"], q["verb"], next(
                        kk for kk, vv in TARGET.items() if vv == q["target"])) != key:
                    continue
                if capped and by_tpl[q["template"]] >= cap:
                    continue
                picked.append(q); used.add(q["video"]); seen_trip.add(q["triplet"])
                by_tpl[q["template"]] += 1; got += 1
    return sorted(picked, key=lambda q: (int(q["video"][3:]), q["start_s"]))


def summary(qs: list[dict], refused: collections.Counter, title: str) -> list[str]:
    kinds = collections.Counter(q["kind"] for q in qs)
    L = [title, "=" * 78, ""]
    L.append(f"pool       {len(qs)} questions from {len({q['video'] for q in qs})} videos: "
             f"{kinds['critical']} critical clip/cut, {kinds['other']} other actions")
    for k in ("critical", "other"):
        qq = collections.Counter(q["quarter"] for q in qs if q["kind"] == k)
        tt = collections.Counter(q["template"] for q in qs if q["kind"] == k)
        L.append(f"           {k:<9s} by quarter of the video {[qq[i] for i in range(4)]}"
                 f", by wording {[tt[i] for i in range(len(TEMPLATES[k]))]}")
    L.append(f"refused    {dict(refused)}")
    L.append(f"distinct   {len({q['question'] for q in qs})} question strings of {len(qs)}")
    return L


def check_questions(qs: list[dict]) -> list[str]:
    """Every built question reads as a sentence: no unfilled slot, no doubled word,
    no article clash, ends in . or ?"""
    bad = []
    for q in qs:
        s = q["question"]
        words = s.lower().split()
        if "{" in s or "  " in s or any(a == b for a, b in zip(words, words[1:])) \
                or " the a " in s or " the an " in s or "scissors. Show them when the surgeon uses it " in s or not s.endswith((".", "?")) \
                or (q["kind"] == "critical" and q["template"] == 2 and not VERB_PP.get(q["verb"])):
            bad.append(f"{q['video']}: {s}")
    return bad


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--preview", type=int, default=0,
                    help="write a readable preview of N sampled questions; no model")
    ap.add_argument("--limit", type=int, default=0,
                    help="sample N questions (half critical, half other)")
    ap.add_argument("--shard", default="", metavar="i/n")
    ap.add_argument("--questions-only", action="store_true")
    ap.add_argument("-o", "--output", default=None)
    ap.add_argument("--generate", action="store_true")
    ap.add_argument("--system-prompt",
                    default="Prompts_And_Pipeline/system-prompt-cholect50-locate.md")
    ap.add_argument("--backend", choices=["transformers"], default="transformers")
    ap.add_argument("--model-id", default="Qwen/Qwen3.6-35B-A3B")
    ap.add_argument("--device-map", default="auto")
    ap.add_argument("--max-new-tokens", type=int, default=9000)
    ap.add_argument("--temperature", type=float, default=0.7)
    ap.add_argument("--max-retries", type=int, default=3)
    ap.add_argument("--output-dir", default="outputs/cholect50_qa")
    args = ap.parse_args()

    qs, refused = build(args.root)
    bad = check_questions(qs)
    if bad:
        print("QUESTION CHECK FAILED:")
        for b in bad[:20]:
            print(f"  {b}")
        return 1

    if args.preview:
        L = summary(qs, refused, "CHOLECT50 FIND-IT-IN-THE-RECORDING QUESTIONS "
                                 "(preview, no model run)")
        picked = sample(qs, args.preview)
        L += ["", f"PREVIEW: {len(picked)} questions, each from a different video",
              "-" * 78]
        for q in picked:
            L.append("")
            L.append(f"  [{q['video']}]  {q['kind']}: {q['triplet']}")
            for i, line in enumerate(textwrap.wrap("Q: " + q["question"], 72)):
                L.append(("    " if i == 0 else "       ") + line)
            L.append(f"    answer: {q['span']}  ({q['end_s'] - q['start_s'] + 1}s of a "
                     f"{q['video_s'] // 60}-min recording)")
        text = "\n".join(L) + "\n"
        if args.output:
            open(args.output, "w").write(text)
        print(text)
        return 0

    for line in summary(qs, refused, "CHOLECT50 FIND-IT-IN-THE-RECORDING QUESTIONS"):
        print(line)
    print(f"question check: all {len(qs)} read as sentences")
    if args.limit:
        qs = sample(qs, args.limit)
        kinds = collections.Counter(q["kind"] for q in qs)
        tt = collections.Counter((q["kind"], q["template"]) for q in qs)
        print(f"\nsample of {len(qs)} from {len({q['video'] for q in qs})} videos: "
              f"{dict(kinds)}; by wording {dict(sorted(tt.items()))}")
    if args.shard:
        i, n = (int(x) for x in args.shard.split("/"))
        if not 1 <= i <= n:
            print(f"--shard {args.shard}: i must be between 1 and n")
            return 1
        whole = len(qs)
        qs = qs[i - 1::n]
        print(f"--shard {i}/{n}: {len(qs)} of {whole} records")
    if args.questions_only:
        print("\n" + "=" * 78)
        for q in qs:
            print(f"\n{q['video']}  {q['kind']}: {q['triplet']}  ({q['span']})")
            print(f"  Q: {q['question']}")
            print(f"  facts: {q['facts']}")
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            for q in qs:
                fh.write(json.dumps(q, ensure_ascii=False) + "\n")
        print(f"\nwrote {args.output}")
    if not args.generate:
        print("\n(no model called -- pass --generate for answers)")
        return 0

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from multibypass_questions import looks_real
    from run_annotation_qa_jigsaws import (extract_system_prompt, load_text_model,
                                           parse_json_payload, run_generation)
    system_prompt = extract_system_prompt(Path(args.system_prompt))
    print(f"\nsystem prompt: {args.system_prompt} ({len(system_prompt)} chars)")
    processor, model = load_text_model(args.model_id, args.device_map)
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    sink = (out_dir / "qa_records.jsonl").open("w", encoding="utf-8")
    for k, q in enumerate(qs, 1):
        qa, raw, attempts, errs = None, "", 0, []
        user = USER_PROMPT.format(question=q["question"], facts=q["facts"],
                                  guidance=q["guidance"])
        while attempts <= args.max_retries:
            attempts += 1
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
        print(f"  [{k}/{len(qs)}] {q['video']:<6s} {q['kind']:<8s} {q['triplet'][:36]:36s} "
              f"{status}")
        tkey = next(kk for kk, vv in TARGET.items() if vv == q["target"])
        rec = {
            "qa_id": f"ct50_{q['video']}_{q['instrument']}_{q['verb']}_{tkey}",
            "dataset": "CholecT50", "video": q["video"], "task": "cholecystectomy",
            "question_kind": "locate_" + q["kind"],
            "generation_mode": "annotation_only_locate_review",
            "grounding": {k2: q[k2] for k2 in ("kind", "triplet", "instrument", "verb",
                                               "target", "template", "start_s", "end_s",
                                               "video_s", "quarter")}
                         | {"span_start": hms(q["start_s"]), "span_end": hms(q["end_s"])},
            "facts_shown_to_model": q["facts"], "answer_guidance": q["guidance"],
            "qa": [qa] if qa else None, "validation_status": status,
            "validation_error": errs[-1] if errs and not qa else None,
            "model": {"model_id": args.model_id, "backend": args.backend,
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
