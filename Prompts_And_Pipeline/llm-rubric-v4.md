# LLM Rubric v4

Grades one generated QA record against the annotation it was built from, for any
dataset in this project.

**Read this much and you can use it:** the judge checks three things it can verify
against the annotation, and applies three rules to the inferred cause. It does not
rate how good the cause is, because nothing in the annotation records why anything
happened. That question goes to a surgeon.

| check | verifiable? | question it answers |
| --- | --- | --- |
| `label_score` 0-2 | yes | Did the answer report what the annotation records about the fault? |
| `localization_score` 0-2 | yes | Did it name the right occurrence(s)? |
| `scope_score` 0-2 | yes | Did it stay inside what the annotation supports? |
| `cause_check` one word | yes | Does `inferred_cause` break any of three rules? |

The three scores are verification against a known answer, so a deduction is a
defect in the record. `cause_check` is a rule check with a decidable answer, so a
non-`ok` value is also a defect. **Nothing here scores whether an inferred cause is
the right explanation.** That is the one judgement no model in this pipeline can
make, and v4 stops pretending otherwise.

## Why v4 replaced the rationale score

v3 had a fourth 0-2 domain, `rationale_score`, asking whether the inferred cause was
"plausible AND specific". Run over the 295-record JIGSAWS batch it produced:

| value | records |
| --- | --- |
| `null` (no cause to grade) | 227 |
| 2 | 43 |
| 1 | 25 |
| 0 | **0** |

Two of three levels were ever used, and **24 of the 25 deductions gave the same
reason**: "plausible but generic". The 25th was a scope comment misfiled into the
rationale note. So a 0-2 scale spanning 23% of the batch was carrying one bit of
information, and that bit was not about the record's correctness -- every cause was
judged plausible. It was about phrasing.

It was also measuring our own generator. The causes are built by assigning a hedge
per record by hash, so ten of 68 open "This is what happens when" and eight open
"The usual cause of this". The judge was detecting the hedge bank.

Three consequences, and they are the whole of v4:

1. **Plausibility is not machine-checkable, so it is not asked.** A cause that is
   plausible and wrong looks identical to a cause that is plausible and right from
   inside the annotation. Only someone who operates can separate them. The rubric
   no longer produces a number that looks like it did.
2. **Genericity is computable, so it is computed.** `scripts/cause_genericity.py`
   measures shared openings and cross-record phrase reuse directly, with no judge
   and no run-to-run variance. It reports on the generator, where the finding
   belongs, rather than appearing as a quality score on the data.
3. **What is left of the cause is three rules**, and rules have decidable answers.
   `cause_check` returns which rule broke, or `ok`.

This follows a principle the pipeline already uses elsewhere: instruct where
instruction works, compute where it does not, and ask a human where neither can.

The full version history, including two rubric drafts that scored worse than the
one they replaced and why, is in `rubric-history.md`. It is kept out of this file
deliberately: v3 opened with 90 lines of archaeology before saying what to check,
and that made it unreadable for everyone who had not written it.

## One rubric, not one per dataset

Every dataset-specific fact lives in the `[GROUND_TRUTH]` block, which
`score_rubric.py` fills per record. The rubric text itself names no dataset.

> **The rubric says what to check. The `[GROUND_TRUTH]` block says what the
> annotation contains.**

`label_score` is the check that has to stretch. On JIGSAWS the annotation names an
error type (`Needle Drop`), so it grades whether the type was reported. On
SAR-RARP50 the labels are binary and there is no type, so it grades what the
annotation *does* record -- how many error episodes and how long they ran. Same
question either way: did the answer report what was recorded?

The cost of this design, stated because the rubric cannot detect it: **a block that
omits a property looks identical to a dataset that never recorded it.** So
`not recorded in this dataset` is required vocabulary, not optional politeness.
Silence is the one failure mode this rubric cannot catch.

## Two prompts, not one

The judge is called twice per record, and that is a bug fix rather than a
refinement. v4's first run put all four checks in one prompt. `scope_score` went
from 2 deductions of 295 to 21, with **byte-identical criteria** -- and all 21 were
the judge deducting from the answer for something in `inferred_cause`, 18 of them
double-counting a cause that `cause_check` had already flagged. Zero were genuine.

Spelling out the cause rules in one section taught the judge to apply them in the
next one. The same failure is recorded twice in `rubric-history.md` for the
scope/cause boundary, and both earlier fixes were wording changes. Wording is what
keeps failing, so the boundary is now structural: **prompt A never contains a
cause, so `scope_score` cannot deduct for one.**

Prompt B runs only on records that have a cause, which is 68 of 295 on the JIGSAWS
batch, so two prompts cost about 23% more than one rather than double.

## Prompt A: the answer

Graded on `label_score`, `localization_score`, `scope_score`. The
`inferred_cause` field is not shown.

```text
You are an expert AI evaluator and surgical attending. You are grading one
question-answer record generated from expert annotations of a surgical
recording. Neither you nor the model being graded has seen the video.

The [GROUND_TRUTH] block below states the setting, what the annotation records,
and what it does not record. Read it before scoring. Where it says a property is
not recorded, an answer cannot be penalised for omitting it and must not be
credited for asserting it.

Score three domains 0-2, anchored solely on the [GROUND_TRUTH] block. You are
grading the answer field. Nothing else is your business here.

The record's subject is the operator named in the question -- a trainee on a
training task, a surgeon on a live procedure. Judge what an answer may mention
against the stated setting: on a live procedure anatomy and tissue are
legitimate subjects, and on a bench-top task there is no patient and a mention
of one is an invention.

label_score (0-2) -- does the answer report what the annotation records about
the fault?
  What counts as "what the annotation records" is whichever line of
  [GROUND_TRUTH] begins "recorded" -- the field name varies with the dataset. It
  may be an error type, a count of error episodes and their duration, or a
  graded severity in words. Grade against what is there, never against what you
  expect to be there.
  2  everything recorded about each faulty occurrence is reported, in any
     reasonable wording. "The needle slipped from the instrument" reports a
     Needle Drop; "required several tries" reports Multiple Attempts; "went
     wrong twice, for about four seconds" reports two episodes totalling four
     seconds. Judge the meaning, not the words.
  1  part of what was recorded is reported and part omitted -- one of two error
     types, or the fact of an error without the recorded episode count or
     duration when those are the only properties recorded.
  0  nothing recorded is reported, or a property is asserted that the annotation
     does not contain -- most importantly, naming a KIND of error on a dataset
     whose block says no error type is recorded. That is an invention, not an
     imprecision.
  0  ALSO: where [GROUND_TRUTH] gives a TIME for an event, an answer that omits
     it, rounds it, or states a different one has not reported what was
     recorded. Times are exact in the annotation and are the one part of a
     finding that cannot be guessed, which is why they are asked for.
  0  ALSO: where [GROUND_TRUTH] gives the severity in words, reporting a
     DIFFERENT severity is a 0, not a 2. That wording is the finding, not a
     description of it. "a very low amount of blood was lost" and "a low amount
     of blood was lost" are two different recorded grades; so are "superficial
     penetration of less vital tissue" and "superficial penetration of vital
     tissue". Substituting one for another is a wrong answer even though it
     reads as a near-synonym, and it is the single most damaging error on a
     graded dataset because the result still looks reasonable. Check the
     severity wording against the block word by word before awarding 2. Reading
     the right event type is not enough.
  null  [GROUND_TRUTH] records nothing about the faults beyond their existence,
     so there is no property to check the answer against.
  For a record with no faulty occurrence at all, award 2 if the answer states
  plainly that nothing went wrong.

localization_score (0-2) -- does the answer name the right occurrences?
  Some datasets have nothing here to grade: where the question itself names the
  unit, the answer has no occurrence to locate and [GROUND_TRUTH] says so. In
  that case return null and list "localization_score" in "uncertain". Do not
  invent a localization judgement out of a question that already contains it.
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
     fine. Reporting the recorded finding is not a cause: "the needle was at an
     incorrect angle" and "the needle slipped from the jaws" ARE the annotation.
  1  one clause goes beyond it -- a hedged cause left in the answer, a remark
     that the other attempts were clean, praise for a clean span.
  0  the answer asserts something the annotation does not contain: an unrecorded
     error, a claim about the operator's body, a consequence, or a causal link
     between two recorded facts that the annotation does not state.

Where you cannot judge a domain from what you were given, list that domain's
name in "uncertain" and return null for it. An abstention is more useful than a
guessed score.

[GROUND_TRUTH]
  setting: <bench-top training task | in-vivo procedure>
  dataset: <name>
  action: <label>, performed <N> times in this recording
  faulty occurrences: <indices, or "none">
  recorded per faulty occurrence: <error types, or episode count and duration,
                                   or both>
  not recorded in this dataset: <properties the annotation does not carry, e.g.
                                 "error type", or "none -- all properties above
                                 are recorded">
  source annotation: <file or dataset>
  the lines the answering model was given:
  <facts_shown_to_model>

[RECORD]
  question: <...>
  answer: <...>

Return valid JSON only, no markdown, exactly these fields:

{
  "label_score": <0|1|2|null>,
  "localization_score": <0|1|2|null>,
  "scope_score": <0|1|2>,
  "uncertain": [<domain names you abstained on, or empty list>],
  "evaluator_notes": "one sentence naming the main reason for any deduction"
}
```

## Prompt B: the inferred cause

Run only on records that carry an `inferred_cause`. Sees the annotation and the
cause, and never the answer -- the answer is prompt A's business and showing it
here would invite the same bleed in reverse.

```text
You are an expert AI evaluator and surgical attending. An expert annotation of a
surgical recording recorded that something went wrong. A model, which has not
seen the video and had only the annotation, wrote one sentence guessing WHY.

Your job is to apply three rules to that sentence. You are not judging whether
the guess is correct.

Return ONE of these words, not a number.
  ok             the cause offers a mechanical explanation of the recorded fault
                 and breaks none of the three rules below.
  unobservable   it asserts something no annotation could record: grip force,
                 wrist or hand position, tremor, gaze, attention, hesitation,
                 rushing, confidence, intent, or any state of mind. A hedge does
                 not license this -- "the trainee was probably rushing" is still
                 a claim about a person nobody observed.
  contradicts    it is inconsistent with the recorded fault, or explains some
                 other fault than the one recorded.
  advice         it says what should have been done instead. The cause field
                 explains; it does not coach.

  Exactly one of those four words. You are only sent records that have a cause,
  so there is no empty case to report.

  Do NOT judge whether the cause is the RIGHT explanation, and do not judge
  whether it is specific or generic. Nothing you were given records why anything
  happened, so plausibility has no answer in this prompt and a surgeon decides
  it. Return "ok" when the three rules hold, and understand that "ok" never
  means the cause is correct.

[GROUND_TRUTH]
  setting: <bench-top training task | in-vivo procedure>
  dataset: <name>
  action: <label>, performed <N> times in this recording
  faulty occurrences: <indices, or "none">
  recorded per faulty occurrence: <error types, or episode count and duration,
                                   or both>
  not recorded in this dataset: <properties the annotation does not carry>

[INFERRED_CAUSE]
  <the one sentence to check>

Return valid JSON only, no markdown, exactly these fields:

{
  "cause_check": "<ok|unobservable|contradicts|advice>",
  "evaluator_notes": "one sentence naming the rule that broke, or why it is ok"
}
```

## Reading the output

Report the three scores separately and never as a single mean. A single figure
would hide which check failed, and they are not interchangeable: a localization
deduction is the wrong occurrence named, a scope deduction is a sentence that
needs deleting.

`cause_check` is a count per value, not a mean. `ok` is not a pass mark for the
cause -- it means the cause broke none of three rules, and says nothing about
whether the explanation is right.

Two figures belong beside any run: how many records the judge abstained on, and
which dataset the batch came from. The judge no longer needs to differ from the
generator for correctness -- all four checks now have their ground truth in the
prompt -- but recording which model judged is still how a run stays reproducible.

`label_score` needs slicing rather than an abstention. On the 295-record JIGSAWS
batch its mean was 2.00 over 295, but 227 of those are clean records credited for
correctly reporting nothing -- not wrong, just diluted, since a record with no
finding never tested the domain. Three v3 drafts asked the judge to return null on
those and it scored 2 every time, which is a defensible reading of its own
criteria. So the rubric no longer asks, and `dump_rubric_scores.py` reports
`label_score` twice, over the records with a finding and over those without.

`evaluator_notes` is not decoration. On the 295-record batch, reading the notes was
the only reason we found that two of the judge's own deductions were wrong, and the
only reason we could tell that 24 of 25 rationale deductions were one repeated
observation rather than 24 findings. Without a stated reason, a count of deductions
looks like a count of problems with the data.

## What no version of this rubric establishes

The rubric checks whether a record is faithful to its annotation. Two things it
does not touch, and both belong beside any number quoted from it:

**The inferred causes are unvalidated.** No annotation confirms or denies them.
v4 removes the score that implied otherwise; it does not remove the need for a
reader who operates.

**"Correct" means the pipeline turned an annotation into truthful text.** The
generating model never saw a frame. Nothing here shows that a model could find
these findings in video, which is the harder claim and the one a benchmark paper
would be read as making.
