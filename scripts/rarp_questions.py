#!/usr/bin/env python3
"""Locate questions for SAR-RARP50, from the per-instance verdicts in rarp_labels.py.

The counterpart of build_localization_questions() in generate_event_qa.py, which does
this for JIGSAWS. The rules are identical -- see Prompts_And_Pipeline/qa-design-rules.md
-- and three things differ because the data differs.

BINARY, NOT TYPED. The SEDMamba labels record that an error occurred, never which
kind. On JIGSAWS the facts name a Needle Drop or a wrong angle and the answer reports
it; here there is no type to report, so an answer could only say "the second pass went
wrong" and stop. That is thin enough to be worth mitigating.

So the facts carry what the intervals DO tell us: how many separate error episodes an
instance had, and roughly how long they lasted. At 5 Hz on 60 fps video each sample is
0.2 s, so a run of fifteen samples is about three seconds. Both figures are derived
from the annotation and checkable against it -- unlike the error type, which is simply
absent. It gives the answer something specific to report without inventing anything.

IN VIVO, NOT BENCH-TOP. These are real prostatectomies, not a synthetic pad. The
events system prompt forbids mentioning patients, anatomy, bleeding and complications
on the explicit grounds that there is no patient; that rule inverts here and the
prompt needs its own variant. This module does not reuse system-prompt-events.md.

SURGEONS, NOT TRAINEES. Eight operators of differing seniority -- consultant, senior
registrar, junior registrar -- rather than novice/intermediate/expert trainees. The
templates say "the surgeon".

    python3 scripts/rarp_questions.py --questions-only
    python3 scripts/rarp_questions.py --questions-only --limit 12
"""
from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_event_qa import (CLEAN_OPENINGS, FAULT_OPENINGS, USER_PROMPT, generate_ollama,
                               hedge_for, number_word, opening_for, ORDINALS)
from run_annotation_qa_jigsaws import (extract_system_prompt, load_text_model,
                                       parse_json_payload, run_generation)
from rarp_labels import (ACTIONS, ERROR_ROOT_CANDIDATES, EXCLUDED_ACTIONS,
                         RARP_ROOT_CANDIDATES, load_all, resolve, usable)

# Every sampled frame stands for 12 frames of 60 fps video, so 0.2 s. Used only to
# turn a sample count into a duration a person can read; the underlying count stays
# on the record.
SECONDS_PER_SAMPLE = 0.2

# "Tying a knot" is excluded, and by measurement rather than taste: 8 instances, of
# which 7 are faults and 1 is clean. A category whose negative case has a single
# example cannot support a question whose correct answer is sometimes "nothing went
# wrong", and shipping it would mean a question form that is right by construction
# whenever it appears.
#
# Re-measured after the six split-part error files were recovered and the video set
# grew from 44 to 51: still 8 instances, still 7 fault and 1 clean. The recovered
# videos contain no usable instances of this class. The action id distribution shows
# only 10 spans of it in the entire dataset, so 8 usable is close to all there is --
# this is a genuinely rare action here, not an artefact of which videos we read. For a
# vesico-urethral anastomosis that is expected: it is a continuous suture, so knots
# happen at the start and end rather than per stitch.
DEGENERATE_ACTIONS = (5,)

# The same seven templates as JIGSAWS, with "trainee" replaced by "surgeon". They
# needed no other change, which is worth noting: the SAR-RARP50 action names are close
# enough to the JIGSAWS gesture labels -- "pushing the needle through the tissue" is
# G3 word for word -- that the frames survive substitution unaltered.
LOCATE_ASKS = (
    "The surgeon was {label} multiple times in this recording. Did they make a "
    "mistake during one or more of those? If so, which?",
    "In this recording the surgeon was {label}. Did anything go wrong on any "
    "occasion, and which?",
    "Was there a mistake at any point where the surgeon was {label} in this "
    "recording? If so, which occasion?",
    "Go through each time the surgeon was {label} in this recording. Report whether "
    "a mistake happened in any of them, and which.",
    "Assess each time the surgeon was {label} in this recording. Did a mistake "
    "happen on any of them, and if so which?",
    "Look at every occasion where the surgeon was {label}. Which of them, if any, "
    "went wrong?",
    "Of the occasions in this recording where the surgeon was {label}, were any "
    "faulty, and which?",
)


def describe_errors(row: dict[str, Any]) -> str:
    """What the annotation supports saying about one faulty instance.

    No error type, because none is recorded. Episode count and duration instead, both
    derived from the reconstructed intervals. Written as prose rather than as figures
    in a table, because anything written here reappears in the answers -- see rule 4.2.
    """
    n = len(row["errors"])
    secs = row["error_frames"] * SECONDS_PER_SAMPLE
    n_s = round(secs)
    dur = ("under a second" if secs < 1
           else "about a second" if n_s == 1
           else f"about {n_s} seconds" if secs < 10
           else f"roughly {n_s} seconds")
    if n == 1:
        return f"something went wrong, for {dur}"
    return f"something went wrong {number_word(n)} separate times, for {dur} in total"


def build_questions(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One question per (video, action) with at least two occurrences.

    Skipped otherwise: a single occurrence leaves nothing to localize, which is the
    same rule the JIGSAWS builder applies.
    """
    by: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        if r["action"] in EXCLUDED_ACTIONS or r["action"] in DEGENERATE_ACTIONS:
            continue
        by[(r["video"], r["action"])].append(r)

    out, skipped_long = [], []
    for (video, action), insts in sorted(by.items()):
        insts.sort(key=lambda r: r["occurrence"])
        n = len(insts)
        if n < 2:
            continue
        label = ACTIONS[action]
        faults = [r for r in insts if r["is_error"]]
        seed = f"{video}{action}"

        if faults:
            # Refuse the record rather than describe it partially. ORDINALS runs out
            # at "twelfth", and the first version filtered faults beyond it out of the
            # fact lines while still computing `rest` from the line count -- so a fault
            # at occurrence 14 vanished from the facts AND got counted into "the other
            # 14 went as intended". The facts would have asserted something false,
            # which is the one failure that cannot be tolerated: every check
            # downstream trusts them.
            #
            # RARP actions recur up to sixteen times, so this is not a corner case.
            if any(r["occurrence"] > len(ORDINALS) for r in faults) or n > len(ORDINALS):
                skipped_long.append((video, label, n))
                continue
            lines = [f"- The {ORDINALS[r['occurrence'] - 1]} of the {number_word(n)}: "
                     f"{describe_errors(r)}."
                     for r in faults]
            rest = n - len(lines)
            lines.append("- All of them went wrong." if rest == 0 else
                         "- The other one went as intended." if rest == 1 else
                         f"- The other {number_word(rest)} went as intended.")
            guidance = (
                "Name the occasion by its position -- 'the second', 'the first and "
                "third', 'all of them' -- and say what happened there. A count on its "
                "own ('two of them') is not an answer. Do not comment on the occasions "
                "that were fine. The annotation records THAT something went wrong and "
                "never what kind of error it was, so do not name one: report the "
                "occasion, how many times, and how long. Put any guess at the cause in "
                "inferred_cause, as one sentence beginning with the words "
                f"\"{hedge_for(seed).capitalize()}\" and no other hedge. "
                f"{opening_for(seed, clean=False)}")
        else:
            lines = [f"- Both of them went as intended." if n == 2 else
                     f"- All {number_word(n)} of them went as intended."]
            guidance = (
                "These all went fine. The whole answer is one sentence saying so, and "
                "it has to say the outcome and not only that the action happened. A "
                "second sentence is a failed answer: there is nothing to explain, "
                "nothing to single out and nothing to advise, and naming any quality of "
                "the movement would be inventing it. Use the same verb the question "
                "uses for the action. Leave inferred_cause as an empty string. "
                f"{opening_for(seed, clean=True)}")

        out.append({
            "kind": "locate",
            "dataset": "SAR-RARP50",
            "video": video,
            "span": f"{insts[0]['start_frame']}-{insts[-1]['end_frame']}",
            "question": LOCATE_ASKS[sum(map(ord, seed)) % len(LOCATE_ASKS)]
                        .format(label=label),
            "facts": "\n".join(lines),
            "guidance": guidance,
            "grounding": {
                "action": action, "action_name": label, "occurrences": n,
                "faults": [{"index": r["occurrence"],
                            "start_frame": r["start_frame"],
                            "end_frame": r["end_frame"],
                            "episodes": len(r["errors"]),
                            "error_samples": r["error_frames"]}
                           for r in faults],
                "source": "SEDMamba error_GT (binary) + SAR-RARP50 action_continuous",
            },
        })
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rarp-root", default=None)
    ap.add_argument("--error-root", default=None)
    ap.add_argument("--questions-only", action="store_true")
    ap.add_argument("--limit", type=int, default=0,
                    help="use a handful of records for a sample rather than all of "
                         "them; the sample is drawn across videos and across the "
                         "fault/clean split rather than off the top, since the first "
                         "records are all video_01 and would show one surgeon only")
    ap.add_argument("--generate", action="store_true",
                    help="call the model. Without it, nothing but the questions.")
    ap.add_argument("--system-prompt",
                    default="Prompts_And_Pipeline/system-prompt-rarp.md")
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
    ap.add_argument("-o", "--output-dir", default="outputs/rarp_qa")
    args = ap.parse_args()

    rarp = resolve(RARP_ROOT_CANDIDATES, args.rarp_root)
    err = resolve(ERROR_ROOT_CANDIDATES, args.error_root)
    if not rarp or not err:
        raise SystemExit(f"missing data. rarp={rarp} error={err}")
    qs = build_questions(usable(load_all(rarp, err)))
    print(f"\n{len(qs)} questions over "
          f"{len({q['video'] for q in qs})} videos")
    fault = sum(1 for q in qs if q["grounding"]["faults"])
    print(f"  {fault} with a recorded error, {len(qs) - fault} clean "
          f"({(len(qs)-fault)/max(len(qs),1):.0%} negatives)")
    # Spread a sample across videos and across the fault/clean split. Taking the
    # first N gives five records from video_01 and no negatives at all, which would
    # show one surgeon and only the majority case.
    if args.limit and args.limit < len(qs):
        clean = [q for q in qs if not q["grounding"]["faults"]]
        fault = [q for q in qs if q["grounding"]["faults"]]
        want_clean = min(len(clean), max(1, args.limit // 3))
        step = max(1, len(fault) // max(args.limit - want_clean, 1))
        qs = (clean[:want_clean] + fault[::step])[:args.limit]
        qs.sort(key=lambda q: (q["video"], q["grounding"]["action"]))
        print(f"  sample of {len(qs)}: {want_clean} clean, {len(qs)-want_clean} fault, "
              f"across {len({q['video'] for q in qs})} videos")

    if args.questions_only or not args.generate:
        for q in qs:
            print(f"\n[{q['video']}] {q['question']}")
            for l in q["facts"].splitlines():
                print(f"    {l}")
        if not args.generate:
            print("\n(no model called -- pass --generate for answers)")
        return 0

    system_prompt = extract_system_prompt(Path(args.system_prompt))
    print(f"system prompt: {args.system_prompt} ({len(system_prompt)} chars)")
    processor = model = None
    if args.backend == "transformers":
        processor, model = load_text_model(args.model_id, args.device_map)

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    sink = (out_dir / "qa_records.jsonl").open("w", encoding="utf-8")
    label = args.ollama_model if args.backend == "ollama" else args.model_id
    for i, q in enumerate(qs, 1):
        qa, raw, attempts, errs = None, "", 0, []
        while attempts <= args.max_retries:
            attempts += 1
            user = USER_PROMPT.format(question=q["question"], facts=q["facts"],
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
                    qa = parsed[0]
                    break
                errs.append(f"schema_mismatch: {type(parsed).__name__}")
            except Exception as exc:  # noqa: BLE001
                errs.append(f"{type(exc).__name__}: {exc}")
        status = "valid" if qa else "rejected"
        print(f"  [{i}/{len(qs)}] {q['video']} {q['grounding']['action_name'][:22]:22s} "
              f"{status}" + (f"  ({len(str(qa.get('answer','')).split())} words)"
                             if qa else ""))
        rec = {"qa_id": f"rarp_{q['video']}_{q['grounding']['action']}",
               "dataset": "SAR-RARP50", "video": q["video"], "trial_id": q["video"],
               "task": "RARP_suturing", "question_kind": q["kind"], "span": q["span"],
               "generation_mode": "annotation_only_locate_binary_error",
               "answer_schema": "split", "grounding": q["grounding"],
               "facts_shown_to_model": q["facts"], "answer_guidance": q["guidance"],
               "qa": [qa] if qa else None, "validation_status": status,
               "validation_error": errs[-1] if errs and not qa else None,
               "model": {"model_id": label, "backend": args.backend,
                         "attempts": attempts, "raw_output": raw if not qa else None,
                         "system_prompt_path": args.system_prompt}}
        sink.write(__import__("json").dumps(rec, ensure_ascii=False) + "\n")
        sink.flush()
    sink.close()
    print(f"\nwrote {out_dir / 'qa_records.jsonl'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
