# Question Expansion Plan

Written for Yulu's ask: *"Expand the question set. There are just two directions:
generate more types of question for JIGSAWS, and explore other dataset. Whichever
you feel is easy and confident to do you can do that. You can list what you want
to do next."*

This is that list, with yields measured from the existing 295-record batch rather
than estimated, and with each candidate scored against the one filter Gedas asked
for twice: **can the question be answered without seeing the video?**

## The thing to settle first: the two directions serve different goals

They are not alternatives, and treating them as a choice will cost us a month.

| goal | which direction serves it | ceiling |
| --- | --- | --- |
| "categories of different questions as we designed" | more forms on JIGSAWS | ~370 records total |
| "a few hundred to a few thousand examples" (Gedas) | more datasets | unbounded |

JIGSAWS has 67 usable trials. That is a hard ceiling: even exploiting every
addressable unit, the batch tops out in the high hundreds. So **new question forms
on JIGSAWS cannot get us to scale, and more datasets cannot get us question-type
diversity on their own.** The order below does the cheap one first while the
expensive one is unblocked in the background.

Measured ceiling on JIGSAWS as currently parsed: 295 records over 67 trials, from
1,111 addressable gesture occurrences. One record per (trial, gesture) pair today.

## Direction 1: more question forms on JIGSAWS

Confident, annotations already in hand, pipeline already exists. Yields below are
counted from the 295-record batch, not projected.

All three new forms are **cross-gesture**, which is the gap in what we generate
today: every current record asks about occurrences of one action inside one trial.
Nothing asks a question whose answer requires comparing two actions.

### Worth building

**1a. "During which action did <error type> happen?"** — 36 records

Grounded in the typed error labels plus the gesture transcription. Only generated
where exactly one gesture in that trial carries that error type, so the answer is
unique and checkable against stored indices.

*Survives the LLM-only test.* Nothing in surgical priors says whether a needle
went in at the wrong angle while positioning or while pushing through tissue. The
model has to have the annotation.

**1b. "Which action in this trial had the most mistakes?"** — 22 records

Requires errors in two or more distinct gestures, so the comparison is real.

*Survives the LLM-only test*, same reasoning.

**1c. "Were the mistakes in this trial all the same kind, or different?"** — 16
records

Requires two or more distinct error types in the trial.

*Survives the LLM-only test.* Caveat worth stating up front: JIGSAWS error types
are `Needle Orientation` (96), `Multiple Attempts` (41) and `Needle Drop` (4). With
Needle Drop that rare, this form is effectively binary, and any report should say
so rather than let a reader assume three-way discrimination.

Total: **74 new records**, taking JIGSAWS from 295 to ~370. Estimated one week,
mostly template validation against every label (rule 2.5) and the check-script work
(rule 5.5 — these are structural checks, comparing named units against stored
indices).

### Considered and rejected, with reasons

**"What did the trainee do immediately after X?"** — high yield, and it **fails the
LLM-only test.** Suturing order is strongly predictable from priors: position the
needle, push it through, pull the suture. A model that never saw the video would
score well, which makes the item worthless as a benchmark question and misleading
as evidence. Rejected unless restricted to the non-canonical orderings, which is a
smaller and more interesting set worth measuring separately.

**"How many times did the trainee X?"** — survives the LLM-only test and yields
295+. Rejected as a *coaching* question: it tests counting, not judgement, and the
project is a coaching benchmark. Worth keeping as a small control set to
demonstrate the LLM-only filter works, which is a different purpose and should be
labelled as one.

**"Did the trainee complete all X without error?"** — degenerate. The existing
`locate` form already answers this and more. Adding it inflates the count without
adding a capability being tested.

**Type C skill assessment from GRS subscores (C1/C2/C3/C6/C7).** Already
implemented, and it breaks design rule 1.1: the GRS is a whole-trial score, so no
answer can be localized to a unit. Keep what exists; do not expand it. This is the
part of the question bank least defensible as benchmark ground truth.

## Direction 2: more datasets -- MEASURED 11 September 2026

Yulu asked for Endoscapes or MultiBypass140. I checked both against the real
annotations on the cluster rather than their papers. **MultiBypass140 is the one to
build; Endoscapes largely does not work.**

### MultiBypass140 -- build this next

140 videos from two hospitals, 770,701 frames at 1 fps (214 hours), annotated by
two board-certified surgeons. The adverse-event labels live separately from the
phase/step labels, under `IAE/labels/<centre>/labels/<split>/*_with_iae.pickle`, as
a dict keyed by video ID holding one record per frame.

Every frame carries a 0/1 for every event type, so **negatives are derivable**
(rule 1.2), which is the property that makes the locate form work at all.

### CORRECTION, 12 September 2026

This section previously read: **"(video, step) pairs with 2+ occurrences: 632 records,
40% faulty / 60% clean -- the best balance of any dataset we have."** That figure is
wrong and nothing should be built on it.

It counted any event-flagged frame as a fault, without the content filters the
generator actually applies. Re-measured with them, the step unit is 4,340 occurrences
at **21% positive**, not 40%. It is not better balanced than the phase unit.

What that figure accidentally got right is that the step is the better UNIT, for a
different reason: its address vocabulary is large enough to stop questions repeating.
The balance has to be created by sampling negatives, not found in the data.

### What was actually built

One record per contiguous stretch of a single step, addressed by the steps either
side -- "the crura dissection between adhesiolysis and His angle dissection". The
address must occur exactly once in that video and its two neighbours must differ.

| | |
| --- | --- |
| records, negatives sampled at 1.5 per positive | **1,590** |
| with a recorded error | **636** (40%) |
| clean | 954 (60%) |
| distinct question strings | ~1,100 |
| videos | 140 |

The phase unit it replaced gave 1,237 records, 446 positive, and **48** possible
question strings -- one of which appeared 38 times with the same answer.

| dataset | records | faulty | clean | distinct questions |
| --- | --- | --- | --- | --- |
| JIGSAWS | 295 | 23% | 77% | 120 |
| SAR-RARP50 | 183 | 92% | 8% | -- |
| **MultiBypass140 (step)** | **1,590** | **40%** | **60%** | **~1,100** |

### Three defects found while building it

All three sat in batches we were about to run, and none would have been visible in
the output.

**26 negatives contained recorded errors.** Events were attributed to whichever phase
held most of their frames, so the other phase looked clean. One asserted "no adverse
event is recorded anywhere in this phase" over 182 seconds of recorded bleeding.
Fixed by attaching an event to every phase its frames touch.

**211 events were refused for spanning two steps**, and since a phase holding an
undescribable event is dropped whole, they took 170 gradeable siblings with them. The
annotation names both steps in order, so they were always describable. A fact-writer
limitation was being enforced as a grounding rule.

**94 events share frames with another event.** Type and severity flags live on the
frame, not the event, so both events inherit both types and render as duplicate
findings. That ambiguity is in the annotation and cannot be resolved from it, so
those are refused. Cost 86 positives, and worth it.

One constraint to design around. Of the five event types, only two are common
enough to ask about:

| event type | frames | videos |
| --- | --- | --- |
| Bleeding | 61,702 | 138 |
| Mechanical injury | 9,365 | 67 |
| Thermal injury | 1,365 | 10 |
| Ischemic injury | 2,554 | 6 |
| Insufficient closure of anastomosis | 804 | 3 |

So typed questions are two-way, not five-way. Better than SEDMamba's binary, weaker
than JIGSAWS' three. Any report must say so rather than let a reader assume five,
the same caveat JIGSAWS needs for its 4 Needle Drops.

### Endoscapes2023 -- checked, and it mostly fails

The CVS labels are real and carefully made, and they do not support the question we
wanted. Three findings, in order of how badly they hurt:

**The yes/no question is guessable.** Of 11,090 annotated keyframes, CVS is fully
achieved in 149 (1.3%) and fully absent in 5,724. A model that always answers "not
safe to proceed" scores about 99% without seeing anything. That fails the
LLM-only filter Gedas asked for twice, which is the whole point of the exercise.

**The "which criterion is missing" form is dead.** It looked like the natural
analogue of the JIGSAWS locate question. Exactly **4 frames in the entire dataset**
fail exactly one criterion, and all 4 fail the same one. 95.3% of unanimous frames
fail all three at once, because the dataset covers the dissection phase before the
first clip, where CVS is not yet established.

**A balanced set would be tiny.** The 149 CVS-achieved frames come from only 22 of
201 videos and cluster heavily (one video contributes 23). Just 19 videos hold both
a clear yes and a clear no, so capping at one frame per video per class gives **38
records**. Without the cap you get near-duplicate frames 5 seconds apart from the
same 22 videos.

There is also a **47% annotator disagreement rate** across the three criteria,
which is a ground-truth problem for a test set where accuracy is the point. Use
unanimous frames only, which is 6,007 of 11,090.

**A data trap worth recording even though we avoided it.** `all_metadata.csv` has
58,813 rows but only 11,090 are annotated. The other 47,723 still carry plausible
non-zero C1/C2/C3 values -- 3,829 of them show C3 = 0.33 -- so **you cannot tell an
annotated frame from an unannotated one by looking at the scores**. Reading the CSV
without filtering would yield 47,723 well-formed records grounded in nothing, and
nothing in the output would look wrong. The filter is `is_ds_keyframe == True`,
which agrees exactly with "the annotator columns are non-empty" (11,090 both ways).
`run_annotation_qa_endoscapes2023.py` already does this correctly.

### The licence question is one question, not three

**MultiBypass140, Endoscapes2023 and SAR-RARP50 are all CC BY-NC-SA 4.0.**
NonCommercial forecloses industry use and ShareAlike may make a derived QA dataset
inherit the same terms.

So this is not a SAR-RARP50 problem. It is one decision that unblocks the entire
expansion or confines us to JIGSAWS. Worth putting to Gedas once, in those terms.

### SHANDS -- still the best fit, still blocked

8 error categories with frame-level localization. The only candidate offering typed
errors and localization together. Access requested, not received.

## What I would do, in order -- revised 11 September 2026

Revised after Yulu's 11 September meeting. He asked to expand to other datasets,
said to drop the flagged samples rather than fix them, and said not to wait for
approval before running.

1. **DONE. Rescore the 295-record batch under rubric v4.** Job 31546. Scope 2.00
   with one genuine deduction, the cleanest of five runs. An earlier attempt, job
   31540, was discarded for contaminating `scope_score`; see `rubric-history.md`.
2. **Drop the 18 flagged JIGSAWS records and document them.** Yulu's decision: drop
   rather than rewrite, keep the list for a future rerun. 12 explanations claim
   something unobservable, 6 give advice. Add the one answer-side fix too,
   `Suturing_B002 G4`, which adds a sentence beyond the annotation.
3. **Build the MultiBypass140 locate batch.** The measurements above say this is
   the strongest option we have. BUILT: 1,590 records at 40% faulty, on a dataset
   where negatives are derivable. The rubric ported unchanged, since v3 moved
   dataset facts out of the rubric and into the per-record ground-truth block. The
   work was where the correction above says it was -- in the label loader, the unit
   choice and the boundary handling, not the prompts.
4. **Build forms 1a, 1b, 1c on JIGSAWS.** 74 more records and three new question
   categories. Lower priority than item 3 now that scale is the stated goal, but
   cheap and the annotations are already in hand.
5. **Build the LLM-only filter.** Gedas's item 2 in both of his routes, and what
   Lanye also asked for. Ask a strong model each question with no annotation and no
   video, and keep the ones it cannot answer. The Endoscapes finding above is the
   argument for doing this sooner: a question can look perfectly well-formed and
   still be answerable from priors alone.

Endoscapes2023 is not on this list. See the measurements above for why.

## What I need decided by someone else

- **Is CC BY-NC-SA 4.0 acceptable?** This is now the big one. MultiBypass140,
  Endoscapes2023 and SAR-RARP50 all carry it. NonCommercial forecloses industry
  use, and ShareAlike may make a derived QA dataset inherit the terms. A "no"
  confines the project to JIGSAWS and its 67 videos, which cannot reach the scale
  Gedas asked for. One question for Gedas, not three.
- **Does `inferred_cause` ship in the benchmark?** Partly answered. Yulu said to
  drop the flagged samples, which handles the 18 bad ones but not the 50 that
  passed and are still unverified by anyone who operates. My recommendation stands:
  keep the benchmark to the annotation-grounded answer field, and hold the
  explanations separately for the coaching direction. See
  `rationale-score-explained-9-8-2026.txt`.
- **Which SAR-RARP50 question form**, if the licence answer is yes: locate at 8%
  negatives, polarity flip, or argmax. Lower priority now, since MultiBypass140
  gives 1,590 records at 40% faulty against SAR-RARP50's 183 at 8% negatives.
