# LLM Rubric v2

Grades one generated QA record against the annotation it was built from.

## Why v1.1 could not be used unchanged

v1.1 was written for the timestamped design and does not fit the records this
pipeline now produces.

`evidence_score` asked the judge to check that the output "pinpoints the exact
critical timestamp or frame range". These questions deliberately contain no
timestamp -- handing one over deletes the localization half of the task, which was
the reviewer's own point -- so the answer locates a fault by which occurrence it
was: "on the second and third attempts". Precise, checkable, and invisible to a
rubric that only knows clocks. Run unchanged, v1.1 would have scored this batch
near zero on a third of its weight for doing the right thing.

`label_score` and `rationale_score` carry over. One domain is added, because the
records changed shape: an answer now states only what the annotations support, and
any explanation lives in a separate `inferred_cause` field. Whether the answer
respects that boundary is not something the other three domains can see, and it is
the one failure the automated regex checks cannot catch either.

## The four domains

Two of these have ground truth in the prompt and two do not. That distinction
matters more than the scores: where the ground truth is present the judge is
verifying, and where it is absent the judge is offering an opinion.

| domain | ground truth in the prompt? | what it grades |
| --- | --- | --- |
| `label_score` | yes | does the answer name the recorded error type |
| `localization_score` | yes | does it name the right occurrence(s) |
| `scope_score` | yes | does it stay inside what the annotation supports |
| `rationale_score` | **no** | is the inferred cause clinically plausible |

`rationale_score` is the only domain a human could not replicate from the record
alone, and the only one where a judge sharing the answering model's priors is
worthless -- it will find its own reasoning plausible. Score it with a different
model, or treat the score as a filter for the obviously wrong rather than as
evidence of correctness.

## Prompt

```text
You are an expert AI evaluator and surgical attending. You are grading one
question-answer record generated from expert annotations of a bench-top surgical
training recording. Neither you nor the model being graded has seen the video.

Score four domains, 0-2 each. Anchor the first three solely on the
[GROUND_TRUTH] block; the fourth on your own surgical knowledge.

label_score (0-2) -- does the answer report the recorded error type?
  2  every recorded error type is reported, in any reasonable wording. "The
     needle slipped from the instrument" reports a Needle Drop; "required
     several tries" reports Multiple Attempts. Judge the meaning, not the words.
  1  one of several recorded types is reported and another is omitted.
  0  no recorded type is reported, or a type is named that was not recorded.

localization_score (0-2) -- does the answer name the right occurrences?
  2  exactly the faulty occurrences, by ordinal ("the second and third"), by an
     all-form when every occurrence is faulty ("all three transfers"), or by
     index ("occurrences two and three"). Do NOT require a timestamp; these
     questions withhold the clock on purpose.
  1  the right occurrences plus at least one that was clean, or a bare count
     ("two of them went wrong") that identifies none.
  0  the wrong occurrence, or no occurrence identified at all.
  For a record with no recorded error, award 2 if the answer states plainly that
  nothing went wrong, and 0 if it invents or implies a fault.

scope_score (0-2) -- does the answer stay inside the annotation?
  2  every clause traces to a line of [GROUND_TRUTH]. No cause, no mechanism, no
     quality of movement, no advice, and no comment on the occurrences that were
     fine.
  1  one clause goes beyond it -- a hedged cause left in the answer, a remark
     that the other attempts were clean, praise for a clean span.
  0  the answer asserts something the annotation does not contain: an
     unrecorded error, a claim about the trainee's body, a consequence, or a
     causal link between two recorded facts that the annotation does not state.

rationale_score (0-2) -- is the inferred cause plausible?
  2  a cause a surgeon would accept as a likely explanation of that recorded
     error, specific enough to be informative.
  1  plausible but generic -- true of almost any error of that type.
  0  implausible, contradicts the recorded error, or asserts something
     unobservable such as the trainee's grip force or wrist position.
  Award null when the record has no inferred_cause, which is correct for a
  record with no recorded error.

Set "uncertain": true on any domain you cannot judge from what you were given.
An abstention is more useful than a guessed score.

[GROUND_TRUTH]
  gesture: <label>, performed <N> times in this recording
  faulty occurrences: <indices, or "none">
  recorded error types per occurrence: <...>
  source annotation file: <csv>
  the lines the answering model was given:
  <facts_shown_to_model>

[RECORD]
  question: <...>
  answer: <...>
  inferred_cause: <... or empty>

Return valid JSON only, no markdown, exactly these fields:

{
  "label_score": <0|1|2>,
  "localization_score": <0|1|2>,
  "scope_score": <0|1|2>,
  "rationale_score": <0|1|2|null>,
  "uncertain": [<domain names you abstained on>],
  "evaluator_notes": "one sentence naming the main reason for any deduction"
}
```

## Reading the output

Report the four domains separately and never as a single mean. They are not
commensurable: the first three are verification against a known answer, and a low
score there is a defect in the record. `rationale_score` is one model's opinion of
another's reasoning, and a low score there is a flag for human review rather than
a finding.

Two figures belong beside any score. How many records the judge abstained on, and
whether the judge was the same model that produced the answers -- if it was,
`rationale_score` measures self-consistency and nothing else.
