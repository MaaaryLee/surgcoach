# Rubric History

Why each rubric version exists, and what the ones that failed got wrong. This file
holds the archaeology so `llm-rubric-v4.md` can say what to check and stop.

That split is itself a lesson. v3 opened with roughly 90 lines of history before it
named a single criterion, and the first reader outside the person who wrote it said
it was "super difficult to understand". A rubric other people have to apply is a
spec. The reasoning behind it is worth keeping and belongs somewhere else.

Read this when changing the rubric. Every entry below is a change someone would
plausibly try again.

## Versions at a glance

| version | domains | what it added |
| --- | --- | --- |
| v1.1 | label, evidence, rationale | first draft, written for timestamped answers |
| v2 | label, localization, scope, rationale | dropped the timestamp requirement; added scope |
| v3 | same four | one rubric for all datasets, via a `[GROUND_TRUTH]` block |
| v3 draft 1 | same four | **discarded** -- scored worse than v2, see below |
| v4 draft 1 | label, localization, scope + `cause_check` | **discarded** -- scope contaminated, see below |
| v4 | same, split across two prompts | the cause moved out of the answer prompt |

## v1.1 to v2: a rubric can punish the design it was written for

v1.1 had an `evidence_score` that required the answer to cite a timestamp. The
question design then changed deliberately: the `locate` form withholds the clock,
because finding the moment is the task being tested. Applied unchanged, v1.1 would
have scored a correct batch near zero on a third of its weight.

Nothing was wrong with v1.1 when it was written. It aged out. **A rubric inherited
from an earlier question design has to be re-read against the current one before it
is run**, and that check is cheap compared to the report it invalidates.

v2 replaced `evidence_score` with `localization_score` (which occurrence, no
timestamp needed) and added `scope_score`, since the answer/cause split had just
been introduced and nothing was checking that answers stayed on their side of it.

## v2 to v3: dataset facts belong in the data, not the rubric

v2 worked and could only ever grade JIGSAWS. Three dataset facts were written into
its prompt rather than passed to it:

- it told the judge it was looking at "a bench-top surgical training recording",
  false for SAR-RARP50 and enough to anchor the judge on the wrong setting;
- `label_score` asked whether the answer named the recorded error *type*, using
  `Needle Drop` and `Multiple Attempts` as examples. SEDMamba's labels are binary,
  so on SAR-RARP50 that domain had nothing to grade;
- the criteria said "the trainee", where SAR-RARP50 records consultants and
  registrars.

A variant per dataset would have made the scores incomparable, which is the
opposite of what a rubric is for. v3 split the two things v2 conflated: the rubric
says what to check, the `[GROUND_TRUTH]` block says what the annotation contains.

v3 also fixed a self-contradiction: v2 said "set `uncertain`: true on any domain
you cannot judge" while the required output shape was a list of domain names. It
came back `[]` on all 295 records -- zero abstentions across 1,180 domain
judgements -- so we cannot tell whether the judge was never uncertain or whether
the contradiction made it default to empty.

## The discarded v3 draft: emphasis backfires

The first v3 draft ran over the 295-record JIGSAWS batch as job 30512. It scored
worse than the v2 it replaced and the results were thrown away. Kept here because
the failure is cheap to repeat.

**The scope fix backfired by a factor of sixteen.** v2's judge had made two false
`scope_score` deductions, penalising a cause that was correctly placed in
`inferred_cause`. So the draft opened `scope_score` with a paragraph explaining
that `inferred_cause` was out of its remit. Deductions went from 3 of 295 to **49
of 295**, and the notes were almost all "the answer includes a causal statement".
The answers contained no causes. The judge was reading the recorded finding as one
-- "positioned the needle at an incorrect angle" and "the needle slipped from the
instrument's jaws" are the Needle Orientation and Needle Drop annotations
themselves.

Explaining a distinction made the model hunt for it. The exemption is therefore not
an instruction in the criteria; it is a label on the field in the `[RECORD]` block,
where there is nothing to over-apply:

    inferred_cause: <...>   graded by cause_check ONLY

Same fact, stated as a property of the field rather than as a rule to enforce. The
criteria went back to v2's wording plus one narrow sentence: reporting the recorded
finding is not a cause. Job 30521 came back at 2 deductions of 295.

A "normative word the annotation does not use" clause was also added in that draft
and removed with it. It may have contributed, and it was untested.

**A second lesson from the same run.** The `label_score` null instruction was
ignored, because it was appended after the 0/1/2 anchors and the anchors won: 295
records scored 2, none null. Three drafts tried this and all three failed. The
split now happens at report time in `dump_rubric_scores.py`, which slices
`label_score` over records with a finding and records without. **Instruct where
instruction works; compute where it does not.**

**The self-test passed 4/4 while all of this was happening.** The gate fed the
judge four broken records and checked it failed them, which measures sensitivity
and says nothing about specificity. A judge that also flags correct records passes
it unchanged -- which is exactly what was happening. `score_rubric.py --self-test`
now also feeds unmodified records that must score full marks, so the gate tests
both directions, and it exits 2 rather than 1 when the judge runs and fails, so a
model that never loaded cannot be misreported as a rubric problem.

## v3 to v4: the rationale score was one bit, and not about the data

v3's fourth domain, `rationale_score`, asked whether the inferred cause was
"plausible AND specific", 0-2. Over the 295-record JIGSAWS batch (job 30521,
judge `google/gemma-3-27b-it`):

| value | records |
| --- | --- |
| null | 227 |
| 2 | 43 |
| 1 | 25 |
| 0 | 0 |

Two of three levels were used, and **24 of the 25 deductions gave the same
reason**: "plausible but generic". The 25th was a scope observation misfiled into
the rationale note. A 0-2 scale covering 23% of the batch was carrying one bit, and
that bit was not about correctness -- every cause was judged plausible.

It was also measuring our own generator rather than the data. Causes are built by
assigning a hedge per record by hash, so of 68 causes, ten open "This is what
happens when" and eight open "The usual cause of this". The judge was detecting the
hedge bank.

So v4 splits the question three ways by what can actually answer it:

- **Plausibility is not machine-checkable, so it is not asked.** A cause that is
  plausible and wrong is indistinguishable from one that is plausible and right
  from inside the annotation, because the annotation records no causes at all.
  Only a surgeon separates them. Removing the number removes something that read
  like evidence of correctness and was not.
- **Genericity is computable, so it is computed.** `scripts/cause_genericity.py`
  measures shared openings and cross-record phrase reuse with no judge and no
  run-to-run variance, and reports it against the generator.
- **Three rules are left, and rules have decidable answers.** `cause_check`
  returns `ok`, `unobservable`, `contradicts`, or `advice`.

`unobservable` is the one that earns its place. Rule 3.5 in `qa-design-rules.md`
forbids claims about grip force, wrists, tremor, posture or state of mind, in the
inference field too, and a hedge does not license one. v3's judge was spending its
attention on genericity instead: "That pattern points to hesitation" scored 1 for
being generic, when the actual defect is that nobody observed hesitation.

## The scope/cause boundary, three failures and what finally held

This is the same bug three times. Recorded together because the first two fixes
were wording changes and both of them failed, which is the actual lesson.

`scope_score` grades the answer. `cause_check` grades `inferred_cause`. A cause
correctly placed in its own field must not cost the answer anything. Every time
both fields have reached the judge in one prompt, it has deducted the second from
the first.

| run | scope deductions of 295 | what had just changed |
| --- | --- | --- |
| v2 (job 30489) | 2 | nothing -- both were the judge reading a recorded finding as a cause |
| v3 draft 1 (job 30512) | **49** | a paragraph in scope_score exempting `inferred_cause` |
| v3b (job 30521) | 2 | that paragraph removed; the field labelled in `[RECORD]` instead |
| v4 draft 1 (job 31540) | **21** | `cause_check` added, spelling out the cause rules |

**Attempt 1 failed by explaining.** The v3 draft opened `scope_score` with a
paragraph saying `inferred_cause` was out of its remit. Deductions went 3 to 49,
with notes reading "the answer includes a causal statement" about answers
containing no cause. Explaining a distinction taught the judge to hunt for it.

**Attempt 2 appeared to work.** Removing the paragraph and instead labelling the
field in the `[RECORD]` block brought it back to 2. That looked like the fix:
state the fact as a property of the field, with nothing to over-apply.

**Attempt 3 showed attempt 2 had not fixed anything.** v4 added `cause_check`,
which enumerates what makes a cause bad -- advice, mental states, contradiction.
The `scope_score` criteria were **byte-identical to v3b's**, and deductions went
from 2 to 21. All 21 were the judge charging the answer for something in the
cause. 18 double-counted a cause `cause_check` had already flagged. Zero were
genuine. The notes say it plainly: "the inferred cause offers advice on how to
avoid the error", "the inferred cause speculates about the trainee's mental
state".

So the label never worked. It held only while nothing else in the prompt drew
attention to causes, and it failed the moment something did. Describing cause
defects anywhere in the prompt is enough, even in a different section about a
different field.

**What held: the answer prompt no longer contains a cause.** v4 makes two calls.
Prompt A grades the answer and is not given the `inferred_cause` field. Prompt B
grades the cause and is not given the answer. `scope_score` cannot deduct for a
cause it was never shown. Prompt A's opening instruction was also cut back to
"You are grading the answer field. Nothing else is your business here" -- an
earlier line still told it to apply a rule check to the cause, which planted the
idea the split exists to remove.

Prompt B runs only on records carrying a cause, 68 of 295 here, so two prompts
cost about 23% more than one rather than double.

**The rule this yields.** Wording cannot reliably stop a model from applying a
criterion to adjacent material. Where two things must be graded by different
standards and confusing them is the failure mode, **separate the inputs rather
than the instructions.** Text the model cannot see is the only instruction it
cannot misapply.

A footnote on measurement. The self-test passed 7 of 7 on the contaminated run,
and both new cause cases returned the correct rule word. It tests one record at a
time and cannot see a bias that only shows up as a rate across a batch. It caught
nothing here, and comparing the scope deduction count against the previous run is
what did. **Always diff the domain distributions against the last run, not just
the gate.**

### What v4 does not fix

`inferred_cause` still ships in the records and still has no ground truth. v4 stops
producing a number that obscures that, which is not the same as resolving it. For
the benchmark direction -- where every sample has to stand up as ground truth --
there is a decision nobody has made yet: whether `inferred_cause` belongs in an
evaluation set at all, or whether it is a separate coaching-oriented field that no
reported metric touches. That is a call for Yulu and Gedas, and it is a data
question, not a rubric question.
