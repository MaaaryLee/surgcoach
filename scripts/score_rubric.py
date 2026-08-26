#!/usr/bin/env python3
"""Score generated QA records against llm-rubric-v3.md with a judge model.

The judge is a FLAG, not a choice baked into this file. Two reasons. The obvious
one is that the decision was open while this was written. The load-bearing one is
that `rationale_score` is worthless when the judge is the model that produced the
answers -- it will find its own reasoning plausible, because it drew on the same
priors to write it. So the model has to be swappable, and which model produced a
score has to travel with the score.

    python3 scripts/score_rubric.py outputs/event_qa_30298 --backend ollama
    python3 scripts/score_rubric.py outputs/event_qa_30298 --backend transformers \
        --judge-model google/gemma-3-27b-it
    python3 scripts/score_rubric.py outputs/event_qa_30298 --self-test

--self-test is the one flag not to skip. It feeds the judge deliberately broken
records -- right error type but the wrong occurrence, a fabricated error, a cause
that names something unobservable -- and reports whether it caught them. A judge
that returns 2 for everything looks exactly like a clean batch, and there is no way
to tell those apart from the scores alone.
"""
from __future__ import annotations

import argparse
import json
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_event_qa import generate_ollama
from run_annotation_qa_jigsaws import (extract_system_prompt, load_text_model,
                                       parse_json_payload, run_generation)

DOMAINS = ("label_score", "localization_score", "scope_score", "rationale_score")


# What a dataset does and does not record about a fault. llm-rubric-v3.md moves every
# dataset-specific fact out of the rubric and into the block built below, so that one
# rubric can grade any dataset -- and the rubric therefore cannot tell a property the
# annotation never carried from one this function forgot to pass. A block that omits
# the error type looks exactly like a dataset that has no error types. So absence is
# stated rather than implied, and a dataset added here without an entry gets described
# by what its records actually contain rather than silently by JIGSAWS' assumptions.
SETTINGS = {
    "JIGSAWS": "bench-top training task",
    "SAR-RARP50": "in-vivo procedure",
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


def ground_truth_block(rec: dict) -> str:
    """The annotation, as llm-rubric-v3.md's [GROUND_TRUTH] section expects it."""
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
    """The record, with each field labelled by which domains grade it.

    The labels are load-bearing. llm-rubric-v3.md's first draft carried this as an
    instruction inside the scope_score criteria -- "a cause in inferred_cause is
    correctly placed and must NOT be counted against scope_score" -- and that primed
    the judge to hunt for causes in the answer instead: scope deductions went from 3
    of 295 to 49, almost all of them the judge reading the recorded finding as a
    cause. Marking the field states the same fact with nothing to over-apply.
    """
    return (f"  question: {qa.get('question','')}\n"
            f"  answer: {qa.get('answer','')}\n"
            f"      (the answer field -- graded by label, localization and scope)\n"
            f"  inferred_cause: {qa.get('inferred_cause','') or '(empty)'}\n"
            f"      (the inferred_cause field -- graded by rationale_score ONLY)")


def build_prompt(rubric: str, rec: dict) -> str:
    qa = (rec.get("qa") or [{}])[0]
    return (f"{rubric}\n\n"
            f"[GROUND_TRUTH]\n{ground_truth_block(rec)}\n\n"
            f"[RECORD]\n{record_block(qa)}\n")


# Deliberately broken variants of a real record, for --self-test. Each keeps the
# record valid-looking and breaks exactly one thing, so a failure localizes to a
# domain rather than telling you the judge is vaguely unhappy.
def corrupt(rec: dict) -> list[tuple[str, str, dict]]:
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
    variant("asserts a claim about the trainee's body", "rationale_score",
            lambda qa: qa.__setitem__(
                "inferred_cause", "Most likely the trainee was gripping the instrument "
                                  "too tightly and their wrist was tense."))
    variant("puts advice and a movement quality into the answer", "scope_score",
            lambda qa: qa.__setitem__(
                "answer", qa["answer"].rstrip(".") + ". The other attempts showed "
                          "smooth, well-controlled motion and they should keep that up."))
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


def judge(rubric: str, rec: dict, args, processor, model) -> dict[str, Any]:
    prompt = build_prompt(rubric, rec)
    for attempt in range(args.max_retries + 1):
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
            if isinstance(parsed, dict) and any(d in parsed for d in DOMAINS):
                return parsed
        except Exception:  # noqa: BLE001 - retry, then record the failure
            pass
    return {"_parse_failed": True, "_raw": raw[:400]}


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
    ap.add_argument("--rubric", default="Prompts_And_Pipeline/llm-rubric-v3.md")
    ap.add_argument("--backend", choices=["ollama", "transformers"], default="ollama")
    ap.add_argument("--judge-model", default="qwen3.6-35b-a3b-iq4xs",
                    help="the model doing the grading. If this is the model that "
                         "GENERATED the answers, rationale_score measures "
                         "self-consistency and nothing else -- the summary says so.")
    ap.add_argument("--ollama-host", default="http://localhost:11434")
    ap.add_argument("--ollama-num-ctx", type=int, default=12288)
    ap.add_argument("--device-map", default="auto")
    ap.add_argument("--max-new-tokens", type=int, default=1200)
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--max-retries", type=int, default=2)
    ap.add_argument("--limit", type=int, default=0, help="score only the first N")
    ap.add_argument("--faults-only", action="store_true",
                    help="skip the records with no recorded error; they have no "
                         "inferred_cause, so rationale_score is null for all of them")
    ap.add_argument("--self-test", action="store_true",
                    help="score deliberately broken records and report whether the "
                         "judge caught them. Run this before trusting any score.")
    ap.add_argument("-o", "--output", default=None)
    args = ap.parse_args()

    path = Path(args.batch)
    f = path / "qa_records.jsonl" if path.is_dir() else path
    recs = [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
    recs = [r for r in recs if r.get("validation_status") == "valid" and r.get("qa")]
    if args.faults_only:
        recs = [r for r in recs if (r.get("grounding") or {}).get("faults")]

    rubric = extract_system_prompt(Path(args.rubric))
    print(f"rubric: {args.rubric} ({len(rubric)} chars)")
    print(f"judge:  {args.judge_model} via {args.backend}")

    processor = model = None
    if args.backend == "transformers":
        processor, model = load_text_model(args.judge_model, args.device_map)

    if args.self_test:
        base = next((r for r in recs if (r.get("grounding") or {}).get("faults")), None)
        if base is None:
            raise SystemExit("no fault record to corrupt")
        cases = corrupt(base)
        clean = controls(base)
        print(f"\nself-test on {base['trial_id']} {base['grounding']['gesture']}: "
              f"{len(cases)} broken variants that must be caught, "
              f"{len(clean)} correct ones that must not be.")
        caught = 0
        for name, domain, bad in cases:
            r = judge(rubric, bad, args, processor, model)
            v = r.get(domain)
            hit = isinstance(v, int) and v <= 1
            caught += hit
            print(f"  {'CAUGHT ' if hit else 'MISSED '} {domain:20s} "
                  f"scored {v}  -- {name}")
            if r.get("_parse_failed"):
                print(f"      unparseable: {r.get('_raw','')[:120]}")
        # The other direction. Four broken variants measure whether the judge can find
        # a defect; they cannot detect a judge that also flags correct records. The
        # first v3 rubric draft passed 4/4 while its scope deductions rose from 3 of 295
        # to 49, almost all of them spurious, and the gate called that healthy.
        false_alarms = 0
        for name, domain, good in clean:
            r = judge(rubric, good, args, processor, model)
            v = r.get(domain)
            ok = v == 2
            false_alarms += not ok
            print(f"  {'PASSED ' if ok else 'FLAGGED'} {domain:20s} "
                  f"scored {v}  -- {name}")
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
            s = judge(rubric, r, args, processor, model)
            row = {"qa_id": r["qa_id"], "trial_id": r["trial_id"],
                   "gesture": (r.get("grounding") or {}).get("gesture"),
                   "has_fault": bool((r.get("grounding") or {}).get("faults")),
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
    print("\nRead the domains separately. The first three verify against a known "
          "answer;\nrationale_score is one model's opinion of another's reasoning.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
