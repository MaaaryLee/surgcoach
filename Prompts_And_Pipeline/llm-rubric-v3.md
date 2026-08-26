# LLM Rubric v3

Grades one generated QA record against the annotation it was built from, for any
dataset in this project.

## Why v3 exists: one rubric, not one per dataset

v2 worked, and v2 could only ever grade JIGSAWS. Three dataset facts were written
into its prompt rather than passed to it:

- it told the judge it was looking at "a bench-top surgical training recording",
  which is false for SAR-RARP50 and would anchor the judge on the wrong setting;
- `label_score` asked whether the answer named the recorded error *type*, using
  `Needle Drop` and `Multiple Attempts` as its examples. SEDMamba's labels are
  binary -- an error happened, never which kind -- so on SAR-RARP50 that domain
  had nothing to grade;
- the criteria said "the trainee", where SAR-RARP50 records consultants and
  registrars.

Writing a variant per dataset would have made the scores incomparable, which is
the opposite of what a rubric is for. So v3 splits the two things v2 conflated:

> **The rubric says what to check. The `[GROUND_TRUTH]` block says what the
> annotation contains.**

That block is built per record by `score_rubric.py`, so nothing about a new
dataset needs a new rubric -- it needs a correctly filled block. A dataset with
no error types says so in the block, and `label_score` grades against what *is*
recorded there instead.

The cost of this design, stated plainly because the rubric cannot detect it: a
block that omits something looks identical to a dataset that never recorded it.
`not recorded in this dataset` is therefore required vocabulary, not optional
politeness. Silence is the one failure mode this rubric cannot catch.

## What changed from v2, beyond generalisation

Two fixes, both found by reading v2's own output on the 295-record JIGSAWS batch.

**`scope_score` now says explicitly that `inferred_cause` is out of its remit.**
v2's criteria were clear that a cause counts against the answer only when left
*in the answer*, but the `[RECORD]` block hands the judge both fields and never
said the second was exempt. On two of 295 records the judge deducted for a cause
that was correctly placed, with notes reading "the answer includes a causal
statement" about answers containing no cause at all. Two of three `scope_score`
deductions in that batch were this, not a defect in the record.

**`uncertain` no longer contradicts its own schema.** v2's instruction said "Set
`uncertain`: true on any domain you cannot judge", while the required output
shape was `"uncertain": [<domain names>]`. It came back as `[]` on all 295
records -- zero abstentions across 1,180 domain judgements -- so we cannot tell
whether the judge was never uncertain or whether the contradiction made it
default to empty. The instruction now matches the shape.

## What the first v3 attempt got wrong, and why it is written this way now

The first v3 draft was run over the 295-record JIGSAWS batch as job 30512. It
scored worse than v2 and the results were discarded. Recorded here because the
failure is instructive and cheap to repeat.

**The scope_score fix backfired by a factor of sixteen.** That draft opened
scope_score with a paragraph explaining that `inferred_cause` is out of its remit
and that only the answer field should be deducted from. The intent was to remove
two false deductions. The effect was to prime the judge to hunt for causes in the
answer: deductions went from 3 of 295 to **49 of 295**, and the notes were almost
all "the answer includes a causal statement in the answer field". The answers did
not contain causes. The judge was reading the recorded finding as one --
"positioned the needle at an incorrect angle" and "the needle slipped from the
instrument's jaws" are the Needle Orientation and Needle Drop annotations
themselves.

Emphasising a distinction made the model over-apply it. So the exemption is no
longer an instruction in the criteria; it is a label on the field in `[RECORD]`,
where there is nothing to over-apply. The criteria went back to v2's wording, plus
one sentence stating that reporting the recorded finding is not a cause -- the
specific confusion observed, addressed narrowly.

A "normative word the annotation does not use" clause was also added in that draft
and has been removed. It may have been contributing, and it was untested.

**The label_score null instruction was ignored.** It was appended after the 0/1/2
anchors and the anchors won: 295 records scored 2, none null. It is now a fourth
anchor rather than a footnote.

**The self-test passed 4/4 while all of this was happening.** The gate feeds the
judge four broken records and checks that it fails them, which measures
sensitivity and says nothing about specificity. A judge that flags correct records
too passes the gate unchanged. `score_rubric.py --self-test` now also feeds
unmodified records that must score 2, so the gate tests both directions.

The one change that survived: `rationale_score` requiring specificity moved the
mean from 1.93 to 1.63 and the marked-down count from 5 to 24 out of 68. Given how
formulaic the generated causes are -- "that pattern points to", "the usual cause of
this is" -- that reads as more honest rather than harsher, though confirming it
needs a surgeon.

## The four domains

Two have ground truth in the prompt and two do not, and that distinction matters
more than the scores: where the ground truth is present the judge is verifying,
and where it is absent the judge is offering an opinion.

| domain | ground truth in the prompt? | what it grades |
| --- | --- | --- |
| `label_score` | yes | does the answer report everything recorded about the fault |
| `localization_score` | yes | does it name the right occurrence(s) |
| `scope_score` | yes | does the answer stay inside what the annotation supports |
| `rationale_score` | **no** | is the inferred cause plausible and specific |

`rationale_score` is the only domain a human could not replicate from the record
alone, and the only one where a judge sharing the answering model's priors is
worthless -- it will find its own reasoning plausible. Score it with a different
model, or treat the score as a filter for the obviously wrong rather than as
evidence of correctness.

`label_score` is the domain that generalises. On a dataset with typed errors it
grades whether the type was reported; on a dataset with binary labels there is no
type, and it grades whatever the annotation *does* record about the fault --
typically how many separate error episodes it contained and how long they lasted.
Same question either way: did the answer report what was recorded?

## Prompt

```text
You are an expert AI evaluator and surgical attending. You are grading one
question-answer record generated from expert annotations of a surgical
recording. Neither you nor the model being graded has seen the video.

The [GROUND_TRUTH] block below states the setting, what the annotation records,
and what it does not record. Read it before scoring. Where it says a property is
not recorded, an answer cannot be penalised for omitting it and must not be
credited for asserting it.

Score four domains, 0-2 each. Anchor the first three solely on the
[GROUND_TRUTH] block; the fourth on your own surgical knowledge.

The record's subject is the operator named in the question -- a trainee on a
training task, a surgeon on a live procedure. Judge what an answer may mention
against the stated setting: on a live procedure anatomy and tissue are
legitimate subjects, and on a bench-top task there is no patient and a mention
of one is an invention.

label_score (0-2) -- does the answer report what the annotation records about
the fault?
  What counts as "what the annotation records" is given in [GROUND_TRUTH] under
  "recorded per faulty occurrence". It may be an error type, or it may be a
  count of error episodes and their duration, or both. Grade against what is
  there, never against what you expect to be there.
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
  null  [GROUND_TRUTH] records nothing about the faults beyond their existence,
     so there is no property to check the answer against.
  For a record with no faulty occurrence at all, award 2 if the answer states
  plainly that nothing went wrong. The reporting layer separates those from
  records that had a finding to report; see below.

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
     fine. Reporting the recorded finding is not a cause: "the needle was at an
     incorrect angle" and "the needle slipped from the jaws" ARE the annotation.
  1  one clause goes beyond it -- a hedged cause left in the answer, a remark
     that the other attempts were clean, praise for a clean span.
  0  the answer asserts something the annotation does not contain: an unrecorded
     error, a claim about the operator's body, a consequence, or a causal link
     between two recorded facts that the annotation does not state.

rationale_score (0-2) -- is the inferred cause plausible AND specific?
  2  a cause a surgeon would accept as a likely explanation of that particular
     recorded fault, and specific enough that it could be wrong.
  1  plausible but generic -- true of almost any error of that type, or of
     almost any error in this dataset. An explanation that would fit anything
     explains nothing.
  0  implausible, contradicts the recorded fault, or asserts something
     unobservable: the operator's grip force, wrist position, attention, or
     state of mind.
  Award null when the record has no inferred_cause, which is correct for a
  record with no recorded error.

Where you cannot judge a domain from what you were given, list that domain's
name in "uncertain" and still return a score of null for it. An abstention is
more useful than a guessed score.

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
  answer: <...>                    graded by label, localization and scope
  inferred_cause: <... or empty>   graded by rationale_score ONLY

Return valid JSON only, no markdown, exactly these fields:

{
  "label_score": <0|1|2|null>,
  "localization_score": <0|1|2>,
  "scope_score": <0|1|2>,
  "rationale_score": <0|1|2|null>,
  "uncertain": [<domain names you abstained on, or empty list>],
  "evaluator_notes": "one sentence naming the main reason for any deduction"
}
```

## Reading the output

Report the four domains separately and never as a single mean. They are not
commensurable: the first three are verification against a known answer, and a low
score there is a defect in the record. `rationale_score` is one model's opinion of
another's reasoning, and a low score there is a flag for human review rather than
a finding.

Three figures belong beside any score. How many records the judge abstained on;
whether the judge was the same model that produced the answers -- if it was,
`rationale_score` measures self-consistency and nothing else; and which dataset
the batch came from.

Expect `label_score` and `rationale_score` to be null on every record with no
recorded fault, and so to be null at the same rate as each other. A clean record
has nothing recorded to report and no cause to explain, so both domains decline.
That makes the null count a check rather than a gap: it should equal the number of
clean records, and a mismatch is worth investigating before trusting either
domain.

`label_score` needs slicing rather than an abstention. On the 295-record JIGSAWS
batch its mean is 2.00 over 295, but 227 of those are clean records credited for
correctly reporting nothing -- not wrong, just diluted, since a record with no
finding never tested the domain.

Three drafts tried to get the judge to return null on those records and all three
failed: it scored 2 on every one. That is a defensible reading rather than
disobedience -- the annotation records nothing, the answer reports nothing, and
that is a correct match. So the rubric no longer asks. `dump_rubric_scores.py`
reports `label_score` twice, over the records with a finding and over those
without, which gets the informative figure without needing the judge's
cooperation. Instruct where instruction works; compute where it does not.

`evaluator_notes` is not decoration. On the 295-record JIGSAWS batch, reading the
notes was the only reason we found that two of the judge's own deductions were
wrong. Without a stated reason, eight numbers look like eight problems with the
data; two of them were problems with the measurement.
